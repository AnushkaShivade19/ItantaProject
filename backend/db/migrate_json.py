"""
One-time import of the legacy file store into the database.

Legacy layout (before the database):

* ``logs/runs/<run_id>.json``    — full RunState snapshot, rewritten per mutation
* ``logs/events/<run_id>.jsonl`` — append-only event log

Runs are validated through the pydantic ``RunState`` model (old snapshots
get defaults for fields added later). Files are left in place, so the
import is non-destructive and idempotent: runs already in the database
are skipped.

Usage::

    python -m db.migrate_json          # from backend/
"""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import insert

from db.models import EventRow
from db.repository import RunRepository, _jsonable, _to_dt


def _import_events(repo: RunRepository, run_id: str) -> int:
    from core.logger import EVENTS_DIR

    path = EVENTS_DIR / f"{run_id}.jsonl"
    if not path.exists():
        return 0
    rows: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        extra = {k: v for k, v in ev.items() if k not in {"ts", "run_id", "level", "agent", "message"}}
        rows.append({"run_id": run_id, "ts": _to_dt(ev.get("ts")), "level": ev.get("level", "info"),
                     "agent": ev.get("agent", "?"), "message": ev.get("message", ""),
                     "data": _jsonable(extra) if extra else None})
    if rows:
        with repo.engine.begin() as conn:
            for i in range(0, len(rows), 500):  # batch inserts
                conn.execute(insert(EventRow), rows[i:i + 500])
    return len(rows)


def import_legacy(repo: RunRepository | None = None) -> int:
    """
    Import every legacy JSON run (and its events) not yet in the database.

    Returns:
        int: Number of runs imported.
    """
    from core.state_manager import RUNS_DIR, RunState

    repo = repo or RunRepository()
    imported = 0
    for path in sorted(RUNS_DIR.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            run = RunState(**data)
        except Exception:  # noqa: BLE001 — corrupt snapshot: skip, keep going
            continue
        if repo.version(run.id) is not None:
            continue
        doc = run.model_dump(mode="json")
        repo.save_all(doc, expected=None)
        for rec in doc.get("approvals", []):
            if rec.get("id"):
                repo.upsert_approval(run.id, rec)
        for rec in doc.get("guardrail_events", []):
            repo.insert_guardrail(run.id, rec)
        _import_events(repo, run.id)
        imported += 1
    return imported


if __name__ == "__main__":
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).parent.parent))
    count = import_legacy()
    print(f"imported {count} run(s)")
