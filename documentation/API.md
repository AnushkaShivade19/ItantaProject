# API & CLI

The dashboard and the CLI drive the same pipeline. Every human decision goes through [`core/hitl.py`](../backend/core/hitl.py), so both behave identically. Interactive API docs are served at `/docs` on the backend.

## REST API

Base path `/api`.

### System

| Method | Path | Returns |
|---|---|---|
| GET | `/health` | Status, version, database dialect, whether a model key is set |
| GET | `/config` · POST `/config/reload` | Resolved configuration · reload `config.yaml` without restarting |
| GET | `/pipeline` · `/agents` · `/phases` | Pipeline stages, agent models, SDLC phases |
| GET | `/analytics` | Cross-run stats: pass rates, model calls / tokens / latency per agent, guardrail hits |

### Runs

| Method | Path | Purpose |
|---|---|---|
| POST | `/runs` → `/runs/{id}/start` | Create a run from `{spec_input}`, then start it |
| GET | `/runs?limit=&offset=&status=` | Run summaries for the project list |
| GET | `/runs/{id}?after_id=N` | Run state plus only the events newer than `N` (incremental polling) |
| DELETE | `/runs/{id}` | Delete a run and everything linked to it |
| GET | `/runs/{id}/summary` | Workflow summary (NFR-06) |

### Decisions

| Method | Path | Body |
|---|---|---|
| POST | `/runs/{id}/answer` | `{answers: [{id, question, answer}]}` — clarifying questions |
| POST | `/runs/{id}/decision` | `{decision, feedback}` — plan: `approve`/`reject` · code: `approve`/`reject` · escalation: `retry`/`accept`/`rollback`/`abort` · security: `fix`/`accept`/`rollback`/`abort` |
| POST | `/runs/{id}/abort?rollback=true` | Stop the run (optionally restore the last passing checkpoint) |
| GET | `/runs/{id}/checkpoints` | Snapshots and the last passing one |
| POST | `/runs/{id}/rollback` | `{checkpoint_id?, resume?}` — restore and optionally continue (FR-17) |

### Generated project

| Method | Path | Returns |
|---|---|---|
| GET | `/runs/{id}/files/all` | All text files (from disk, or the database if the folder is gone) |
| GET | `/runs/{id}/file?path=` | One file |
| GET | `/runs/{id}/preview/{path}` | Raw file for the live preview |
| GET | `/runs/{id}/stored-files` | Files stored in PostgreSQL (names, sizes, hashes) |
| GET | `/runs/{id}/download` | The project as a `.zip`, built from the database |

## CLI

Run from `backend/` with the virtual environment active.

```bash
python main.py run "A FastAPI URL shortener with hit counts"   # checkpoints become terminal prompts
python main.py run "…" --auto-approve                           # unattended: skip plan and code review
python main.py status                                           # recent runs and their stage
python main.py checkpoints <run>                                # list snapshots
python main.py rollback <run> [--checkpoint cp-002-ab12cd] [--resume]
python main.py config                                           # resolved configuration
```

### Database utilities

```bash
python main.py db info                               # dialect, database, run count
python main.py db stats                              # cross-run analytics
python main.py db sync-files                         # store every project's files in the database
python main.py db restore-files --run <id> [--dest DIR]   # write a stored project back to disk
python main.py db copy-sqlite [--source FILE]        # move an old SQLite database into PostgreSQL
python main.py db migrate                            # import the legacy JSON store (automatic on first start)
```

`<run>` accepts a unique prefix of the run id, e.g. `3dd90f22`.
