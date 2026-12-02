"""
State manager — single source of truth for a framework run.

Responsibilities
----------------
* Define the run domain model (pydantic ``RunState`` / ``Task`` / ``AgentState``)
* Keep a write-through cache of runs in memory for the agents
* Persist every mutation to the relational database (``db/``) — only the
  rows that changed, one transaction per mutation
* Emit structured events via ``core.logger.event()`` (stored in ``events``)
* Survive restarts: runs are loaded lazily from the database on ``get()``
"""

from __future__ import annotations

import os
import uuid
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from core.logger import LOGS_DIR, event, set_event_sink


class AgentStatus(str, Enum):
    idle = "idle"
    running = "running"
    success = "success"
    error = "error"
    skipped = "skipped"
    awaiting = "awaiting"  # paused at a human-in-the-loop checkpoint


class RunStatus(str, Enum):
    pending = "pending"
    running = "running"
    awaiting_input = "awaiting_input"
    completed = "completed"
    failed = "failed"
    aborted = "aborted"


class TaskStatus(str, Enum):
    pending = "pending"
    in_progress = "in_progress"
    passed = "passed"
    failed = "failed"
    skipped = "skipped"


# Graph nodes in SDLC order. ``plan_review`` / ``code_review`` are
# human-in-the-loop gates; ``release`` packages + reports.
AGENT_ORDER: list[str] = [
    "intake",
    "architect",
    "planner",
    "plan_review",
    "qa",
    "designer",
    "backend_coder",
    "code_review",
    "validator",
    "security_audit",
    "recovery",
    "release",
]

# SDLC stage each node belongs to — surfaced as ``run.phase``.
SDLC_STAGE: dict[str, str] = {
    "intake": "requirements",
    "architect": "design",
    "planner": "planning",
    "plan_review": "planning · human review",
    "qa": "test-first (red)",
    "designer": "implementation",
    "backend_coder": "implementation",
    "code_review": "implementation · human review",
    "validator": "verification",
    "security_audit": "security audit",
    "recovery": "recovery",
    "release": "release",
}

# Fields a rollback must never overwrite (identity + audit history).
PRESERVED_ON_RESTORE: set[str] = {
    "id", "spec_input", "created_at", "approvals", "metrics", "guardrail_events",
    "checkpoints", "rolled_back_to", "pending_approval", "status", "summary_report",
}

# Columns of the ``runs`` table that StateManager may write selectively.
RUN_COLUMNS: set[str] = {
    "status", "phase", "spec_input", "output_dir", "recovery_loops", "security_fix_loops",
    "accept_failures", "security_fix_pending", "rolled_back_to", "specification", "architecture",
    "test_results", "summary_report", "security_report", "pending_approval", "staged_changes",
    "metrics", "plan_feedback", "human_guidance", "security_guidance",
}

# Legacy JSON snapshot location (pre-database) — imported once on first boot.
RUNS_DIR: Path = LOGS_DIR / "runs"


# =================== Pydantic models ===================
class AgentState(BaseModel):
    model_config = ConfigDict(extra="ignore")
    name: str
    status: AgentStatus = AgentStatus.idle
    started_at: str | None = None
    ended_at: str | None = None
    attempts: int = 0
    last_error: str | None = None
    output_summary: str | None = None


class Task(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    title: str
    detail: str = ""
    status: TaskStatus = TaskStatus.pending
    depends_on: list[str] = Field(default_factory=list)
    files: list[str] = Field(default_factory=list)
    test_focus: str = ""
    test_file_path: str | None = None
    code_file_paths: list[str] = Field(default_factory=list)
    # ---- planning metadata (Section 8.1) ----
    risk_level: str = "low"  # low | medium | high
    estimated_file_scope: int = 0
    checkpoint: bool = False  # human approval required for this task's code
    # ---- TDD / verification ----
    red_phase: str | None = None  # failing_as_expected | unexpected_pass | invalid
    test_status: str | None = None  # passed | failed | error | skipped
    tests_passed: int = 0
    tests_failed: int = 0
    last_test_output: str = ""
    # ---- implementation / recovery bookkeeping ----
    designer_done: bool = False
    coder_done: bool = False
    rewrite_test: bool = False
    recovery_feedback: str = ""
    review_feedback: str = ""
    failure_class: str | None = None
    fix_attempts: int = 0
    created_at: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )


class RunState(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    spec_input: str = ""
    status: RunStatus = RunStatus.pending
    phase: str = "phase-2-orchestrator"
    created_at: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    updated_at: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    specification: dict[str, Any] | None = None
    architecture: dict[str, Any] | None = None
    tasks: list[Task] = Field(default_factory=list)
    test_results: dict[str, Any] | None = None
    summary_report: dict[str, Any] | None = None
    output_dir: str | None = None
    agents: dict[str, AgentState] = Field(
        default_factory=lambda: {n: AgentState(name=n) for n in AGENT_ORDER}
    )
    # ---- human-in-the-loop ----
    pending_approval: dict[str, Any] | None = None
    approvals: list[dict[str, Any]] = Field(default_factory=list)
    plan_feedback: list[str] = Field(default_factory=list)
    human_guidance: list[str] = Field(default_factory=list)
    accept_failures: bool = False
    # ---- implementation staging (FR-09) ----
    staged_changes: list[dict[str, Any]] = Field(default_factory=list)
    # ---- security audit (FR-14) ----
    security_findings: list[dict[str, Any]] = Field(default_factory=list)
    security_report: dict[str, Any] | None = None
    security_fix_loops: int = 0
    security_fix_pending: bool = False
    security_guidance: list[str] = Field(default_factory=list)
    # ---- checkpoints / rollback (FR-17) ----
    checkpoints: list[dict[str, Any]] = Field(default_factory=list)
    rolled_back_to: str | None = None
    # ---- recovery / guardrails / observability ----
    recovery_loops: int = 0
    guardrail_events: list[dict[str, Any]] = Field(default_factory=list)
    metrics: dict[str, Any] = Field(
        default_factory=lambda: {
            "api_calls": 0,
            "failed_api_calls": 0,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "per_agent": {},
            "human_interventions": 0,
            "files_written": 0,
            "test_runs": 0,
        }
    )

    def model_post_init(self, __context: Any) -> None:
        """Back-fill agents added after older snapshots were written."""
        for n in AGENT_ORDER:
            self.agents.setdefault(n, AgentState(name=n))


# =================== StateManager ===================
class StateManager:
    """
    Write-through cache over the relational store (``db.repository``).

    * The pydantic ``RunState`` is the in-process working copy agents read.
    * Every mutation persists **only the rows it touched** (agent row, task
      row, run row, or one append-only log row) in a single transaction.
    * ``get()`` compares the cached version with ``runs.version`` (PK lookup)
      and reloads when another process (CLI / second worker) wrote newer data.
    """

    def __init__(self) -> None:
        """Initialise the cache, connect the activity log, import legacy JSON once."""
        from db.repository import RunRepository

        self.repo = RunRepository()
        self._runs: dict[str, RunState] = {}
        self._versions: dict[str, int] = {}
        set_event_sink(self.repo.insert_event)
        self._import_legacy_once()

    # ---------- persistence internals ----------
    def _import_legacy_once(self) -> None:
        """First boot after the DB migration: import logs/runs/*.json + events."""
        if os.environ.get("AGENTIC_LEGACY_IMPORT", "1") == "0":
            return
        if self.repo.count_runs() > 0 or not any(RUNS_DIR.glob("*.json")):
            return
        from db.migrate_json import import_legacy

        imported = import_legacy(self.repo)
        event("system", "info", "state", f"imported {imported} legacy JSON run(s) into the database")

    def _after_write(self, run_id: str, result: Any) -> None:
        self._versions[run_id] = result.version
        if result.conflicted:
            event(run_id, "warn", "state",
                  "concurrent modification detected (another process wrote this run) — last writer wins")

    def _require(self, run_id: str) -> RunState:
        run = self.get(run_id)
        if run is None:
            raise KeyError(run_id)
        return run

    def _now(self, run: RunState) -> str:
        run.updated_at = datetime.now(timezone.utc).isoformat()
        return run.updated_at

    def _save_run(self, run_id: str, columns: set[str] | None = None) -> None:
        """
        Persist the runs row — only ``columns`` (+ updated_at/version) when given,
        so e.g. a metrics bump never rewrites the specification / diff JSON.
        """
        run = self._runs[run_id]
        self._now(run)
        cols = None if columns is None else {c for c in columns if c in RUN_COLUMNS}
        self._after_write(run_id, self.repo.save_run_row(run.model_dump(mode="json"),
                                                        self._versions.get(run_id), cols))

    def _save_agent(self, run_id: str, name: str) -> None:
        run = self._runs[run_id]
        res = self.repo.save_agent(run_id, run.agents[name].model_dump(mode="json"),
                                   self._now(run), self._versions.get(run_id))
        self._after_write(run_id, res)

    def _save_task(self, run_id: str, task: Task) -> None:
        run = self._runs[run_id]
        seq = next((i for i, t in enumerate(run.tasks) if t.id == task.id), len(run.tasks))
        res = self.repo.save_task(run_id, task.model_dump(mode="json"), seq,
                                  self._now(run), self._versions.get(run_id))
        self._after_write(run_id, res)

    def _save_all(self, run_id: str) -> None:
        run = self._runs[run_id]
        self._now(run)
        self._after_write(run_id, self.repo.save_all(run.model_dump(mode="json"), self._versions.get(run_id)))

    def save_snapshot(self, run_id: str) -> None:
        """Full write of a run (kept for callers that mutate state in place)."""
        if run_id in self._runs:
            self._save_all(run_id)

    def _find_task(self, run_id: str, task_id: str) -> Task | None:
        return next((t for t in self._require(run_id).tasks if t.id == task_id), None)

    # ---------- public API: runs ----------
    def create(self, spec_input: str = "") -> RunState:
        """
        Create a new run state.

        Args:
            spec_input (str): The initial natural-language specification.

        Returns:
            RunState: The newly created run state.
        """
        run = RunState(spec_input=spec_input)
        self._versions[run.id] = self.repo.insert_run(run.model_dump(mode="json"))
        self._runs[run.id] = run
        event(run.id, "info", "state", "run created", spec_preview=spec_input[:120])
        return run

    def get(self, run_id: str) -> RunState | None:
        """
        Retrieve a run (cached; reloaded if the database holds a newer version).

        Args:
            run_id (str): The run ID.

        Returns:
            RunState | None: The run state if found, else None.
        """
        db_version = self.repo.version(run_id)
        if db_version is None:
            self._runs.pop(run_id, None)
            return None
        cached = self._runs.get(run_id)
        if cached is not None and db_version <= self._versions.get(run_id, -1):
            return cached
        loaded = self.repo.load(run_id)
        if loaded is None:
            return None
        data, version = loaded
        run = RunState(**data)
        self._runs[run_id] = run
        self._versions[run_id] = version
        return run

    def list(self, limit: int = 50, offset: int = 0, status: str | None = None) -> list[dict[str, Any]]:
        """
        List runs as lightweight summaries (newest first, paginated).

        Returns:
            list[dict[str, Any]]: ``{id, status, phase, project_name, spec_input,
            created_at, updated_at, task_count, tasks_passed, recovery_loops}``.
        """
        return self.repo.list_summaries(limit=limit, offset=offset, status=status)

    def recover_interrupted(self, older_than_s: int = 600) -> list[str]:
        """
        Crash recovery: runs left ``running``/``pending`` by a dead process are
        marked ``failed`` (their checkpoints remain available for rollback/resume).

        Args:
            older_than_s (int): Only runs with no write for this long are touched,
                so a run being executed by another live process is left alone.

        Returns:
            list[str]: Recovered run ids.
        """
        recovered = self.repo.stale_running(older_than_s)
        for rid in recovered:
            self.update_run(rid, status=RunStatus.failed)
            event(rid, "warn", "state", "run interrupted (process exited) — marked failed; "
                                        "roll back to a checkpoint to resume")
        return recovered

    def find(self, prefix: str) -> list[str]:
        """Run ids starting with ``prefix`` (for abbreviated ids in the CLI)."""
        return self.repo.find_ids(prefix)

    def delete(self, run_id: str) -> None:
        """Delete a run and all its rows (cascade)."""
        self.repo.delete_run(run_id)
        self._runs.pop(run_id, None)
        self._versions.pop(run_id, None)

    def update_run(self, run_id: str, **fields: Any) -> None:
        """
        Update specific fields of a run.

        Args:
            run_id (str): The run ID.
            **fields: Key-value pairs of fields to update.
        """
        run = self._require(run_id)
        changes: list[str] = []
        for k, v in fields.items():
            if hasattr(run, k):
                setattr(run, k, v)
                changes.append(k)
        if "security_findings" in fields:
            self.repo.save_findings(run_id, run.security_findings)
        self._save_run(run_id, set(changes))
        if changes:
            event(run_id, "info", "state", f"run updated: {changes}")

    def mark_agent(self, run_id: str, agent: str, status: AgentStatus, **kwargs: Any) -> None:
        """
        Update an agent's status and record related metadata.

        Args:
            run_id (str): The run ID.
            agent (str): The name of the agent.
            status (AgentStatus): The new status to set.
            **kwargs: Additional attributes to update on the agent.
        """
        run = self._require(run_id)
        a = run.agents[agent]
        a.status = status
        now = datetime.now(timezone.utc).isoformat()
        if status == AgentStatus.running and not a.started_at:
            a.started_at = now
        if status in {AgentStatus.success, AgentStatus.error, AgentStatus.skipped}:
            a.ended_at = now
        for k, v in kwargs.items():
            if hasattr(a, k):
                setattr(a, k, v)
        self._save_agent(run_id, agent)
        event(run_id, _event_level(status), agent, f"agent -> {status.value}",
              attempts=a.attempts, error=a.last_error if status == AgentStatus.error else None)

    def set_specification(self, run_id: str, spec: dict[str, Any]) -> None:
        """Store the parsed specification for a run."""
        self._require(run_id).specification = spec
        self._save_run(run_id, {"specification"})
        event(run_id, "info", "state", "specification stored", features=len(spec.get("features", [])))

    def set_architecture(self, run_id: str, arch: dict[str, Any]) -> None:
        """Store the architecture design for a run."""
        self._require(run_id).architecture = arch
        self._save_run(run_id, {"architecture"})
        event(run_id, "info", "state", "architecture stored")

    def set_test_results(self, run_id: str, results: dict[str, Any]) -> None:
        """Store the execution results of tests for a run."""
        self._require(run_id).test_results = results
        self._save_run(run_id, {"test_results"})
        event(run_id, "info", "state", "test results stored",
              passed=results.get("passed"), failed=results.get("tests_failed"))

    def set_summary(self, run_id: str, summary: dict[str, Any]) -> None:
        """Store the final execution summary for a run."""
        self._require(run_id).summary_report = summary
        self._save_run(run_id, {"summary_report"})
        event(run_id, "success", "state", "summary report stored")

    # ---------- public API: tasks ----------
    def add_task(self, run_id: str, title: str, detail: str = "", **extras: Any) -> Task:
        """
        Add a new implementation task to a run.

        Returns:
            Task: The newly created task.
        """
        task = Task(title=title, detail=detail, **extras)
        self._require(run_id).tasks.append(task)
        self._save_task(run_id, task)
        event(run_id, "info", "state", f"task added · {title}", task_id=task.id)
        return task

    def mark_task(self, run_id: str, task_id: str, status: TaskStatus) -> None:
        """Update the status of a specific task."""
        task = self._find_task(run_id, task_id)
        if task is None:
            return
        task.status = status
        self._save_task(run_id, task)
        event(run_id, _task_event_level(status), "state", f"task -> {status.value}", task_id=task_id)

    def set_task_test_file(self, run_id: str, task_id: str, path: str) -> None:
        """Set the test file path for a given task."""
        self.update_task(run_id, task_id, test_file_path=path)
        event(run_id, "info", "state", f"task test file set · {path}", task_id=task_id)

    def set_task_code_files(self, run_id: str, task_id: str, paths: list[str]) -> None:
        """Set the list of source code files created for a task."""
        self.update_task(run_id, task_id, code_file_paths=list(paths))
        event(run_id, "info", "state", f"task code files set · {len(paths)} file(s)", task_id=task_id)

    def update_task(self, run_id: str, task_id: str, **fields: Any) -> None:
        """Update arbitrary fields on a task (one row written)."""
        task = self._find_task(run_id, task_id)
        if task is None:
            return
        for k, v in fields.items():
            if hasattr(task, k):
                setattr(task, k, v)
        self._save_task(run_id, task)

    def clear_tasks(self, run_id: str) -> None:
        """Drop the current plan (used when a human rejects it)."""
        run = self._require(run_id)
        run.tasks = []
        self._after_write(run_id, self.repo.delete_tasks(run_id, self._now(run), self._versions.get(run_id)))
        self._save_run(run_id, {"plan_feedback", "human_guidance", "security_guidance"})  # plan_feedback etc. may have been appended in place
        event(run_id, "warn", "state", "plan cleared for re-planning")

    # ---------- checkpoints (FR-17) ----------
    def add_checkpoint(self, run_id: str, record: dict[str, Any], snapshot: dict[str, Any]) -> None:
        """Persist a checkpoint record + its state snapshot."""
        run = self._require(run_id)
        self.repo.add_checkpoint(run_id, record, snapshot)
        run.checkpoints.append(record)
        self._save_run(run_id, set())

    def remove_checkpoint(self, run_id: str, cp_id: str) -> None:
        """Delete a checkpoint row (pruning)."""
        run = self._require(run_id)
        self.repo.remove_checkpoint(cp_id)
        run.checkpoints = [c for c in run.checkpoints if c["id"] != cp_id]

    def checkpoint_state(self, cp_id: str) -> dict[str, Any] | None:
        """The RunState snapshot stored with a checkpoint."""
        return self.repo.checkpoint_state(cp_id)

    def restore_snapshot(self, run_id: str, data: dict[str, Any]) -> RunState:
        """
        Replace the workflow fields of a run with a checkpoint snapshot.

        History (approvals, metrics, guardrail events, checkpoints) is kept so
        the rollback itself stays auditable.
        """
        current = self._require(run_id).model_dump(mode="json")
        merged = {**current, **{k: v for k, v in data.items() if k not in PRESERVED_ON_RESTORE}}
        self._runs[run_id] = RunState(**merged)
        self._save_all(run_id)
        return self._runs[run_id]

    # ---------- staging (FR-09) ----------
    def set_staged_changes(self, run_id: str, changes: list[dict[str, Any]]) -> None:
        """Replace the list of staged (not yet applied) file changes."""
        self._require(run_id).staged_changes = changes
        self._save_run(run_id, {"staged_changes"})

    # ---------- human-in-the-loop ----------
    def request_approval(self, run_id: str, kind: str, title: str, payload: dict[str, Any]) -> dict[str, Any]:
        """
        Open a human checkpoint and pause the run.

        Args:
            run_id (str): The run ID.
            kind (str): ``plan`` | ``code`` | ``escalation`` | ``security``.
            title (str): Short human-readable title.
            payload (dict[str, Any]): Data the reviewer needs to decide.

        Returns:
            dict[str, Any]: The approval record.
        """
        run = self._require(run_id)
        record = {
            "id": str(uuid.uuid4()), "kind": kind, "title": title, "status": "pending",
            "payload": payload, "requested_at": datetime.now(timezone.utc).isoformat(),
            "decided_at": None, "decision": None, "feedback": None,
        }
        run.pending_approval = record
        run.status = RunStatus.awaiting_input
        self.repo.upsert_approval(run_id, record)
        self._save_run(run_id, {"pending_approval", "status"})
        event(run_id, "warn", "hitl", f"checkpoint opened · {kind} · {title}")
        return record

    def resolve_approval(self, run_id: str, decision: str, feedback: str | None = None) -> dict[str, Any]:
        """Close the pending checkpoint with the human's decision."""
        run = self._require(run_id)
        record = dict(run.pending_approval or {})
        record.update(status="resolved", decision=decision, feedback=feedback or None,
                      decided_at=datetime.now(timezone.utc).isoformat())
        history = {k: v for k, v in record.items() if k != "payload"}
        run.approvals.append(history)
        run.pending_approval = None
        run.metrics["human_interventions"] = run.metrics.get("human_interventions", 0) + 1
        if record.get("id"):
            self.repo.upsert_approval(run_id, record)
        self._save_run(run_id, {"pending_approval", "metrics"})
        event(run_id, "info", "hitl", f"checkpoint resolved · {record.get('kind')} · {decision}",
              feedback=(feedback or "")[:200])
        return record

    def count_intervention(self, run_id: str) -> None:
        """Count a human interaction that is not an approval (e.g. answers)."""
        m = self._require(run_id).metrics
        m["human_interventions"] = m.get("human_interventions", 0) + 1
        self._save_run(run_id, {"metrics"})

    # ---------- observability (NFR-02 / NFR-06) ----------
    def record_llm_call(self, run_id: str, agent: str, ok: bool, prompt_tokens: int = 0,
                        completion_tokens: int = 0, model: str | None = None,
                        latency_ms: int | None = None, error: str | None = None) -> None:
        """Insert one ``llm_calls`` row and update the run's running totals."""
        run = self.get(run_id)
        if run is None:
            return
        self.repo.insert_llm_call(run_id, agent, ok, int(prompt_tokens or 0), int(completion_tokens or 0),
                                  model, latency_ms, error)
        m = run.metrics
        m["api_calls"] = m.get("api_calls", 0) + 1
        if not ok:
            m["failed_api_calls"] = m.get("failed_api_calls", 0) + 1
        m["prompt_tokens"] = m.get("prompt_tokens", 0) + int(prompt_tokens or 0)
        m["completion_tokens"] = m.get("completion_tokens", 0) + int(completion_tokens or 0)
        per = m.setdefault("per_agent", {})
        per[agent] = per.get(agent, 0) + 1
        self._save_run(run_id, {"metrics"})

    def bump_metric(self, run_id: str, key: str, by: int = 1) -> None:
        """Increment a numeric metric (files_written, test_runs, ...)."""
        m = self._require(run_id).metrics
        m[key] = m.get(key, 0) + by
        self._save_run(run_id, {"metrics"})

    def add_guardrail_event(self, run_id: str, record: dict[str, Any]) -> None:
        """Append a guardrail violation / security flag (insert-only table)."""
        rec = {"ts": datetime.now(timezone.utc).isoformat(), **record}
        self._require(run_id).guardrail_events.append(rec)
        self.repo.insert_guardrail(run_id, rec)
        event(run_id, "warn", "guardrails", f"{rec.get('type')} · {rec.get('rule')} · {rec.get('path', '')}",
              detail=rec.get("detail"))


def _event_level(status: AgentStatus) -> str:
    """
    Map an AgentStatus to a logging event level.

    Args:
        status (AgentStatus): The agent's status.

    Returns:
        str: The log level.
    """
    return {
        AgentStatus.running: "running",
        AgentStatus.success: "success",
        AgentStatus.error: "error",
        AgentStatus.skipped: "warn",
        AgentStatus.idle: "info",
        AgentStatus.awaiting: "warn",
    }[status]


def _task_event_level(status: TaskStatus) -> str:
    """
    Map a TaskStatus to a logging event level.

    Args:
        status (TaskStatus): The task's status.

    Returns:
        str: The log level.
    """
    return {
        TaskStatus.pending: "info",
        TaskStatus.in_progress: "running",
        TaskStatus.passed: "success",
        TaskStatus.failed: "error",
        TaskStatus.skipped: "warn",
    }[status]


# module-level singleton
state_manager = StateManager()
