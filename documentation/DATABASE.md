# Database Architecture

How the framework stores its data, why this database was chosen, and how it is optimised.
Code: [`backend/db/`](../backend/db/) (engine, schema, repository, legacy importer) and [`backend/core/state_manager.py`](../backend/core/state_manager.py) (write-through cache).

---

## 1. Where we started (assessment)

Before this change the "database" was a folder of files:

| Store | What it did | Problem |
|---|---|---|
| `logs/runs/<id>.json` | The whole run (spec, plan, tasks, diffs, reports) was **re-serialised on every mutation** | Measured on a 1-task run: **121 full rewrites, ~920 KB written for a ~10 KB document**. That is about 90× write amplification, and it grows O(n²) with tasks and diffs. Writes were not atomic, so a crash mid-write left a corrupt snapshot that was skipped at boot |
| `logs/events/<id>.jsonl` | Append-only event log | The dashboard polled every 700 ms and each poll **re-read and re-sent the entire log** |
| Boot | `_load_all_from_disk()` loaded every run into memory | Memory and startup time grow with history |
| `GET /api/runs` | Returned **every full run** to draw a list | Payload grows with the number of runs × the size of each run |
| MongoDB (`MONGO_URL`) | A client was created at startup… | …and **never used**. A dead Atlas URL stopped the server from starting |
| Two processes (CLI + server) | Each had its own in-memory copy | Silent lost updates: last full-file write wins |
| Cross-run questions | "Pass rate across runs?", "tokens per agent?" | Impossible without loading and scanning every file |

## 2. Which database, and why

The data is **relational**: a run *has many* tasks, agent states, approvals, events, LLM calls, guardrail events, security findings and checkpoints, and they are queried together and across runs. Some parts are **documents** whose shape the framework doesn't control (LLM-generated spec, architecture, reports).

**Choice: a relational database through SQLAlchemy 2.0, with JSON columns for the document-shaped parts.**
**PostgreSQL 16** is the default (local Docker, or Neon in production) through `DATABASE_URL`. Without it the same code falls back to a **SQLite** file, which the test suite uses.

| Option | Fit | Verdict |
|---|---|---|
| **SQLite (WAL)** | Zero infrastructure (NFR-04: "no mandatory cloud infra"), one file, full SQL, transactions, foreign keys, JSON1. WAL lets dashboard readers run alongside the writer | ✅ **Fallback** (tests, no-setup runs) |
| **PostgreSQL** | Same schema; `JSONB`, many concurrent writers, horizontal API scaling, managed hosting | ✅ **Default** (`docker compose`, Neon) |
| MongoDB | Good for free-form documents, but this data is mostly relational (joins, aggregates, FK integrity, multi-row transactions). Needs a server. It was configured and unused | ❌ |
| Redis | Fast, but memory-first, with no relational queries or durable audit-log semantics | ❌ (could be a cache or queue later) |
| Plain JSON files (before) | Simple, but see §1 | ❌ |

Why not documents only? The access patterns are relational: "the next events after id N for run X", "tasks of run X in plan order", "failed LLM calls per agent across all runs", "cascade-delete a run". Documents still go in `JSON`/`JSONB` columns, so the LLM output can change shape without schema migrations.

## 3. Schema

```mermaid
erDiagram
    runs ||--o{ agent_states : has
    runs ||--o{ tasks : plans
    runs ||--o{ events : logs
    runs ||--o{ llm_calls : bills
    runs ||--o{ approvals : "human checkpoints"
    runs ||--o{ guardrail_events : flags
    runs ||--o{ security_findings : audits
    runs ||--o{ checkpoints : snapshots
    runs ||--o{ project_files : "generated code"

    runs {
        string id PK
        int version "optimistic lock"
        string status "idx(status,updated_at)"
        string phase
        string project_name "idx"
        timestamptz created_at "idx"
        timestamptz updated_at
        int recovery_loops
        int security_fix_loops
        json specification
        json architecture
        json test_results
        json summary_report
        json security_report
        json pending_approval
        json staged_changes
        json metrics
    }
    agent_states {
        string run_id PK,FK
        string name PK
        string status
        int attempts
        text last_error
    }
    tasks {
        string run_id PK,FK
        string id PK
        int seq "plan order, idx(run_id,seq)"
        string status
        string risk_level
        bool checkpoint
        string red_phase
        string test_status
        int tests_passed
        json depends_on
        json files
    }
    events {
        bigint id PK "monotonic"
        string run_id "idx(run_id,id)"
        timestamptz ts
        string level
        string agent
        text message
        json data
    }
    llm_calls {
        bigint id PK
        string run_id FK
        string agent "idx"
        string model
        bool ok
        int prompt_tokens
        int completion_tokens
        int latency_ms
    }
    approvals {
        string id PK
        string run_id FK
        string kind "idx(kind,status)"
        string status
        string decision
        text feedback
    }
    guardrail_events {
        bigint id PK
        string run_id FK
        string rule "idx"
        string severity
        json data
    }
    security_findings {
        string run_id PK,FK
        string id PK "fingerprint"
        string severity "idx(severity,status)"
        string status
        json data
    }
    checkpoints {
        string id PK
        string run_id FK "idx(run_id,seq)"
        int seq
        bool passing
        json meta
        json state "RunState snapshot"
    }
    project_files {
        string run_id PK,FK
        string path PK
        text content
        int bytes
        string sha256 "skip unchanged files"
    }
```

- **Normalised** where data is queried or filtered (status, tasks, calls, findings). **JSON** where it is a document.
- **Append-only** tables (`events`, `llm_calls`, `guardrail_events`, `approvals`) are only ever inserted into. They are the audit trail (NFR-02).
- `ON DELETE CASCADE` on every child table (SQLite: `PRAGMA foreign_keys=ON`). `events` has no FK so that framework-level `system` events can be stored.
- Checkpoint **files** stay on disk (`<project>/.checkpoints/<id>/files`). The **state snapshot** is in `checkpoints.state`.

### Indexes and the queries they serve

| Index | Query |
|---|---|
| `events (run_id, id)` | Dashboard incremental poll: `WHERE run_id=? AND id>? ORDER BY id` |
| `runs (created_at)` | Projects list, newest first, paginated |
| `runs (status, updated_at)` | Filter by status; crash recovery of stale `running` runs |
| `tasks (run_id, seq)` | Load a plan in order |
| `llm_calls (agent)`, `guardrail_events (rule)`, `security_findings (severity, status)`, `approvals (kind, status)` | `/api/analytics` aggregates |

## 4. Write path (the core optimisation)

`StateManager` keeps the pydantic `RunState` as a **write-through cache** for the agents. Every mutation writes only what changed, in **one transaction**:

| Mutation | SQL |
|---|---|
| `mark_agent` | upsert 1 `agent_states` row + `runs.version/updated_at` |
| `add_task` / `update_task` / `mark_task` | upsert 1 `tasks` row + version |
| `update_run(x=…)`, `set_specification`, … | `UPDATE runs SET <only the changed columns>` |
| `record_llm_call` | insert 1 `llm_calls` row + `runs.metrics` |
| `add_guardrail_event`, approvals, logger `event()` | insert 1 row |

**Measured on the same 1-task end-to-end run:**

| | Files (before) | Database (after) |
|---|---|---|
| Bytes written | ~920 KB (snapshots only, events not counted) | **~96 KB including all events** (~10× less) |
| Writes | 121 full-document rewrites | 266 small transactions (126 event inserts, 121 single-row run updates, …) |
| Time spent in storage | not measured | **55 ms total** statement time for the whole run |
| Dashboard poll | whole log every 700 ms | only new events (`after_id`) |
| Run list | every full run | one summary row per run (`LIMIT/OFFSET`) |

SQLite settings (`db/engine.py`): `journal_mode=WAL` (readers never block the writer), `synchronous=NORMAL` (no fsync per commit in WAL), `foreign_keys=ON`, `busy_timeout=5000` (a second process waits instead of erroring).

## 5. Concurrency and consistency

- **Optimistic versioning:** every write runs `UPDATE runs … SET version=version+1 WHERE id=? AND version=:expected`.
  - `get()` compares the cached version with `runs.version` (a primary-key lookup) and reloads when another process wrote, so the CLI and the server see each other's changes.
  - If a write races with another process, the conflict is **detected and logged** (`concurrent modification detected`). It is then resolved last-writer-wins. Because writes are **column-level**, the other process's changes to *other* columns survive (tested).
- **Atomicity:** each mutation is a single transaction, so there are no half-written snapshots.
- **Crash recovery:** on server startup, runs left `running`/`pending` with no write for 10 minutes are marked `failed` and logged. Their checkpoints remain available for rollback and resume.

## 6. Operations

| Task | How |
|---|---|
| PostgreSQL (default) | `docker compose up -d postgres` (port published on 127.0.0.1 only; password from `POSTGRES_PASSWORD` in the root `.env`), then `DATABASE_URL=postgresql+psycopg://agentic:<pw>@127.0.0.1:5432/agentic` in `backend/.env`. The engine reads `backend/.env` itself, so the server, CLI and scripts always agree |
| SQLite fallback | Used when `DATABASE_URL` is unset: `backend/data/agentic.db` (git-ignored) |
| Generated projects | Table `project_files` (`run_id`, `path` → content, bytes, sha256). Synced after every pipeline step, every approved diff and every rollback, so earlier projects live in PostgreSQL, not only in `output_projects/`. `GET /api/runs/{id}/download` returns the project as a zip built from the database; `python main.py db sync-files` back-fills all runs; `python main.py db restore-files --run <id> [--dest dir]` writes a project back to disk |
| SQLite → PostgreSQL | `python main.py db copy-sqlite [--source file]`. Copies every table parent-first, skips rows that already exist, moves id sequences past the copied ids; the SQLite file is only read |
| Inspect | `python main.py db info` · `python main.py db stats` · `GET /api/analytics` |
| Legacy import | Automatic on first boot (24 runs and their event logs imported here); `python main.py db migrate` to re-run. It is idempotent and the JSON files are left untouched |
| Delete a run | `DELETE /api/runs/{id}` (cascades; generated files stay on disk) |
| Schema version | `schema_meta.schema_version` (currently 1). The code refuses to start against a newer schema |
| Tests | Each test session uses a throw-away SQLite database (`tests/conftest.py`); set `TEST_DATABASE_URL=postgresql+psycopg://…/agentic_test` to run the same suite on PostgreSQL (that database is wiped first, and must differ from `DATABASE_URL`). `tests/test_database.py` covers granular writes, round-trips, cross-process visibility, race detection, cascade, FK enforcement, analytics, crash recovery and legacy import |

## 7. Known limitations and next steps

- **PostgreSQL:** the full suite (66 tests) passes on PostgreSQL 16 as well as SQLite. The copy from the old SQLite file was checked table by table (30 runs, 5,074 events, 132 LLM calls).
- **Migrations:** `create_all` + a version row is enough for v1. The next schema change should introduce **Alembic**.
- **Sync driver inside async FastAPI:** each statement takes well under a millisecond on SQLite. For high-concurrency PostgreSQL, move to the SQLAlchemy async engine (`asyncpg`/`psycopg` async).
- **Retention:** `events` grows with every run. Add a prune policy (for example "keep 90 days") or partition `events` by month on PostgreSQL.
- **Large documents:** `staged_changes` diffs are stored in `runs`. If diffs get big they should move to their own table.
