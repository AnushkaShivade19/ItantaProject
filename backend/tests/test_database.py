"""Tests for the relational persistence layer (db/ + StateManager)."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import event as sa_event
from sqlalchemy import func, select, update

import core.logger as logger_mod
import core.state_manager as sm_mod
from core.logger import read_events
from core.state_manager import AgentStatus, RunStatus, StateManager, state_manager
from db.engine import get_engine
from db.migrate_json import import_legacy
from db.models import AgentStateRow, EventRow, LLMCallRow, RunRow, TaskRow


@pytest.fixture()
def run_id():
    rid = state_manager.create("db test").id
    yield rid
    state_manager.delete(rid)


@pytest.fixture()
def sql_log():
    """Capture (statement, params) executed while the fixture is active."""
    captured: list[tuple[str, str]] = []

    def _listener(conn, cursor, statement, params, context, executemany):  # noqa: ANN001
        captured.append((statement, str(params)))

    engine = get_engine()
    sa_event.listen(engine, "before_cursor_execute", _listener)
    yield captured
    sa_event.remove(engine, "before_cursor_execute", _listener)


def _writes(log: list[tuple[str, str]]) -> list[str]:
    return [s for s, _ in log if s.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE"))]


# ---------------------------------------------------------------- granular writes
def test_mark_agent_writes_only_agent_row_and_version(run_id, sql_log) -> None:
    state_manager.mark_agent(run_id, "qa", AgentStatus.running)
    writes = _writes(sql_log)
    tables = {w.split()[2].strip('"') if w.upper().startswith("INSERT") else w.split()[1].strip('"')
              for w in writes}
    assert tables == {"agent_states", "runs", "events"}
    run_update = next(w for w in writes if w.upper().startswith("UPDATE RUNS"))
    assert "specification" not in run_update and "staged_changes" not in run_update


def test_metrics_bump_does_not_rewrite_documents(run_id, sql_log) -> None:
    state_manager.set_specification(run_id, {"project_name": "p", "features": ["x" * 5000]})
    sql_log.clear()
    state_manager.bump_metric(run_id, "test_runs")
    run_update = next(s for s, _ in sql_log if s.lstrip().upper().startswith("UPDATE RUNS"))
    assert "metrics" in run_update and "specification" not in run_update


def test_round_trip_full_document(run_id) -> None:
    state_manager.set_specification(run_id, {"project_name": "ledger", "features": ["crud"]})
    state_manager.add_task(run_id, "models", "pydantic models", id="t-001", files=["app/models.py"],
                           risk_level="high", checkpoint=True)
    state_manager.add_task(run_id, "routes", "", id="t-002", depends_on=["t-001"])
    state_manager.update_task(run_id, "t-001", red_phase="failing_as_expected", tests_passed=3)
    state_manager.add_guardrail_event(run_id, {"type": "violation", "rule": "max_file_bytes", "path": "a.py"})
    state_manager.request_approval(run_id, "plan", "review", {"tasks": []})
    state_manager.resolve_approval(run_id, "approve")

    fresh = StateManager()  # a second "process" with an empty cache
    run = fresh.get(run_id)
    assert run.specification["project_name"] == "ledger"
    assert [t.id for t in run.tasks] == ["t-001", "t-002"]               # plan order kept
    assert run.tasks[0].risk_level == "high" and run.tasks[0].red_phase == "failing_as_expected"
    assert run.tasks[1].depends_on == ["t-001"]
    assert run.guardrail_events[0]["rule"] == "max_file_bytes"
    assert run.approvals[0]["decision"] == "approve" and run.pending_approval is None
    assert run.metrics["human_interventions"] == 1
    assert set(run.agents) == set(sm_mod.AGENT_ORDER)


# ---------------------------------------------------------------- concurrency
def test_second_process_sees_updates(run_id) -> None:
    other = StateManager()                                     # simulates a second process
    assert other.get(run_id).status == RunStatus.pending
    state_manager.update_run(run_id, phase="design")           # process A writes
    assert other.get(run_id).phase == "design"                 # B's cache refreshed via version


def test_write_race_is_detected_and_column_writes_preserve_other_changes(run_id, monkeypatch) -> None:
    other = StateManager()
    state_manager.get(run_id)
    other.update_run(run_id, phase="planning")                 # B writes → A's cache is stale
    # Race window: A checked the version just *before* B's write landed.
    monkeypatch.setattr(state_manager.repo, "version", lambda rid: state_manager._versions[rid])
    state_manager.update_run(run_id, recovery_loops=2)         # A writes with a stale version
    monkeypatch.undo()

    msgs = [e["message"] for e in read_events(run_id)]
    assert any("concurrent modification detected" in m for m in msgs)
    merged = other.get(run_id)
    assert merged.recovery_loops == 2                          # A's change landed …
    assert merged.phase == "planning"                          # … without clobbering B's column


# ---------------------------------------------------------------- events
def test_incremental_event_polling(run_id) -> None:
    first = read_events(run_id)
    last = first[-1]["id"]
    logger_mod.event(run_id, "info", "test", "hello", answer=42)
    new = read_events(run_id, after_id=last)
    assert [e["message"] for e in new] == ["hello"] and new[0]["answer"] == 42
    assert read_events(run_id, after_id=new[-1]["id"]) == []


# ---------------------------------------------------------------- integrity
def test_delete_cascades_to_children() -> None:
    rid = state_manager.create("cascade").id
    state_manager.add_task(rid, "t", id="t-001")
    state_manager.record_llm_call(rid, "qa", ok=True, prompt_tokens=10, model="m", latency_ms=5)
    state_manager.delete(rid)
    with get_engine().connect() as conn:
        for model in (RunRow, TaskRow, AgentStateRow, LLMCallRow, EventRow):
            col = model.id if model is RunRow else model.run_id
            assert conn.execute(select(func.count()).select_from(model).where(col == rid)).scalar() == 0


def test_foreign_keys_enforced() -> None:
    from sqlalchemy.exc import IntegrityError

    with pytest.raises(IntegrityError):
        with get_engine().begin() as conn:
            conn.execute(TaskRow.__table__.insert().values(
                run_id="does-not-exist", id="t", seq=0, title="x", status="pending",
                depends_on=[], files=[], code_file_paths=[]))


# ---------------------------------------------------------------- queries
def test_list_summaries_and_analytics(run_id) -> None:
    state_manager.add_task(run_id, "a", id="t-001")
    state_manager.update_task(run_id, "t-001", test_status="passed", tests_passed=4)
    state_manager.record_llm_call(run_id, "planner", ok=True, prompt_tokens=100, completion_tokens=20,
                                  model="llama", latency_ms=300)
    state_manager.record_llm_call(run_id, "planner", ok=False, model="llama", latency_ms=100, error="429")

    summary = next(r for r in state_manager.list(limit=200) if r["id"] == run_id)
    assert summary["task_count"] == 1 and summary["tasks_passed"] == 1
    assert "specification" not in summary                    # lightweight rows only

    stats = state_manager.repo.analytics()
    planner = next(r for r in stats["llm_by_agent"] if r["agent"] == "planner")
    assert planner["calls"] >= 2 and planner["failed"] >= 1 and planner["avg_latency_ms"]
    assert stats["tasks"]["tests_passed"] >= 4


def test_recover_interrupted_runs(run_id) -> None:
    state_manager.update_run(run_id, status=RunStatus.running)
    old = datetime.now(timezone.utc) - timedelta(hours=1)
    with get_engine().begin() as conn:
        conn.execute(update(RunRow).where(RunRow.id == run_id).values(updated_at=old, version=RunRow.version + 1))
    assert run_id in state_manager.recover_interrupted(older_than_s=600)
    assert state_manager.get(run_id).status == RunStatus.failed


# ---------------------------------------------------------------- legacy import
def test_import_legacy_json(tmp_path, monkeypatch) -> None:
    runs_dir, events_dir = tmp_path / "runs", tmp_path / "events"
    runs_dir.mkdir()
    events_dir.mkdir()
    legacy = sm_mod.RunState(spec_input="legacy run").model_dump(mode="json")
    for field in ("pending_approval", "checkpoints", "security_findings"):  # pre-v0.7 snapshot
        legacy.pop(field, None)
    (runs_dir / f"{legacy['id']}.json").write_text(json.dumps(legacy), encoding="utf-8")
    (events_dir / f"{legacy['id']}.jsonl").write_text(
        json.dumps({"ts": "2026-06-01T10:00:00+00:00", "run_id": legacy["id"], "level": "info",
                    "agent": "state", "message": "run created"}) + "\n", encoding="utf-8")
    monkeypatch.setattr(sm_mod, "RUNS_DIR", runs_dir)
    monkeypatch.setattr(logger_mod, "EVENTS_DIR", events_dir)
    try:
        assert import_legacy(state_manager.repo) == 1
        assert import_legacy(state_manager.repo) == 0              # idempotent
        assert state_manager.get(legacy["id"]).spec_input == "legacy run"
        assert read_events(legacy["id"])[0]["message"] == "run created"
    finally:
        state_manager.delete(legacy["id"])


def test_hosted_postgres_urls_use_the_installed_driver() -> None:
    """Neon/Render/Heroku URLs (postgres://, postgresql://) must not require psycopg2."""
    from db.engine import normalize_url

    tail = "user:pw@ep-x.neon.tech/neondb?sslmode=require&channel_binding=require"
    for prefix in ("postgres://", "postgresql://", "postgresql+psycopg2://", "postgresql+psycopg://"):
        assert normalize_url(prefix + tail) == "postgresql+psycopg://" + tail
    assert normalize_url("sqlite:///x.db") == "sqlite:///x.db"
