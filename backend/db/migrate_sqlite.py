"""
Copy everything from the SQLite file into the configured database (PostgreSQL).

Used once when switching an existing install from the default SQLite file
(``backend/data/agentic.db``) to PostgreSQL, so earlier projects, events,
LLM-call accounting and checkpoints are kept.

* Tables are copied parent-first (``runs`` before its children).
* Idempotent: rows whose primary key already exists are skipped
  (``ON CONFLICT DO NOTHING``), so it is safe to run twice.
* Naive SQLite timestamps are UTC (the repository always writes UTC).
* PostgreSQL identity sequences are moved past the copied ids, so new
  events / LLM calls do not collide with imported ones.
* The SQLite file is only read, never changed.

Usage (from ``backend/``)::

    python main.py db copy-sqlite [--source path/to/agentic.db]
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, func, select, text

from db.engine import DEFAULT_SQLITE_PATH, get_engine
from db.models import Base

BATCH = 500


def _fix(row: dict[str, Any]) -> dict[str, Any]:
    return {k: (v.replace(tzinfo=timezone.utc) if isinstance(v, datetime) and v.tzinfo is None else v)
            for k, v in row.items()}


def copy_sqlite(source: Path | None = None) -> dict[str, int]:
    """
    Copy all rows from a SQLite database into the current engine.

    Args:
        source (Path | None): SQLite file; defaults to ``backend/data/agentic.db``.

    Returns:
        dict[str, int]: Rows newly inserted per table.

    Raises:
        RuntimeError: If the target is not PostgreSQL or the source is missing.
    """
    src_path = Path(source or DEFAULT_SQLITE_PATH)
    if not src_path.exists():
        raise RuntimeError(f"SQLite file not found: {src_path}")
    target = get_engine()
    if target.dialect.name != "postgresql":
        raise RuntimeError("target database is not PostgreSQL — set DATABASE_URL in backend/.env first")

    from sqlalchemy.dialects.postgresql import insert

    src = create_engine(f"sqlite:///{src_path.as_posix()}?mode=ro", future=True)
    copied: dict[str, int] = {}
    try:
        with src.connect() as s, target.begin() as t:
            for table in Base.metadata.sorted_tables:  # parents before children
                if table.name == "schema_meta":
                    continue
                if not s.execute(text("SELECT name FROM sqlite_master WHERE type='table' AND name=:n"),
                                 {"n": table.name}).first():
                    continue
                src_cols = {r[1] for r in s.execute(text(f'PRAGMA table_info("{table.name}")'))}
                cols = [c for c in table.columns if c.name in src_cols]
                before = t.execute(select(func.count()).select_from(table)).scalar() or 0
                result = s.execute(select(*cols))
                while batch := result.fetchmany(BATCH):
                    rows = [_fix(dict(r._mapping)) for r in batch]
                    t.execute(insert(table).values(rows).on_conflict_do_nothing())
                # rowcount is unreliable for multi-row ON CONFLICT inserts — count instead
                copied[table.name] = (t.execute(select(func.count()).select_from(table)).scalar() or 0) - before
                # keep identity sequences ahead of imported ids
                pk = list(table.primary_key.columns)
                if len(pk) == 1 and pk[0].autoincrement is True:
                    top = t.execute(select(func.max(pk[0]))).scalar()
                    if top:
                        t.execute(text("SELECT setval(pg_get_serial_sequence(:t, :c), :v)"),
                                  {"t": table.name, "c": pk[0].name, "v": int(top)})
    finally:
        src.dispose()
    return copied


if __name__ == "__main__":  # pragma: no cover
    for name, n in copy_sqlite().items():
        print(f"{name:20} {n}")
