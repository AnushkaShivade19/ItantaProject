"""
Repository — the only module that issues SQL.

Write strategy (the core optimisation)
--------------------------------------
The previous file store re-serialised the **whole run** on every mutation
(≈120 full rewrites / ~0.9 MB for a one-task run, growing O(n²) with tasks
and diffs). Here each mutation writes only what changed, in ONE transaction:

=======================  ===============================================
StateManager call        SQL
=======================  ===============================================
mark_agent               upsert 1 ``agent_states`` row + version bump
add_task / update_task   upsert 1 ``tasks`` row        + version bump
update_run, set_*        update 1 ``runs`` row         (version bump)
record_llm_call          insert 1 ``llm_calls`` row    + runs.metrics
add_guardrail_event      insert 1 ``guardrail_events`` row
event (logger)           insert 1 ``events`` row       (append-only)
=======================  ===============================================

Every write bumps ``runs.version`` with an **optimistic check**
(``WHERE version = :expected``). If another process (e.g. the CLI while the
server is running) wrote in between, the conflict is detected, logged and
resolved last-writer-wins; readers use the version to refresh stale caches.

Returns plain dicts (never ORM objects) so ``core.state_manager`` owns the
pydantic models and there is no import cycle.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import Engine, Table, case, delete, func, select, update

from db.engine import get_engine
from db.models import (
    AgentStateRow,
    ApprovalRow,
    CheckpointRow,
    EventRow,
    GuardrailEventRow,
    LLMCallRow,
    ProjectFileRow,
    RunRow,
    SecurityFindingRow,
    TaskRow,
)

RUN_DOC_FIELDS = (
    "specification", "architecture", "test_results", "summary_report", "security_report",
    "pending_approval", "staged_changes", "metrics", "plan_feedback", "human_guidance",
    "security_guidance",
)
RUN_SCALAR_FIELDS = (
    "status", "phase", "spec_input", "output_dir", "recovery_loops", "security_fix_loops",
    "accept_failures", "security_fix_pending", "rolled_back_to",
)
TASK_COLUMNS = [c.name for c in TaskRow.__table__.columns if c.name not in {"run_id", "seq"}]
AGENT_COLUMNS = [c.name for c in AgentStateRow.__table__.columns if c.name != "run_id"]


# ------------------------------------------------------------------ helpers
def _to_dt(value: Any) -> datetime:
    if isinstance(value, datetime):
        dt = value
    else:
        dt = datetime.fromisoformat(str(value)) if value else datetime.now(timezone.utc)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).isoformat()


def _jsonable(value: Any) -> Any:
    """Make arbitrary event payloads JSON-safe."""
    return json.loads(json.dumps(value, default=str))


def _insert_fn(conn):
    name = conn.dialect.name
    if name == "sqlite":
        from sqlalchemy.dialects.sqlite import insert
    elif name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    else:  # pragma: no cover
        raise RuntimeError(f"unsupported dialect: {name}")
    return insert


def _upsert(conn, table: Table, rows: list[dict[str, Any]], keys: list[str]) -> None:
    if not rows:
        return
    stmt = _insert_fn(conn)(table).values(rows)
    stmt = stmt.on_conflict_do_update(
        index_elements=keys,
        set_={c: stmt.excluded[c] for c in rows[0] if c not in keys},
    )
    conn.execute(stmt)


class ConcurrentWrite:
    """Outcome of a version bump."""

    def __init__(self, version: int, conflicted: bool) -> None:
        self.version = version
        self.conflicted = conflicted


class RunRepository:
    """Persistence for runs and their child tables."""

    def __init__(self, engine: Engine | None = None) -> None:
        self.engine = engine or get_engine()

    # ============================================================== versioning
    @staticmethod
    def _bump(conn, run_id: str, expected: int | None, values: dict[str, Any]) -> ConcurrentWrite:
        """Update the run row + version with an optimistic check."""
        table = RunRow.__table__
        stmt = update(table).where(table.c.id == run_id)
        if expected is not None:
            row = conn.execute(
                stmt.where(table.c.version == expected)
                .values(**values, version=table.c.version + 1)
                .returning(table.c.version)
            ).first()
            if row is not None:
                return ConcurrentWrite(row[0], False)
        row = conn.execute(stmt.values(**values, version=table.c.version + 1).returning(table.c.version)).first()
        return ConcurrentWrite(row[0] if row else 0, expected is not None)

    def version(self, run_id: str) -> int | None:
        """Current version of a run (cheap PK lookup) — None if it does not exist."""
        with self.engine.connect() as conn:
            return conn.execute(select(RunRow.version).where(RunRow.id == run_id)).scalar()

    # ============================================================== run rows
    @staticmethod
    def _run_values(run: dict[str, Any]) -> dict[str, Any]:
        values = {k: run.get(k) for k in RUN_SCALAR_FIELDS + RUN_DOC_FIELDS}
        values["updated_at"] = _to_dt(run.get("updated_at"))
        values["project_name"] = ((run.get("specification") or {}).get("project_name") or None)
        return values

    def insert_run(self, run: dict[str, Any]) -> int:
        """Insert a new run with its agent rows. Returns the version (1)."""
        with self.engine.begin() as conn:
            conn.execute(RunRow.__table__.insert().values(
                id=run["id"], version=1, created_at=_to_dt(run["created_at"]), **self._run_values(run)))
            _upsert(conn, AgentStateRow.__table__,
                    [{"run_id": run["id"], **{k: a.get(k) for k in AGENT_COLUMNS}} for a in run["agents"].values()],
                    ["run_id", "name"])
        return 1

    def save_run_row(self, run: dict[str, Any], expected: int | None,
                     columns: set[str] | None = None) -> ConcurrentWrite:
        """
        Write the runs row.

        Args:
            run (dict): Run document.
            expected (int | None): Version the caller last saw (optimistic check).
            columns (set[str] | None): Only these columns (+ ``updated_at``) are
                written — e.g. a metrics bump does not rewrite the specification JSON.
                None writes every column.
        """
        values = self._run_values(run)
        if columns is not None:
            keep = set(columns) | {"updated_at"}
            if "specification" in keep:
                keep.add("project_name")
            values = {k: v for k, v in values.items() if k in keep}
        with self.engine.begin() as conn:
            return self._bump(conn, run["id"], expected, values)

    def touch(self, conn, run_id: str, updated_at: str, expected: int | None) -> ConcurrentWrite:
        return self._bump(conn, run_id, expected, {"updated_at": _to_dt(updated_at)})

    # ============================================================== children
    def save_agent(self, run_id: str, agent: dict[str, Any], updated_at: str,
                   expected: int | None) -> ConcurrentWrite:
        """Upsert one agent row."""
        with self.engine.begin() as conn:
            _upsert(conn, AgentStateRow.__table__,
                    [{"run_id": run_id, **{k: agent.get(k) for k in AGENT_COLUMNS}}], ["run_id", "name"])
            return self.touch(conn, run_id, updated_at, expected)

    def save_task(self, run_id: str, task: dict[str, Any], seq: int, updated_at: str,
                  expected: int | None) -> ConcurrentWrite:
        """Upsert one task row."""
        with self.engine.begin() as conn:
            _upsert(conn, TaskRow.__table__,
                    [{"run_id": run_id, "seq": seq, **{k: task.get(k) for k in TASK_COLUMNS}}], ["run_id", "id"])
            return self.touch(conn, run_id, updated_at, expected)

    def delete_tasks(self, run_id: str, updated_at: str, expected: int | None) -> ConcurrentWrite:
        with self.engine.begin() as conn:
            conn.execute(delete(TaskRow).where(TaskRow.run_id == run_id))
            return self.touch(conn, run_id, updated_at, expected)

    def save_findings(self, run_id: str, findings: list[dict[str, Any]]) -> None:
        """Replace a run's security findings (small set; resolution states change)."""
        with self.engine.begin() as conn:
            conn.execute(delete(SecurityFindingRow).where(SecurityFindingRow.run_id == run_id))
            rows = [{"run_id": run_id, "id": f["id"], "seq": i, "severity": f.get("severity", "medium"),
                     "status": f.get("status", "open"), "file": f.get("file"), "category": f.get("category"),
                     "data": _jsonable(f)} for i, f in enumerate(findings) if f.get("id")]
            if rows:
                conn.execute(SecurityFindingRow.__table__.insert(), rows)

    def save_all(self, run: dict[str, Any], expected: int | None) -> ConcurrentWrite:
        """Full write of a run (restore / migration). One transaction."""
        rid = run["id"]
        with self.engine.begin() as conn:
            exists = conn.execute(select(RunRow.id).where(RunRow.id == rid)).scalar()
            if not exists:
                conn.execute(RunRow.__table__.insert().values(
                    id=rid, version=0, created_at=_to_dt(run["created_at"]), **self._run_values(run)))
            _upsert(conn, AgentStateRow.__table__,
                    [{"run_id": rid, **{k: a.get(k) for k in AGENT_COLUMNS}} for a in run["agents"].values()],
                    ["run_id", "name"])
            conn.execute(delete(TaskRow).where(TaskRow.run_id == rid))
            if run.get("tasks"):
                conn.execute(TaskRow.__table__.insert(), [
                    {"run_id": rid, "seq": i, **{k: t.get(k) for k in TASK_COLUMNS}}
                    for i, t in enumerate(run["tasks"])])
            result = self._bump(conn, rid, expected if exists else None, self._run_values(run))
        self.save_findings(rid, run.get("security_findings") or [])
        return result

    # ============================================================== reads
    def load(self, run_id: str) -> tuple[dict[str, Any], int] | None:
        """Assemble the full run document from all tables. Returns (data, version)."""
        with self.engine.connect() as conn:
            runs = RunRow.__table__
            row = conn.execute(select(runs).where(runs.c.id == run_id)).mappings().first()
            if row is None:
                return None
            data: dict[str, Any] = {k: row[k] for k in ("id",) + RUN_SCALAR_FIELDS + RUN_DOC_FIELDS}
            data["created_at"] = _iso(row["created_at"])
            data["updated_at"] = _iso(row["updated_at"])
            data["agents"] = {
                a["name"]: dict(a) for a in conn.execute(
                    select(*[AgentStateRow.__table__.c[c] for c in AGENT_COLUMNS])
                    .where(AgentStateRow.run_id == run_id)).mappings()
            }
            data["tasks"] = [dict(t) for t in conn.execute(
                select(*[TaskRow.__table__.c[c] for c in TASK_COLUMNS])
                .where(TaskRow.run_id == run_id).order_by(TaskRow.seq)).mappings()]
            data["approvals"] = [dict(a) for a in conn.execute(
                select(ApprovalRow.id, ApprovalRow.kind, ApprovalRow.title, ApprovalRow.status,
                       ApprovalRow.decision, ApprovalRow.feedback, ApprovalRow.requested_at, ApprovalRow.decided_at)
                .where(ApprovalRow.run_id == run_id, ApprovalRow.status == "resolved")
                .order_by(ApprovalRow.requested_at)).mappings()]
            data["guardrail_events"] = list(conn.execute(
                select(GuardrailEventRow.data).where(GuardrailEventRow.run_id == run_id)
                .order_by(GuardrailEventRow.id)).scalars())
            data["security_findings"] = list(conn.execute(
                select(SecurityFindingRow.data).where(SecurityFindingRow.run_id == run_id)
                .order_by(SecurityFindingRow.seq)).scalars())
            data["checkpoints"] = [
                {"id": c.id, "label": c.label, "stage": c.stage, "passing": c.passing,
                 "created_at": c.created_at, **(c.meta or {})}
                for c in conn.execute(
                    select(CheckpointRow.id, CheckpointRow.label, CheckpointRow.stage, CheckpointRow.passing,
                           CheckpointRow.created_at, CheckpointRow.meta)
                    .where(CheckpointRow.run_id == run_id).order_by(CheckpointRow.seq))
            ]
            return data, int(row["version"])

    def list_summaries(self, limit: int = 50, offset: int = 0, status: str | None = None) -> list[dict[str, Any]]:
        """Lightweight run list (no documents) — uses ix_runs_created / ix_runs_status_updated."""
        task_count = (select(func.count()).select_from(TaskRow)
                      .where(TaskRow.run_id == RunRow.id).correlate(RunRow).scalar_subquery())
        passed = (select(func.count()).select_from(TaskRow)
                  .where(TaskRow.run_id == RunRow.id, TaskRow.test_status == "passed")
                  .correlate(RunRow).scalar_subquery())
        file_count = (select(func.count()).select_from(ProjectFileRow)
                      .where(ProjectFileRow.run_id == RunRow.id).correlate(RunRow).scalar_subquery())
        stmt = (select(RunRow.id, RunRow.status, RunRow.phase, RunRow.project_name, RunRow.spec_input,
                       RunRow.created_at, RunRow.updated_at, RunRow.recovery_loops,
                       task_count.label("task_count"), passed.label("tasks_passed"),
                       file_count.label("file_count"))
                .order_by(RunRow.created_at.desc()).limit(limit).offset(offset))
        if status:
            stmt = stmt.where(RunRow.status == status)
        with self.engine.connect() as conn:
            return [{**dict(r), "created_at": _iso(r.created_at), "updated_at": _iso(r.updated_at)}
                    for r in conn.execute(stmt).mappings()]

    def stale_running(self, older_than_s: int) -> list[str]:
        """Runs still marked running/pending whose last write is older than the cutoff."""
        cutoff = datetime.now(timezone.utc).timestamp() - older_than_s
        cutoff_dt = datetime.fromtimestamp(cutoff, tz=timezone.utc)
        with self.engine.connect() as conn:
            return list(conn.execute(
                select(RunRow.id).where(RunRow.status.in_(("running", "pending")),
                                        RunRow.updated_at < cutoff_dt)).scalars())

    def count_runs(self) -> int:
        with self.engine.connect() as conn:
            return int(conn.execute(select(func.count()).select_from(RunRow)).scalar() or 0)

    def find_ids(self, prefix: str) -> list[str]:
        with self.engine.connect() as conn:
            return list(conn.execute(select(RunRow.id).where(RunRow.id.like(f"{prefix}%")).limit(5)).scalars())

    def delete_run(self, run_id: str) -> None:
        """Delete a run and (via ON DELETE CASCADE) all child rows; events explicitly."""
        with self.engine.begin() as conn:
            conn.execute(delete(EventRow).where(EventRow.run_id == run_id))
            conn.execute(delete(RunRow).where(RunRow.id == run_id))

    # ============================================================== project files
    def sync_project_files(self, run_id: str, files: dict[str, str]) -> dict[str, int]:
        """
        Make the stored project tree equal ``files`` (path → text) in one transaction.

        Only changed files are rewritten (compared by SHA-256); files that no
        longer exist are deleted.

        Returns:
            dict[str, int]: ``{written, deleted, unchanged}``.
        """
        import hashlib

        now = datetime.now(timezone.utc)
        table = ProjectFileRow.__table__
        with self.engine.begin() as conn:
            if conn.execute(select(RunRow.id).where(RunRow.id == run_id)).first() is None:
                return {"written": 0, "deleted": 0, "unchanged": 0}
            stored = dict(conn.execute(select(table.c.path, table.c.sha256).where(table.c.run_id == run_id)).all())
            rows = []
            for path, content in files.items():
                digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
                if stored.get(path) != digest:
                    rows.append({"run_id": run_id, "path": path, "content": content,
                                 "bytes": len(content.encode("utf-8")), "sha256": digest, "updated_at": now})
            gone = [p for p in stored if p not in files]
            if gone:
                conn.execute(delete(table).where(table.c.run_id == run_id, table.c.path.in_(gone)))
            for i in range(0, len(rows), 200):
                _upsert(conn, table, rows[i:i + 200], ["run_id", "path"])
        return {"written": len(rows), "deleted": len(gone), "unchanged": len(files) - len(rows)}

    def project_files(self, run_id: str, with_content: bool = True) -> list[dict[str, Any]]:
        """Stored files of a run, sorted by path."""
        t = ProjectFileRow.__table__
        cols = [t.c.path, t.c.bytes, t.c.sha256, t.c.updated_at] + ([t.c.content] if with_content else [])
        with self.engine.connect() as conn:
            return [{**dict(r), "updated_at": _iso(r.updated_at)}
                    for r in conn.execute(select(*cols).where(t.c.run_id == run_id).order_by(t.c.path)).mappings()]

    def project_file(self, run_id: str, path: str) -> str | None:
        t = ProjectFileRow.__table__
        with self.engine.connect() as conn:
            return conn.execute(select(t.c.content).where(t.c.run_id == run_id, t.c.path == path)).scalar()

    # ============================================================== append-only logs
    def insert_event(self, ev: dict[str, Any]) -> int:
        """Append one activity-log event; returns its monotonic id."""
        extra = {k: v for k, v in ev.items() if k not in {"ts", "run_id", "level", "agent", "message"}}
        with self.engine.begin() as conn:
            res = conn.execute(EventRow.__table__.insert().values(
                run_id=ev["run_id"], ts=_to_dt(ev["ts"]), level=ev["level"], agent=ev["agent"],
                message=ev["message"], data=_jsonable(extra) if extra else None))
            return int(res.inserted_primary_key[0])

    def events(self, run_id: str, after_id: int | None = None, since_ts: str | None = None,
               limit: int | None = None) -> list[dict[str, Any]]:
        """Events for a run in order — ``after_id`` uses the (run_id, id) index for incremental polling."""
        ev = EventRow.__table__
        stmt = select(ev).where(ev.c.run_id == run_id)
        if after_id is not None:
            stmt = stmt.where(ev.c.id > after_id)
        if since_ts:
            stmt = stmt.where(ev.c.ts > _to_dt(since_ts))
        stmt = stmt.order_by(ev.c.id)
        if limit:
            stmt = stmt.limit(limit)
        with self.engine.connect() as conn:
            return [{"id": e.id, "ts": _iso(e.ts), "run_id": e.run_id, "level": e.level,
                     "agent": e.agent, "message": e.message, **(e.data or {})}
                    for e in conn.execute(stmt)]

    def insert_llm_call(self, run_id: str, agent: str, ok: bool, prompt_tokens: int,
                        completion_tokens: int, model: str | None, latency_ms: int | None,
                        error: str | None) -> None:
        with self.engine.begin() as conn:
            conn.execute(LLMCallRow.__table__.insert().values(
                run_id=run_id, agent=agent, ok=ok, prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens, model=model, latency_ms=latency_ms,
                error=(error or None) and error[:2000], ts=datetime.now(timezone.utc)))

    def insert_guardrail(self, run_id: str, rec: dict[str, Any]) -> None:
        with self.engine.begin() as conn:
            conn.execute(GuardrailEventRow.__table__.insert().values(
                run_id=run_id, ts=rec.get("ts"), type=rec.get("type"), rule=rec.get("rule"),
                path=rec.get("path"), severity=rec.get("severity"), agent=rec.get("agent"),
                data=_jsonable(rec)))

    def upsert_approval(self, run_id: str, rec: dict[str, Any]) -> None:
        with self.engine.begin() as conn:
            _upsert(conn, ApprovalRow.__table__, [{
                "id": rec["id"], "run_id": run_id, "kind": rec.get("kind"), "title": rec.get("title", ""),
                "status": rec.get("status"), "decision": rec.get("decision"), "feedback": rec.get("feedback"),
                "requested_at": rec.get("requested_at"), "decided_at": rec.get("decided_at"),
            }], ["id"])

    # ============================================================== checkpoints
    def add_checkpoint(self, run_id: str, rec: dict[str, Any], state: dict[str, Any]) -> None:
        meta = {k: v for k, v in rec.items() if k not in {"id", "label", "stage", "passing", "created_at"}}
        with self.engine.begin() as conn:
            seq = conn.execute(select(func.coalesce(func.max(CheckpointRow.seq), -1) + 1)
                               .where(CheckpointRow.run_id == run_id)).scalar()
            conn.execute(CheckpointRow.__table__.insert().values(
                id=rec["id"], run_id=run_id, seq=seq, label=rec["label"], stage=rec["stage"],
                passing=rec["passing"], created_at=rec["created_at"], meta=_jsonable(meta),
                state=_jsonable(state)))

    def remove_checkpoint(self, cp_id: str) -> None:
        with self.engine.begin() as conn:
            conn.execute(delete(CheckpointRow).where(CheckpointRow.id == cp_id))

    def checkpoint_state(self, cp_id: str) -> dict[str, Any] | None:
        with self.engine.connect() as conn:
            return conn.execute(select(CheckpointRow.state).where(CheckpointRow.id == cp_id)).scalar()

    # ============================================================== analytics
    def analytics(self) -> dict[str, Any]:
        """Cross-run aggregates — the queries a file store cannot answer cheaply."""
        with self.engine.connect() as conn:
            by_status = dict(conn.execute(select(RunRow.status, func.count()).group_by(RunRow.status)).all())
            tasks = conn.execute(select(
                func.count(), func.sum(TaskRow.tests_passed), func.sum(TaskRow.tests_failed),
                func.sum(case((TaskRow.red_phase == "failing_as_expected", 1), else_=0)),
            )).one()
            llm = [dict(r) for r in conn.execute(
                select(LLMCallRow.agent, func.count().label("calls"),
                       func.sum(case((LLMCallRow.ok.is_(False), 1), else_=0)).label("failed"),
                       func.sum(LLMCallRow.prompt_tokens).label("prompt_tokens"),
                       func.sum(LLMCallRow.completion_tokens).label("completion_tokens"),
                       func.avg(LLMCallRow.latency_ms).label("avg_latency_ms"))
                .group_by(LLMCallRow.agent).order_by(func.count().desc())).mappings()]
            rules = [dict(r) for r in conn.execute(
                select(GuardrailEventRow.rule, GuardrailEventRow.type, func.count().label("count"))
                .group_by(GuardrailEventRow.rule, GuardrailEventRow.type)
                .order_by(func.count().desc()).limit(10)).mappings()]
            findings = [dict(r) for r in conn.execute(
                select(SecurityFindingRow.severity, SecurityFindingRow.status, func.count().label("count"))
                .group_by(SecurityFindingRow.severity, SecurityFindingRow.status)).mappings()]
            decisions = [dict(r) for r in conn.execute(
                select(ApprovalRow.kind, ApprovalRow.decision, func.count().label("count"))
                .where(ApprovalRow.status == "resolved")
                .group_by(ApprovalRow.kind, ApprovalRow.decision)).mappings()]
            avg_loops = conn.execute(select(func.avg(RunRow.recovery_loops))).scalar()
        total_tests = (tasks[1] or 0) + (tasks[2] or 0)
        for row in llm:
            row["avg_latency_ms"] = round(float(row["avg_latency_ms"]), 1) if row["avg_latency_ms"] else None
        return {
            "runs_by_status": by_status,
            "tasks": {"total": tasks[0] or 0, "tests_passed": tasks[1] or 0, "tests_failed": tasks[2] or 0,
                      "pass_rate": round(100.0 * (tasks[1] or 0) / total_tests, 1) if total_tests else 0.0,
                      "red_phase_verified": tasks[3] or 0},
            "avg_recovery_loops": round(float(avg_loops), 2) if avg_loops is not None else 0.0,
            "llm_by_agent": llm,
            "top_guardrail_rules": rules,
            "security_findings": findings,
            "human_decisions": decisions,
        }
