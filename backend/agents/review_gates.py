"""
Review gates — human-in-the-loop checkpoints implemented as graph nodes.

They make no LLM calls. Each gate either lets the pipeline continue
(auto-approve per config) or opens a checkpoint via
``StateManager.request_approval`` and returns ``mode=awaiting_input`` —
the orchestrator then ends the current graph invocation. The human's
decision is applied by ``core.hitl.decide`` and the graph is re-invoked.

* ``PlanReviewGate``  — FR-06: plan must be approved before execution.
* ``CodeReviewGate``  — FR-09: staged diff shown before files are written;
  approval required above the file-change threshold, on security flags,
  or for planner-flagged checkpoint tasks.
"""

from __future__ import annotations

from typing import Any

from core.hitl import apply_staged_changes

from .base_agent import BaseAgent


def _awaiting(summary: str) -> dict[str, Any]:
    return {"mode": "awaiting_input", "summary": summary}


class PlanReviewGate(BaseAgent):
    """Pause for human approval of spec + architecture + plan."""

    name = "plan_review"

    async def execute(self, run_id: str, **kwargs: Any) -> dict[str, Any]:  # noqa: ARG002
        """
        Open (or auto-pass) the plan checkpoint.

        Args:
            run_id (str): The run ID.

        Returns:
            dict[str, Any]: Outcome; ``mode=awaiting_input`` when paused.
        """
        run = self.state.get(run_id)
        hitl = self.config.get("hitl", {}) or {}
        if not hitl.get("plan_approval", True):
            self.log(run_id, "plan auto-approved (hitl.plan_approval=false)", level="success")
            return {"summary": "plan auto-approved"}
        if run.pending_approval and run.pending_approval.get("kind") == "plan":
            return _awaiting("awaiting plan approval")

        arch = run.architecture or {}
        spec = run.specification or {}
        payload = {
            "project_name": spec.get("project_name"),
            "summary": spec.get("summary") or spec.get("description"),
            "acceptance_criteria": spec.get("acceptance_criteria", []),
            "architecture": {
                "modules": arch.get("modules", []),
                "apis": [f"{a.get('method')} {a.get('path')}" for a in arch.get("apis", [])],
                "db_schema": [d.get("name") for d in arch.get("db_schema", [])],
            },
            "tasks": [
                {
                    "order": i + 1,
                    "id": t.id,
                    "title": t.title,
                    "detail": t.detail,
                    "files": t.files,
                    "depends_on": t.depends_on,
                    "test_focus": t.test_focus,
                    "risk_level": t.risk_level,
                    "estimated_file_scope": t.estimated_file_scope,
                    "checkpoint": t.checkpoint,
                }
                for i, t in enumerate(run.tasks)
            ],
            "previous_feedback": run.plan_feedback,
        }
        self.state.request_approval(
            run_id, kind="plan",
            title=f"Approve implementation plan ({len(run.tasks)} tasks)",
            payload=payload,
        )
        self.log(run_id, "plan ready for human review", level="warn")
        return _awaiting("awaiting plan approval")


class CodeReviewGate(BaseAgent):
    """Show the staged diff; apply automatically or wait for a human."""

    name = "code_review"

    def _approval_reasons(self, run: Any) -> list[str]:
        hitl = self.config.get("hitl", {}) or {}
        mode = str(hitl.get("code_review", "threshold")).lower()
        changes = run.staged_changes
        if mode == "never":
            return []
        if mode == "always":
            return ["hitl.code_review = always"]
        reasons: list[str] = []
        threshold = self.guardrails.approval_threshold
        if len(changes) > threshold:
            reasons.append(f"{len(changes)} file changes > threshold {threshold}")
        if hitl.get("require_approval_on_security_flags", True):
            flagged = [c["path"] for c in changes if c.get("security_flags")]
            if flagged:
                reasons.append(f"security-sensitive patterns in: {', '.join(flagged[:5])}")
        if hitl.get("respect_task_checkpoints", True):
            cp_ids = {t.id for t in run.tasks if t.checkpoint}
            hit = sorted({tid for c in changes for tid in c.get("task_ids", []) if tid in cp_ids})
            if hit:
                reasons.append(f"checkpoint tasks: {', '.join(hit)}")
        return reasons

    async def execute(self, run_id: str, **kwargs: Any) -> dict[str, Any]:  # noqa: ARG002
        """
        Present staged changes and apply or pause.

        Args:
            run_id (str): The run ID.

        Returns:
            dict[str, Any]: Outcome; ``mode=awaiting_input`` when paused.
        """
        run = self.state.get(run_id)
        changes = run.staged_changes or []
        if not changes:
            return {"summary": "no staged changes"}
        if run.pending_approval and run.pending_approval.get("kind") == "code":
            return _awaiting("awaiting code review")

        added = sum(c.get("added", 0) for c in changes)
        removed = sum(c.get("removed", 0) for c in changes)
        reasons = self._approval_reasons(run)
        self.log(run_id, f"diff summary · {len(changes)} files · +{added} −{removed}")

        if not reasons:
            applied = apply_staged_changes(self.state, run_id)
            return {"summary": f"auto-applied {len(applied)} files (+{added} −{removed})"}

        self.state.request_approval(
            run_id, kind="code",
            title=f"Review {len(changes)} file change(s) before they are written",
            payload={
                "reasons": reasons,
                "totals": {"files": len(changes), "added": added, "removed": removed},
                "iteration": run.recovery_loops,
                "changes": changes,
            },
        )
        self.log(run_id, f"code review required · {'; '.join(reasons)}", level="warn")
        return _awaiting("awaiting code review")
