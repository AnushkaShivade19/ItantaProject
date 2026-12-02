"""
Relational schema for the framework (SQLAlchemy 2.0 declarative models).

Design
------
* **Relational where the data is relational** — a run owns agents, tasks,
  approvals, events, LLM calls, guardrail events, security findings and
  checkpoints (1-to-many, ``ON DELETE CASCADE``).
* **JSON columns where the data is a document** — LLM-produced artifacts
  (specification, architecture, test results, reports) have a shape the
  framework does not control; JSON keeps them flexible. On PostgreSQL the
  ``JSON`` type becomes ``JSONB``.
* **Append-only logs** (``events``, ``llm_calls``, ``guardrail_events``,
  ``approvals``) are insert-only — they double as the audit trail (NFR-02).
* **Optimistic version counter** on ``runs`` lets a second process (CLI +
  server) detect that its cached copy is stale.

ER overview::

    runs 1─┬─* agent_states      (run_id, name)            PK
           ├─* tasks             (run_id, id)              PK, ordered by seq
           ├─* events            id ↑ autoincrement        idx (run_id, id)
           ├─* llm_calls         id ↑                      idx (run_id), (agent)
           ├─* approvals         id (uuid)                 idx (run_id), (kind, status)
           ├─* guardrail_events  id ↑                      idx (run_id), (rule)
           ├─* security_findings (run_id, id)              PK, idx (severity)
           ├─* checkpoints       id                        idx (run_id, seq)
           └─* project_files     (run_id, path)            PK — the generated code itself
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    DateTime,
    Engine,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    select,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

SCHEMA_VERSION = 1

# JSON on SQLite (JSON1), JSONB (indexable, binary) on PostgreSQL.
JSONType = JSON().with_variant(JSONB(), "postgresql")
# BIGINT autoincrement on PostgreSQL; SQLite requires INTEGER for ROWID aliasing.
BigId = BigInteger().with_variant(Integer(), "sqlite")
TZDateTime = DateTime(timezone=True)


class Base(DeclarativeBase):
    """Declarative base for all tables."""


def _run_fk() -> ForeignKey:
    return ForeignKey("runs.id", ondelete="CASCADE")


class SchemaMeta(Base):
    __tablename__ = "schema_meta"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(String(255))


class RunRow(Base):
    __tablename__ = "runs"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    phase: Mapped[str] = mapped_column(String(64), default="")
    project_name: Mapped[str | None] = mapped_column(String(200))
    spec_input: Mapped[str] = mapped_column(Text, default="")
    output_dir: Mapped[str | None] = mapped_column(String(500))
    created_at: Mapped[datetime] = mapped_column(TZDateTime, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(TZDateTime, nullable=False)
    # loop / flag scalars (queryable)
    recovery_loops: Mapped[int] = mapped_column(Integer, default=0)
    security_fix_loops: Mapped[int] = mapped_column(Integer, default=0)
    accept_failures: Mapped[bool] = mapped_column(Boolean, default=False)
    security_fix_pending: Mapped[bool] = mapped_column(Boolean, default=False)
    rolled_back_to: Mapped[str | None] = mapped_column(String(64))
    # documents (LLM-shaped / nested)
    specification: Mapped[dict | None] = mapped_column(JSONType)
    architecture: Mapped[dict | None] = mapped_column(JSONType)
    test_results: Mapped[dict | None] = mapped_column(JSONType)
    summary_report: Mapped[dict | None] = mapped_column(JSONType)
    security_report: Mapped[dict | None] = mapped_column(JSONType)
    pending_approval: Mapped[dict | None] = mapped_column(JSONType)
    staged_changes: Mapped[list | None] = mapped_column(JSONType)
    metrics: Mapped[dict | None] = mapped_column(JSONType)
    plan_feedback: Mapped[list | None] = mapped_column(JSONType)
    human_guidance: Mapped[list | None] = mapped_column(JSONType)
    security_guidance: Mapped[list | None] = mapped_column(JSONType)

    __table_args__ = (
        Index("ix_runs_status_updated", "status", "updated_at"),
        Index("ix_runs_created", "created_at"),
        Index("ix_runs_project", "project_name"),
    )


class AgentStateRow(Base):
    __tablename__ = "agent_states"

    run_id: Mapped[str] = mapped_column(String(64), _run_fk(), primary_key=True)
    name: Mapped[str] = mapped_column(String(64), primary_key=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    started_at: Mapped[str | None] = mapped_column(String(40))
    ended_at: Mapped[str | None] = mapped_column(String(40))
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str | None] = mapped_column(Text)
    output_summary: Mapped[str | None] = mapped_column(Text)


class TaskRow(Base):
    __tablename__ = "tasks"

    run_id: Mapped[str] = mapped_column(String(64), _run_fk(), primary_key=True)
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    seq: Mapped[int] = mapped_column(Integer, nullable=False)  # plan order
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    detail: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    depends_on: Mapped[list] = mapped_column(JSONType, default=list)
    files: Mapped[list] = mapped_column(JSONType, default=list)
    code_file_paths: Mapped[list] = mapped_column(JSONType, default=list)
    test_focus: Mapped[str] = mapped_column(Text, default="")
    test_file_path: Mapped[str | None] = mapped_column(String(500))
    risk_level: Mapped[str] = mapped_column(String(16), default="low")
    estimated_file_scope: Mapped[int] = mapped_column(Integer, default=0)
    checkpoint: Mapped[bool] = mapped_column(Boolean, default=False)
    red_phase: Mapped[str | None] = mapped_column(String(32))
    test_status: Mapped[str | None] = mapped_column(String(16))
    tests_passed: Mapped[int] = mapped_column(Integer, default=0)
    tests_failed: Mapped[int] = mapped_column(Integer, default=0)
    last_test_output: Mapped[str] = mapped_column(Text, default="")
    designer_done: Mapped[bool] = mapped_column(Boolean, default=False)
    coder_done: Mapped[bool] = mapped_column(Boolean, default=False)
    rewrite_test: Mapped[bool] = mapped_column(Boolean, default=False)
    recovery_feedback: Mapped[str] = mapped_column(Text, default="")
    review_feedback: Mapped[str] = mapped_column(Text, default="")
    failure_class: Mapped[str | None] = mapped_column(String(32))
    fix_attempts: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[str] = mapped_column(String(40))

    __table_args__ = (Index("ix_tasks_run_seq", "run_id", "seq"),)


class EventRow(Base):
    """Append-only activity log (NFR-02). No FK: system events have run_id='system'."""

    __tablename__ = "events"

    id: Mapped[int] = mapped_column(BigId, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(String(64), nullable=False)
    ts: Mapped[datetime] = mapped_column(TZDateTime, nullable=False)
    level: Mapped[str] = mapped_column(String(16), nullable=False)
    agent: Mapped[str] = mapped_column(String(64), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    data: Mapped[dict | None] = mapped_column(JSONType)

    __table_args__ = (Index("ix_events_run_id_id", "run_id", "id"),)


class LLMCallRow(Base):
    __tablename__ = "llm_calls"

    id: Mapped[int] = mapped_column(BigId, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(String(64), _run_fk(), nullable=False)
    agent: Mapped[str] = mapped_column(String(64), nullable=False)
    model: Mapped[str | None] = mapped_column(String(128))
    ok: Mapped[bool] = mapped_column(Boolean, nullable=False)
    prompt_tokens: Mapped[int] = mapped_column(Integer, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, default=0)
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    error: Mapped[str | None] = mapped_column(Text)
    ts: Mapped[datetime] = mapped_column(TZDateTime, nullable=False)

    __table_args__ = (Index("ix_llm_calls_run", "run_id"), Index("ix_llm_calls_agent", "agent"))


class ApprovalRow(Base):
    __tablename__ = "approvals"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    run_id: Mapped[str] = mapped_column(String(64), _run_fk(), nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    title: Mapped[str] = mapped_column(String(500), default="")
    status: Mapped[str] = mapped_column(String(16), nullable=False)  # pending | resolved
    decision: Mapped[str | None] = mapped_column(String(32))
    feedback: Mapped[str | None] = mapped_column(Text)
    requested_at: Mapped[str] = mapped_column(String(40))
    decided_at: Mapped[str | None] = mapped_column(String(40))

    __table_args__ = (Index("ix_approvals_run", "run_id"), Index("ix_approvals_kind_status", "kind", "status"))


class GuardrailEventRow(Base):
    __tablename__ = "guardrail_events"

    id: Mapped[int] = mapped_column(BigId, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(String(64), _run_fk(), nullable=False)
    ts: Mapped[str] = mapped_column(String(40))
    type: Mapped[str] = mapped_column(String(32))
    rule: Mapped[str | None] = mapped_column(String(64))
    path: Mapped[str | None] = mapped_column(String(500))
    severity: Mapped[str | None] = mapped_column(String(16))
    agent: Mapped[str | None] = mapped_column(String(64))
    data: Mapped[dict] = mapped_column(JSONType)  # full record (line, match, detail …)

    __table_args__ = (Index("ix_guardrail_run", "run_id"), Index("ix_guardrail_rule", "rule"))


class SecurityFindingRow(Base):
    __tablename__ = "security_findings"

    run_id: Mapped[str] = mapped_column(String(64), _run_fk(), primary_key=True)
    id: Mapped[str] = mapped_column(String(64), primary_key=True)  # fingerprint
    seq: Mapped[int] = mapped_column(Integer, default=0)
    severity: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16))
    file: Mapped[str | None] = mapped_column(String(500))
    category: Mapped[str | None] = mapped_column(String(32))
    data: Mapped[dict] = mapped_column(JSONType)  # full finding incl. resolution

    __table_args__ = (Index("ix_findings_severity_status", "severity", "status"),)


class CheckpointRow(Base):
    __tablename__ = "checkpoints"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    run_id: Mapped[str] = mapped_column(String(64), _run_fk(), nullable=False)
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    label: Mapped[str] = mapped_column(String(200))
    stage: Mapped[str] = mapped_column(String(64))
    passing: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[str] = mapped_column(String(40))
    meta: Mapped[dict] = mapped_column(JSONType)      # files, tests_passed, …
    state: Mapped[dict] = mapped_column(JSONType)     # RunState snapshot for restore

    __table_args__ = (Index("ix_checkpoints_run_seq", "run_id", "seq"),)


class ProjectFileRow(Base):
    """
    The generated project itself, stored in the database.

    One row per file of the run's current project tree (generated code,
    tests, Dockerfile, docs). Kept in step with the workspace after every
    pipeline step, so a project survives even if ``output_projects/`` is
    deleted, and can be downloaded or restored from the database alone.
    """

    __tablename__ = "project_files"

    run_id: Mapped[str] = mapped_column(String(64), _run_fk(), primary_key=True)
    path: Mapped[str] = mapped_column(String(500), primary_key=True)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(TZDateTime, nullable=False)


def init_schema(engine: Engine) -> None:
    """Create tables if missing and record the schema version."""
    Base.metadata.create_all(engine)
    with engine.begin() as conn:
        current = conn.execute(select(SchemaMeta.value).where(SchemaMeta.key == "schema_version")).scalar()
        if current is None:
            conn.execute(SchemaMeta.__table__.insert().values(key="schema_version", value=str(SCHEMA_VERSION)))
        elif int(current) > SCHEMA_VERSION:
            raise RuntimeError(
                f"database schema v{current} is newer than this code (v{SCHEMA_VERSION}) — upgrade the framework"
            )
