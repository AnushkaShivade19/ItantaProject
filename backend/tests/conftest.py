"""Framework test configuration.

* puts backend/ on sys.path
* points the framework at a throw-away database for the test session (set
  before any framework module is imported, so the real database is never
  touched):

  - default: a temporary SQLite file
  - ``TEST_DATABASE_URL=postgresql+psycopg://…/agentic_test``: a dedicated
    PostgreSQL database, wiped before the session starts. It must NOT be the
    database in ``DATABASE_URL``.
"""

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

_TEST_PG = os.environ.get("TEST_DATABASE_URL", "").strip()
if _TEST_PG:
    if _TEST_PG == os.environ.get("DATABASE_URL", "").strip():
        raise RuntimeError("TEST_DATABASE_URL must differ from DATABASE_URL — tests wipe it")
    os.environ["DATABASE_URL"] = _TEST_PG
    from sqlalchemy import create_engine

    from db.models import Base

    _eng = create_engine(_TEST_PG)
    Base.metadata.drop_all(_eng)
    _eng.dispose()
else:
    _TEST_DB_DIR = tempfile.mkdtemp(prefix="agentic-test-db-")
    os.environ["DATABASE_URL"] = f"sqlite:///{Path(_TEST_DB_DIR, 'test.db').as_posix()}"
os.environ.setdefault("AGENTIC_LEGACY_IMPORT", "0")  # tests never import the real logs/runs
