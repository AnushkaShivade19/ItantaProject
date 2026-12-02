"""
Human-in-the-loop (HITL) — every checkpoint decision goes through here.

Shared by the HTTP API (``server.py``) and the CLI (``main.py``) so both
interfaces behave identically.

Checkpoints
-----------
=============  ======================  ===================================
kind           opened by               decisions
=============  ======================  ===================================
clarification  intake agent            answers (free text / options)
plan           plan_review gate        approve | reject (+ feedback)
code           code_review gate        approve | reject (+ feedback)
escalation     recovery agent          retry (+ guidance) | accept | abort | rollback
security       security_audit agent    fix (+ guidance) | accept | abort | rollback
=============  ======================  ===================================

``rollback`` = abort + restore the last passing checkpoint (FR-17). A
rollback can also be requested at any time via :func:`rollback`.

A decision mutates the RunState so that, when the LangGraph pipeline is
re-invoked, completed nodes are skipped and execution resumes exactly at
the right node (see ``Orchestrator``).
"""

from __future__ import annotations

from typing import Any

from core.checkpoints import CheckpointError, resolve_target, restore_checkpoint
from core.logger import event
from core.state_manager import AgentStatus, RunStatus, StateManager, TaskStatus
from core.workspace import Workspace

DECISIONS: dict[str, set[str]] = {
    "plan": {"approve", "reject"},
    "code": {"approve", "reject"},
    "escalation": {"retry", "accept", "abort", "rollback"},
    "security": {"fix", "accept", "abort", "rollback"},
}


class HITLError(ValueError):
    """Raised for invalid human decisions (wrong state / unknown decision)."""


# ------------------------------------------------------------------ clarifications
def submit_answers(state: StateManager, run_id: str, answers: list[dict[str, str]]) -> int:
    """
    Store clarification answers and reset Intake so it re-runs with them.

    Args:
        state (StateManager): State store.
        run_id (str): Run ID.
        answers (list[dict]): ``[{id, question, answer}]``.

    Returns:
        int: Number of answers accepted.
    """
    run = state.get(run_id)
    if run is None:
        raise HITLError("run not found")
    if run.status != RunStatus.awaiting_input or run.pending_approval:
        raise HITLError(f"run is not awaiting clarification (status={run.status.value})")
    spec = run.specification or {}
    clar = list(spec.get("clarifications", []))
    clar += [{"id": a["id"], "question": a["question"], "answer": a["answer"]} for a in answers]
    state.set_specification(run_id, {**spec, "clarifications": clar, "pending_questions": []})
    state.mark_agent(run_id, "intake", AgentStatus.idle, last_error=None, output_summary=None)
    state.count_intervention(run_id)
    state.update_run(run_id, status=RunStatus.pending)
    event(run_id, "info", "hitl", f"received {len(answers)} clarification answer(s)")
    return len(answers)


# ------------------------------------------------------------------ staging
def apply_staged_changes(state: StateManager, run_id: str) -> list[str]:
    """
    Write staged files into the project and record them on their tasks.

    Args:
        state (StateManager): State store.
        run_id (str): Run ID.

    Returns:
        list[str]: Stored paths that were applied.
    """
    run = state.get(run_id)
    changes = list(run.staged_changes or [])
    ws = Workspace(run_id)
    applied = ws.apply_staged([c["path"] for c in changes])
    by_task: dict[str, list[str]] = {}
    for c in changes:
        for tid in c.get("task_ids", []):
            by_task.setdefault(tid, []).append(ws.backend_rel(c["path"]))
    for t in run.tasks:
        if t.id in by_task:
            merged = sorted(set(t.code_file_paths) | set(by_task[t.id]))
            state.update_task(run_id, t.id, code_file_paths=merged, review_feedback="")
    state.set_staged_changes(run_id, [])
    state.bump_metric(run_id, "files_written", len(applied))
    event(run_id, "success", "code_review", f"applied {len(applied)} staged file(s) to project")
    from core.project_store import snapshot

    snapshot(run_id, state.repo)
    return applied


def _reject_staged_changes(state: StateManager, run_id: str, feedback: str) -> None:
    run = state.get(run_id)
    changes = list(run.staged_changes or [])
    touched = {tid for c in changes for tid in c.get("task_ids", [])}
    Workspace(run_id).discard_staged()
    for t in run.tasks:
        if t.id in touched or not touched:
            state.update_task(run_id, t.id, review_feedback=feedback or "Rejected by reviewer — regenerate.",
                              coder_done=False, designer_done=False)
    state.set_staged_changes(run_id, [])
    for name in ("designer", "backend_coder", "code_review"):
        state.mark_agent(run_id, name, AgentStatus.idle)


# ------------------------------------------------------------------ decisions
def decide(state: StateManager, run_id: str, decision: str, feedback: str | None = None) -> dict[str, Any]:
    """
    Resolve the pending checkpoint.

    Args:
        state (StateManager): State store.
        run_id (str): Run ID.
        decision (str): See ``DECISIONS``.
        feedback (str | None): Reviewer feedback / guidance.

    Returns:
        dict[str, Any]: ``{kind, decision, resume}`` — ``resume`` tells the
        caller whether to re-invoke the pipeline.

    Raises:
        HITLError: On invalid state or decision.
    """
    run = state.get(run_id)
    if run is None:
        raise HITLError("run not found")
    pending = run.pending_approval
    if run.status != RunStatus.awaiting_input or not pending:
        raise HITLError(f"no pending checkpoint (status={run.status.value})")
    kind = pending["kind"]
    decision = (decision or "").strip().lower()
    if decision not in DECISIONS.get(kind, set()):
        raise HITLError(f"invalid decision '{decision}' for {kind}; allowed: {sorted(DECISIONS[kind])}")
    feedback = (feedback or "").strip()
    state.resolve_approval(run_id, decision, feedback)

    resume = True
    if kind == "plan":
        if decision == "approve":
            state.mark_agent(run_id, "plan_review", AgentStatus.success, output_summary="plan approved by human")
        else:
            state.update_run(run_id, plan_feedback=run.plan_feedback + [
                feedback or "Reviewer rejected the plan — propose a better decomposition."])
            state.clear_tasks(run_id)
            state.mark_agent(run_id, "planner", AgentStatus.idle)
            state.mark_agent(run_id, "plan_review", AgentStatus.idle)
    elif kind == "code":
        if decision == "approve":
            apply_staged_changes(state, run_id)
            state.mark_agent(run_id, "code_review", AgentStatus.success, output_summary="diff approved by human")
        else:
            _reject_staged_changes(state, run_id, feedback)
    elif kind == "escalation":
        if decision == "retry":
            guidance = run.human_guidance + ([feedback] if feedback else [])
            state.update_run(run_id, recovery_loops=0, human_guidance=guidance)
            state.mark_agent(run_id, "recovery", AgentStatus.idle)
        elif decision == "accept":
            for t in run.tasks:
                if t.test_status != "passed":
                    state.mark_task(run_id, t.id, TaskStatus.failed)
            state.update_run(run_id, accept_failures=True)
            state.mark_agent(run_id, "recovery", AgentStatus.success, output_summary="human accepted failures")
        elif decision == "abort":
            abort(state, run_id, reason=feedback or "aborted at escalation")
            resume = False
        else:  # rollback
            rollback(state, run_id, reason=feedback or "rollback at escalation")
            resume = False
    elif kind == "security":
        if decision == "fix":
            guidance = run.security_guidance + ([feedback] if feedback else [])
            state.update_run(run_id, security_fix_loops=0, security_guidance=guidance)
            state.mark_agent(run_id, "security_audit", AgentStatus.idle)
        elif decision == "accept":
            findings = [
                {**f, "status": "accepted_risk", "resolution": f"accepted by human: {feedback or 'no comment'}"}
                if f.get("blocking") and f.get("status") in {"open", "fix_requested"} else f
                for f in run.security_findings
            ]
            state.update_run(run_id, security_findings=findings)
            _rewrite_security_report(state, run_id)
            state.mark_agent(run_id, "security_audit", AgentStatus.success,
                             output_summary="human accepted residual security risk")
        elif decision == "abort":
            abort(state, run_id, reason=feedback or "aborted at security checkpoint")
            resume = False
        else:  # rollback
            rollback(state, run_id, reason=feedback or "rollback at security checkpoint")
            resume = False

    if resume:
        state.update_run(run_id, status=RunStatus.pending)
    return {"kind": kind, "decision": decision, "resume": resume}


def abort(state: StateManager, run_id: str, reason: str = "aborted by user") -> None:
    """
    Abort a run. Staged (unapproved) changes are discarded; applied files stay.

    Args:
        state (StateManager): State store.
        run_id (str): Run ID.
        reason (str): Reason recorded in the activity log.
    """
    run = state.get(run_id)
    if run is None:
        raise HITLError("run not found")
    if run.status in (RunStatus.completed, RunStatus.aborted):
        raise HITLError(f"run already {run.status.value}")
    if run.pending_approval:
        state.resolve_approval(run_id, "abort", reason)
    Workspace(run_id).discard_staged()
    state.set_staged_changes(run_id, [])
    state.update_run(run_id, status=RunStatus.aborted)
    event(run_id, "warn", "hitl", f"run aborted · {reason}")


def _rewrite_security_report(state: StateManager, run_id: str) -> None:
    """Refresh docs/security_report.* after a human resolution."""
    from agents.security_agent import SecurityAuditAgent  # local: avoid import cycle

    agent = SecurityAuditAgent.__new__(SecurityAuditAgent)
    agent.state = state
    agent._write_report(run_id, state.get(run_id).security_findings)


def rollback(
    state: StateManager,
    run_id: str,
    checkpoint_id: str | None = None,
    reason: str = "rollback requested",
    resume: bool = False,
) -> dict[str, Any]:
    """
    Abort (if needed) and restore a checkpoint — default: last passing one.

    Args:
        state (StateManager): State store.
        run_id (str): Run ID.
        checkpoint_id (str | None): Explicit checkpoint; None → last passing,
            falling back to the latest checkpoint.
        reason (str): Reason recorded in the activity log.
        resume (bool): Mark the run ``pending`` so it can continue from the
            checkpoint instead of staying ``aborted``.

    Returns:
        dict[str, Any]: Restore details.

    Raises:
        HITLError: Unknown run, run still executing, or no checkpoint.
    """
    run = state.get(run_id)
    if run is None:
        raise HITLError("run not found")
    if run.status == RunStatus.running:
        raise HITLError("run is executing — abort it first, then roll back")
    try:
        cp = resolve_target(run, checkpoint_id)
    except CheckpointError as exc:
        raise HITLError(str(exc)) from exc
    if run.pending_approval:
        state.resolve_approval(run_id, "rollback", reason)
    try:
        result = restore_checkpoint(state, run_id, cp)
    except CheckpointError as exc:
        raise HITLError(str(exc)) from exc
    state.update_run(run_id, status=RunStatus.pending if resume else RunStatus.aborted)
    state.count_intervention(run_id)
    event(run_id, "warn", "hitl", f"rollback · {cp['id']} · {reason}{' · resumable' if resume else ''}")
    from core.project_store import snapshot

    snapshot(run_id, state.repo)
    return {**result, "resumed": resume}
