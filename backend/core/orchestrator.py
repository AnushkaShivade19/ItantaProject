"""
Orchestrator — runs the SDLC pipeline as a LangGraph ``StateGraph``.

Graph
-----
::

    START → intake ─(clarify?)→ END(awaiting)
              ↓
          architect → planner → plan_review ─(human?)→ END(awaiting)
                                   ↓ approved
                                  qa  (writes failing tests, verifies RED)
                                   ↓
                               designer → backend_coder   (code is *staged*)
                                   ↓
                              code_review ─(human?)→ END(awaiting)
                                   ↓ applied
                               validator ─(pass)→ security_audit ─(clean)→ release → END
                                   ↓ fail          └─(blocking findings)→ qa (fix loop)
                                                   └─(fix budget spent)→ END(awaiting security decision)
                               recovery ─(retry)→ qa      (bounded loop)
                                   └─(exhausted / needs judgment)→ END(awaiting escalation)

Design notes
------------
* **Durable state lives in ``StateManager``** (persisted JSON per run), the
  LangGraph state only carries ``run_id`` + counters. Every node is
  idempotent: nodes already ``success``/``skipped`` are skipped, so a
  paused run is *resumed* by simply re-invoking the graph after a human
  decision (see ``core.hitl``).
* **Two failure classes.** Infrastructure errors inside a node are retried
  with back-off (``retry.max_attempts``); validation failures route through
  the Recovery node, bounded by ``retry.max_recovery_loops`` and ending in
  human escalation.
* After the stages in ``config.checkpoints.stages`` a snapshot of files +
  state is taken (FR-17); snapshots taken while validation is green are
  *passing* checkpoints that a user can roll back to after aborting.
* Every transition is logged to the append-only activity log (NFR-02).
"""

from __future__ import annotations

import asyncio
import importlib
from typing import Any, Callable, TypedDict

from langgraph.graph import END, START, StateGraph

from agents.base_agent import BaseAgent
from core.checkpoints import create_checkpoint
from core.logger import event
from core.reporting import write_summary
from core.state_manager import (
    AGENT_ORDER,
    SDLC_STAGE,
    AgentStatus,
    RunState,
    RunStatus,
    StateManager,
)

AGENT_IMPORT_PATHS: dict[str, tuple[str, str]] = {
    "intake": ("agents.intake_agent", "IntakeAgent"),
    "architect": ("agents.architect_agent", "ArchitectAgent"),
    "planner": ("agents.planner_agent", "PlannerAgent"),
    "plan_review": ("agents.review_gates", "PlanReviewGate"),
    "qa": ("agents.qa_agent", "QAAgent"),
    "designer": ("agents.designer_agent", "DesignerAgent"),
    "backend_coder": ("agents.backend_coder_agent", "BackendCoderAgent"),
    "code_review": ("agents.review_gates", "CodeReviewGate"),
    "validator": ("agents.validator_agent", "ValidatorAgent"),
    "security_audit": ("agents.security_agent", "SecurityAuditAgent"),
    "recovery": ("agents.recovery_agent", "RecoveryAgent"),
    "release": ("agents.release_agent", "ReleaseAgent"),
}

PIPELINE_DESCRIPTION: list[dict[str, str]] = [
    {"name": "intake", "label": "Intake", "desc": "Requirements · clarifying Qs"},
    {"name": "architect", "label": "Architect", "desc": "Design · modules, APIs, data"},
    {"name": "planner", "label": "Planner", "desc": "Atomic tasks · risk · checkpoints"},
    {"name": "plan_review", "label": "Plan Review", "desc": "Human approves plan"},
    {"name": "qa", "label": "QA (TDD)", "desc": "Failing tests first · red check"},
    {"name": "designer", "label": "Designer", "desc": "UI code (staged)"},
    {"name": "backend_coder", "label": "Backend Coder", "desc": "Code to pass tests (staged)"},
    {"name": "code_review", "label": "Code Review", "desc": "Diff · human above threshold"},
    {"name": "validator", "label": "Validator", "desc": "Tests · lint · types"},
    {"name": "security_audit", "label": "Security Audit", "desc": "Static + AI audit · fix loop"},
    {"name": "recovery", "label": "Recovery", "desc": "Targeted fixes · escalation"},
    {"name": "release", "label": "Release", "desc": "Docker · summary report"},
]

# Nodes re-run on every recovery iteration.
LOOP_BODY: list[str] = ["qa", "designer", "backend_coder", "code_review", "validator"]
TERMINAL_AGENT_STATES = {AgentStatus.success, AgentStatus.skipped}
HALT_STATES = {RunStatus.failed, RunStatus.awaiting_input, RunStatus.aborted, RunStatus.completed}


class PipelineState(TypedDict):
    run_id: str
    total_retries: int


class Orchestrator:
    """High-level controller for a framework run using LangGraph."""

    def __init__(self, state: StateManager, config: dict[str, Any] | None = None) -> None:
        self.state = state
        self.config: dict[str, Any] = config or {}
        self.pipeline: list[str] = list(AGENT_ORDER)
        self._agent_cache: dict[str, BaseAgent] = {}
        self.graph = self._build_graph()

    def describe_pipeline(self) -> list[dict[str, str]]:
        """Describe the pipeline stages (consumed by the dashboard)."""
        return [dict(n, stage=SDLC_STAGE.get(n["name"], "")) for n in PIPELINE_DESCRIPTION]

    def _retry_policy(self) -> dict[str, int]:
        r = self.config.get("retry", {}) or {}
        return {
            "max_attempts": int(r.get("max_attempts", 3)),
            "backoff_seconds": int(r.get("backoff_seconds", 2)),
            "hard_fail_after": int(r.get("hard_fail_after", 5)),
            "max_recovery_loops": int(r.get("max_recovery_loops", 3)),
        }

    def _get_agent(self, name: str) -> BaseAgent:
        if name in self._agent_cache:
            return self._agent_cache[name]
        module_name, cls_name = AGENT_IMPORT_PATHS[name]
        cls = getattr(importlib.import_module(module_name), cls_name)
        agent = cls(config=self.config, state=self.state)
        self._agent_cache[name] = agent
        return agent

    # ------------------------------------------------------------------ graph
    def _router(self, decide: Callable[[RunState], str]) -> Callable[[PipelineState], str]:
        """Wrap a routing function so any halted run ends the invocation."""

        def route(state: PipelineState) -> str:
            run = self._require_run(state["run_id"])
            if run.status in HALT_STATES:
                return END
            return decide(run)

        return route

    def _build_graph(self):
        builder = StateGraph(PipelineState)
        for name in self.pipeline:
            builder.add_node(name, self._create_node(name))

        def then(nxt: str) -> Callable[[PipelineState], str]:
            return self._router(lambda _run: nxt)

        def after_validator(run: RunState) -> str:
            if (run.test_results or {}).get("passed") or run.accept_failures:
                return "security_audit"
            return "recovery"

        def after_recovery(run: RunState) -> str:
            return "security_audit" if run.accept_failures else "qa"

        def after_security(run: RunState) -> str:
            return "qa" if run.security_fix_pending else "release"

        builder.add_edge(START, "intake")
        linear = [("intake", "architect"), ("architect", "planner"), ("planner", "plan_review"),
                  ("plan_review", "qa"), ("qa", "designer"), ("designer", "backend_coder"),
                  ("backend_coder", "code_review"), ("code_review", "validator")]
        for src, dst in linear:
            builder.add_conditional_edges(src, then(dst), {dst: dst, END: END})
        builder.add_conditional_edges("validator", self._router(after_validator),
                                      {"security_audit": "security_audit", "recovery": "recovery", END: END})
        builder.add_conditional_edges("recovery", self._router(after_recovery),
                                      {"qa": "qa", "security_audit": "security_audit", END: END})
        builder.add_conditional_edges("security_audit", self._router(after_security),
                                      {"qa": "qa", "release": "release", END: END})
        builder.add_edge("release", END)
        return builder.compile()

    def _create_node(self, agent_name: str):
        async def node_func(state: PipelineState) -> PipelineState:
            run_id = state["run_id"]
            run = self._require_run(run_id)
            if run.status in HALT_STATES:
                return state
            if run.agents[agent_name].status in TERMINAL_AGENT_STATES:
                event(run_id, "info", "orchestrator",
                      f"skip {agent_name} · already {run.agents[agent_name].status.value}")
                return state

            self.state.update_run(run_id, phase=SDLC_STAGE.get(agent_name, agent_name))
            retries_used, result = await self._run_agent_step(run_id, agent_name)
            state["total_retries"] += retries_used
            self._post_step(run_id, agent_name, result)

            run = self._require_run(run_id)
            if run.status == RunStatus.awaiting_input:
                event(run_id, "warn", "orchestrator", f"pipeline paused — {agent_name} awaiting human")
                return state
            hard = self._retry_policy()["hard_fail_after"]
            if state["total_retries"] >= hard:
                event(run_id, "error", "orchestrator",
                      f"hard_fail_after={hard} retries exceeded — aborting",
                      total_retries=state["total_retries"])
                self.state.update_run(run_id, status=RunStatus.failed)
            return state

        return node_func

    def _post_step(self, run_id: str, agent_name: str, result: Any) -> None:
        """Loop bookkeeping so idempotent skipping works across iterations."""
        if not isinstance(result, dict):
            return
        if agent_name == "validator":
            # A fresh validation result means Recovery / the audit must run again.
            self.state.mark_agent(run_id, "recovery", AgentStatus.idle)
            self.state.mark_agent(run_id, "security_audit", AgentStatus.idle)
        # Keep the database copy of the project in step with the workspace.
        from core.project_store import snapshot

        snapshot(run_id, self.state.repo)
        if (agent_name == "recovery" and result.get("action") == "retry") or (
            agent_name == "security_audit" and result.get("action") == "fix"
        ):
            for name in LOOP_BODY:
                self.state.mark_agent(run_id, name, AgentStatus.idle)
        self._maybe_checkpoint(run_id, agent_name, result)

    def _maybe_checkpoint(self, run_id: str, agent_name: str, result: dict[str, Any]) -> None:
        """Snapshot files + state after configured stages (FR-17)."""
        stages = (self.config.get("checkpoints", {}) or {}).get(
            "stages", ["plan_review", "qa", "validator", "security_audit", "release"])
        run = self._require_run(run_id)
        if agent_name not in stages or run.agents[agent_name].status != AgentStatus.success:
            return
        labels = {
            "plan_review": "plan approved",
            "qa": "failing tests written (red)",
            "validator": "validation " + ("passed" if (run.test_results or {}).get("passed") else "failed"),
            "security_audit": "security audit " + ("fix requested" if result.get("action") == "fix" else "clean"),
            "release": "released",
        }
        try:
            create_checkpoint(self.state, run_id, labels.get(agent_name, agent_name), agent_name, self.config)
        except Exception as exc:  # noqa: BLE001 — a failed snapshot must not fail the run
            event(run_id, "error", "checkpoint", f"snapshot failed: {exc}")

    # ------------------------------------------------------------------ run
    async def run(self, run_id: str) -> RunState:
        """
        Execute (or resume) the graph for a run.

        Args:
            run_id (str): The run to execute.

        Returns:
            RunState: Final state after this invocation.
        """
        self._require_run(run_id)
        self.state.update_run(run_id, status=RunStatus.running)
        event(run_id, "info", "orchestrator",
              f"pipeline start/resume · {len(self.pipeline)} nodes (LangGraph)", pipeline=self.pipeline)

        policy = self._retry_policy()
        fix_loops = int((self.config.get("security", {}) or {}).get("max_fix_loops", 2))
        recursion_limit = len(self.pipeline) * (policy["max_recovery_loops"] + fix_loops + 3) + 20
        initial: PipelineState = {"run_id": run_id, "total_retries": 0}
        final = await self.graph.ainvoke(initial, config={"recursion_limit": recursion_limit})

        run = self._require_run(run_id)
        if run.status == RunStatus.running:
            self.state.update_run(run_id, status=RunStatus.completed)
            event(run_id, "success", "orchestrator", "pipeline complete",
                  total_retries=final["total_retries"])
        run = self._require_run(run_id)
        if run.status in {RunStatus.failed, RunStatus.aborted} and not run.summary_report:
            self.finalize_report(run_id)
        return self._require_run(run_id)

    def finalize_report(self, run_id: str) -> None:
        """Write the workflow summary even for failed / aborted runs (NFR-06)."""
        try:
            summary, _ = write_summary(self._require_run(run_id))
            self.state.set_summary(run_id, summary)
        except Exception as exc:  # noqa: BLE001 — reporting must never crash a run
            event(run_id, "error", "orchestrator", f"summary report failed: {exc}")

    def _require_run(self, run_id: str) -> RunState:
        run = self.state.get(run_id)
        if run is None:
            raise ValueError(f"unknown run_id={run_id}")
        return run

    async def _run_agent_step(self, run_id: str, agent_name: str) -> tuple[int, Any]:
        """
        Execute one node with infrastructure retries + back-off.

        Returns:
            tuple[int, Any]: (retries used, agent result or None)
        """
        policy = self._retry_policy()
        max_attempts, backoff = policy["max_attempts"], policy["backoff_seconds"]
        self.state.mark_agent(run_id, agent_name, AgentStatus.running, attempts=0)

        for attempt in range(1, max_attempts + 1):
            try:
                result = await self._get_agent(agent_name).execute(run_id)
            except NotImplementedError:
                self.state.mark_agent(run_id, agent_name, AgentStatus.skipped, attempts=attempt)
                return 0, None
            except Exception as exc:  # noqa: BLE001
                event(run_id, "error", agent_name, f"attempt {attempt}/{max_attempts} failed: {exc}",
                      error=str(exc))
                self.state.mark_agent(run_id, agent_name, AgentStatus.error,
                                      attempts=attempt, last_error=str(exc))
                if _is_permanent(exc):
                    event(run_id, "error", "orchestrator",
                          f"{agent_name}: non-retryable {type(exc).__name__} — failing fast "
                          "(check model names / API keys in config.yaml and .env)")
                    self.state.update_run(run_id, status=RunStatus.failed)
                    return attempt, None
                if attempt >= max_attempts:
                    event(run_id, "error", "orchestrator", f"{agent_name} exhausted retries — run failed")
                    self.state.update_run(run_id, status=RunStatus.failed)
                    return attempt, None
                if self._require_run(run_id).status == RunStatus.aborted:
                    return attempt, None
                await asyncio.sleep(backoff)
                continue
            self._mark_outcome(run_id, agent_name, attempt, result)
            return attempt - 1, result
        return max_attempts, None

    def _mark_outcome(self, run_id: str, agent_name: str, attempt: int, result: Any) -> None:
        summary = _extract_summary(result)
        if isinstance(result, dict) and result.get("mode") == "awaiting_input":
            self.state.mark_agent(run_id, agent_name, AgentStatus.awaiting,
                                  attempts=attempt, output_summary=summary)
            run = self._require_run(run_id)
            if run.status != RunStatus.awaiting_input:
                self.state.update_run(run_id, status=RunStatus.awaiting_input)
        else:
            self.state.mark_agent(run_id, agent_name, AgentStatus.success,
                                  attempts=attempt, output_summary=summary, last_error=None)


def _is_permanent(exc: BaseException) -> bool:
    """
    Errors that retrying cannot fix: unknown model, bad / unauthorised key,
    request too large. Rate limits (429), timeouts, 5xx and invalid JSON stay
    retryable.
    """
    from core.rate_limiter import QuotaExhaustedError

    if isinstance(exc, QuotaExhaustedError):
        return True
    try:
        from litellm import exceptions as le
    except ImportError:  # pragma: no cover
        return False
    permanent = tuple(
        getattr(le, name) for name in (
            "NotFoundError", "AuthenticationError", "PermissionDeniedError",
            "ContextWindowExceededError", "UnsupportedParamsError",
        ) if hasattr(le, name)
    )
    return isinstance(exc, permanent)


def _extract_summary(result: Any) -> str:
    if isinstance(result, dict):
        return str(result.get("summary") or result.get("message") or "ok")
    return "ok"
