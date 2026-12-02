"""
Database engine — SQLite by default, PostgreSQL in production.

Selection (NFR-04: no mandatory infrastructure):

* ``DATABASE_URL`` unset  → ``sqlite:///backend/data/agentic.db`` (single file)
* ``DATABASE_URL=postgresql+psycopg://user:pw@host/db`` → PostgreSQL
  (``pip install "psycopg[binary]"``)

SQLite is tuned for this workload (many small writes from one process,
concurrent readers from the dashboard):

* ``journal_mode=WAL``   — readers never block the writer
* ``synchronous=NORMAL`` — durable at WAL checkpoints, far fewer fsyncs
* ``foreign_keys=ON``    — ON DELETE CASCADE actually works
* ``busy_timeout=5000``  — a second process (CLI + server) waits instead of failing
"""

from __future__ import annotations

import os
from pathlib import Path

from sqlalchemy import Engine, create_engine, event, text

BACKEND_ROOT = Path(__file__).parent.parent
DEFAULT_SQLITE_PATH = BACKEND_ROOT / "data" / "agentic.db"

_engine: Engine | None = None


_PG_PREFIXES = ("postgres://", "postgresql://", "postgresql+psycopg2://")


def normalize_url(url: str) -> str:
    """
    Point any PostgreSQL URL at the installed driver (psycopg 3).

    Hosting providers (Neon, Render, Heroku) hand out ``postgres://`` or
    ``postgresql://`` URLs; SQLAlchemy would then look for ``psycopg2``,
    which is not installed. Everything else is returned unchanged.
    """
    for prefix in _PG_PREFIXES:
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url[len(prefix):]
    return url


def database_url() -> str:
    """
    Resolve the database URL: ``DATABASE_URL`` from the environment or
    ``backend/.env`` (PostgreSQL), else the SQLite file.

    ``.env`` is read here, not only by the entry points, because the state
    manager connects at import time — an entry point that loads ``.env``
    later would silently fall back to SQLite. Existing variables win.
    """
    try:
        from dotenv import load_dotenv

        load_dotenv(BACKEND_ROOT / ".env", override=False)
    except ImportError:  # pragma: no cover — python-dotenv is a hard dependency
        pass
    url = os.environ.get("DATABASE_URL", "").strip()
    if url:
        return normalize_url(url)
    DEFAULT_SQLITE_PATH.parent.mkdir(parents=True, exist_ok=True)
    return f"sqlite:///{DEFAULT_SQLITE_PATH.as_posix()}"


def _configure_sqlite(engine: Engine) -> None:
    @event.listens_for(engine, "connect")
    def _pragmas(dbapi_conn, _record) -> None:  # noqa: ANN001
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA synchronous=NORMAL")
        cur.execute("PRAGMA foreign_keys=ON")
        cur.execute("PRAGMA busy_timeout=5000")
        cur.execute("PRAGMA temp_store=MEMORY")
        cur.close()


def get_engine() -> Engine:
    """Return the process-wide engine, creating schema on first use."""
    global _engine  # noqa: PLW0603
    if _engine is not None:
        return _engine
    url = database_url()
    if url.startswith("sqlite"):
        engine = create_engine(url, connect_args={"check_same_thread": False}, future=True)
        _configure_sqlite(engine)
    else:
        engine = create_engine(url, pool_pre_ping=True, pool_size=5, max_overflow=10, future=True)
    from db.models import init_schema  # local import: models import nothing from here

    init_schema(engine)
    _engine = engine
    return engine


def reset_engine() -> None:
    """Dispose the engine (tests / config reload)."""
    global _engine  # noqa: PLW0603
    if _engine is not None:
        _engine.dispose()
    _engine = None


def describe() -> dict[str, str]:
    """Human-readable connection info (no credentials)."""
    engine = get_engine()
    url = engine.url
    info = {"dialect": url.get_backend_name(), "database": str(url.database or "")}
    with engine.connect() as conn:
        if info["dialect"] == "sqlite":
            info["journal_mode"] = str(conn.execute(text("PRAGMA journal_mode")).scalar())
    return info
