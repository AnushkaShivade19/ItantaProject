 # Agentic AI Project Framework

A multi-agent system that takes a **natural-language project specification** and runs the **whole software development lifecycle** on its own. It clarifies requirements, designs the architecture, plans atomic tasks, writes **failing tests first**, generates code, verifies it, recovers from failures, and ships a Dockerized project with a summary report. A **human stays in the loop** at defined checkpoints.

> Orchestration: **LangGraph** · LLM access: **LiteLLM** (Groq gpt-oss-120b / 20b by default, any provider works) · API: **FastAPI** · Dashboard: **React 19 + Tailwind** · Verification: **pytest / jest / ruff / mypy** · Storage: **SQLAlchemy 2.0 — PostgreSQL 16 (generated projects included), SQLite fallback**

---

## 1. How it works

```
Requirements → Design → Planning → [Human: plan review] → Test-first (RED) → Implementation (staged)
     → [Human: diff review] → Verification → Recovery loop → [Human: escalation]
     → Security audit → [Human: security decision] → Release        (+ checkpoints / rollback throughout)
```

| SDLC stage | Node | Output |
|---|---|---|
| Requirements | `intake` | Clarifying questions, then `docs/specification.{json,yaml,md}` |
| Design | `architect` | `docs/architecture.json`: folders, modules, data models, API contracts |
| Planning | `planner` → **`plan_review`** | `docs/implementation_plan.{json,md}`: ordered tasks with risk, file scope, checkpoint flags |
| Test-first | `qa` | `tests/test_<task>.py`, **executed before the code exists** to prove they fail |
| Implementation | `designer`, `backend_coder` → **`code_review`** | Staged files, a unified diff, then applied to the project |
| Verification | `validator` | Results for each task's tests, lint, and type check |
| Security (FR-14) | `security_audit` | Static rules + AI audit (injection, auth flaws, logic errors), an automatic fix loop, `docs/security_report.{json,md}` with a resolution for every finding |
| Recovery | `recovery` | Failure classification, targeted fixes, a bounded loop, then escalation |
| Release | `release` | `Dockerfile`, `docker-compose.yml`, `requirements.txt`, README, `docs/summary_report.{json,md}`, `docs/activity_log.jsonl` |

The full graph and its routing rules are in [documentation/execution_graph.md](documentation/execution_graph.md). The interview and design rationale is in [documentation/INTERVIEW_GUIDE.md](documentation/INTERVIEW_GUIDE.md).

### Human-in-the-loop checkpoints

| Checkpoint | When | Decisions |
|---|---|---|
| Clarification | The spec is ambiguous | Answer up to 3 targeted questions |
| Plan review (FR-06) | Always, unless `hitl.plan_approval: false` | **approve**, or **reject** with feedback (the Planner re-plans) |
| Code review (FR-09) | Staged file changes exceed `require_approval_above_files`, a security pattern is flagged, a checkpoint task is touched, or `code_review: always` | **approve** (files are written), or **reject** with feedback (code is regenerated) |
| Escalation | Recovery has used up `max_recovery_loops`, or decides it needs human judgment | **retry** with guidance · **accept** the current state · **rollback** · **abort** |
| Security decision (FR-14) | Blocking findings remain after `security.max_fix_loops` | **fix** with guidance · **accept** the risk (recorded in the report) · **rollback** · **abort** |

You can **abort** a run at any time. Staged changes that haven't been approved are discarded.

### Checkpoints and rollback (FR-17)

After plan approval, the red test phase, validation, the security audit, and release, the framework snapshots the project files and the run state into `<project>/.checkpoints/`. Snapshots taken while validation is green are **passing checkpoints**. If you abort mid-workflow, you can roll back to the last passing checkpoint, or to any checkpoint you pick. Files are restored exactly, and files created after the checkpoint are removed (only inside the sandbox). You can optionally **resume** the pipeline from that point:

```bash
python main.py checkpoints <run>                          # list
python main.py rollback <run>                             # abort + last passing checkpoint
python main.py rollback <run> --checkpoint cp-002-ab12cd --resume
```
The dashboard has the same controls under **Checkpoints**, and every escalation or security checkpoint has an **Abort & roll back** button.

---

## 2. Project structure

```text
backend/
├── agents/               intake, architect, planner, review_gates (HITL), qa, designer,
│                         backend_coder, validator, security_agent, recovery, release
├── core/
│   ├── orchestrator.py   LangGraph StateGraph, routing, retries, resume
│   ├── state_manager.py  RunState (pydantic) + write-through cache over the database
│   ├── hitl.py           every human decision (shared by the API and the CLI)
│   ├── guardrails.py     sandbox, file rules, security patterns
│   ├── workspace.py      project sandbox, staging area, diffs
│   ├── checkpoints.py    snapshots + rollback (FR-17)
│   ├── test_runner.py    pytest / jest / ruff / mypy subprocesses with timeouts
│   ├── artifacts.py      spec / architecture / plan documents
│   ├── reporting.py      workflow summary report
│   └── logger.py         activity log → framework.log + append-only `events` table
├── db/
│   ├── engine.py         SQLite (WAL) by default, PostgreSQL via DATABASE_URL
│   ├── models.py         10-table relational schema + indexes
│   ├── repository.py     the only SQL: row-level writes, optimistic versioning, analytics
│   └── migrate_json.py   one-time import of the legacy logs/runs/*.json store
├── config/config.yaml    the ONLY config file (guardrails, retries, HITL, models)
├── tests/                framework self-tests (pipeline E2E with a fake LLM, guardrails, API)
├── main.py               CLI with interactive checkpoints
└── server.py             FastAPI app
frontend/                 React dashboard (pipeline view, approval cards, diff viewer, summary)
documentation/            PRD, problem statement, execution graph, run guide, interview guide
```

---

## 3. Quick start (about 5 minutes)

**Requirements:** Python 3.11+, an LLM API key, and Docker (for PostgreSQL). Node 18+ is only needed for the dashboard or for running JS tests. The database is **PostgreSQL 16**; without `DATABASE_URL` the framework falls back to a SQLite file (see [documentation/DATABASE.md](documentation/DATABASE.md)).

```bash
# 1. PostgreSQL (from the repo root)
echo POSTGRES_PASSWORD=choose_a_password > .env       # git-ignored
docker compose up -d postgres                          # localhost:5432 only

# 2. Backend
cd backend
python -m venv .venv && .venv/Scripts/activate        # Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
echo GROQ_API_KEY=your_key_here > .env                 # never commit this file
echo DATABASE_URL=postgresql+psycopg://agentic:choose_a_password@127.0.0.1:5432/agentic >> .env
python main.py db info                                 # should print: dialect postgresql
python main.py db copy-sqlite                          # optional: bring over runs from an old SQLite file
```

**CLI (interactive human checkpoints in the terminal):**
```bash
python main.py run "Build a FastAPI CRUD service for books with pydantic validation"
python main.py run "..." --auto-approve   # unattended: skips plan and code review
python main.py status                      # recent runs and their SDLC stage
```

**Web dashboard:**
```bash
uvicorn server:app --port 8000                      # in backend/
cd ../frontend && npm install && npm start          # http://localhost:3000
```

**Framework self-tests (no API key needed):**
```bash
cd backend && python -m pytest -q
```

Generated projects are written to `backend/output_projects/<run_id>/`. Each one can be run on its own: `python -m pytest -q` or `docker compose up --build`.

---

## 4. Configuration reference (`backend/config/config.yaml`)

All behaviour is set in this single file (NFR-03). Secrets come only from `backend/.env`: `GROQ_API_KEY`, or `<AGENT>_API_KEY` to override the key for one agent.

| Section | Key | Default | Meaning |
|---|---|---|---|
| `llm` | `default_model`, `fast_model`, `temperature`, `max_tokens`, `timeout_seconds` | `openai/gpt-oss-120b` / `-20b` | Defaults used for every LiteLLM call (Llama 3.x was retired on Groq) |
| | `reasoning_effort` | low | Fewer reasoning tokens on gpt-oss models |
| | `fallback_models` | both gpt-oss models | When the primary model's minute budget is busy, use another model (each has its own free-tier quota) |
| | `rate_limits` | 8k TPM · 30 RPM · 1k RPD · 200k TPD per model | **Free-tier protection.** Calls wait for budget *before* calling Groq; daily usage is read from the database |
| | `rate_limit_retries` | 6 | 429s retried inside the LLM call, not by re-running the agent |
| `agents.<name>` | `max_tokens` | 1000–3000 | Answer-length cap per agent, so prompt + answer fits in one minute's budget |
| `agents.<name>` | `model`, `temperature` | per agent | Model for each agent (fast 8B for structure, 70B for code) |
| `retry` | `max_attempts` / `backoff_seconds` | 5 / 5 | **Infrastructure** retries for one node (timeouts, bad JSON). Unknown model / bad key fail immediately |
| | `max_recovery_loops` | 3 | **Validation** fix cycles before escalating to a human |
| | `stagnation_loops` | 2 | Escalate early if the number of passing tests stops improving (saves quota) |
| `planning` | `min_tasks` / `max_tasks` | 3 / 8 | Plan size for small apps; boilerplate tasks (LICENSE, README, packaging) are dropped |
| | `hard_fail_after` | 50 | Absolute cap on infrastructure retries per run |
| `hitl` | `plan_approval` | true | Pause for plan approval (FR-06) |
| | `code_review` | threshold | `always` / `threshold` / `never` (FR-09) |
| | `require_approval_on_security_flags` | true | A flagged diff always needs a human |
| | `respect_task_checkpoints` | true | Tasks the planner flags as checkpoints need a human |
| | `escalate_on_exhausted_retries` | true | Escalate to a human, or `false` to fail the run |
| `guardrails` | `require_approval_above_files` | 5 | File-change threshold for human review |
| | `max_file_bytes`, `max_tasks_per_project` | 64 KB / 40 | Hard limits |
| | `allowed_languages` | py, js, ts, html, css | Other file types are blocked |
| | `forbidden_paths` | `.git/*`, `.env`, `*.pem`, `*.key` | Never writable |
| | `protect_tests_from_coder` | true | The coder can't edit tests (keeps TDD honest) |
| | `forbid_network_calls_in_tests` | true | Flags unmocked network calls in tests |
| | `require_type_hints` | false | `true` makes mypy errors blocking |
| | `security_patterns` | 6 rules | Regex rules (eval/exec, shell, rmtree, pickle, SQL f-strings, hard-coded secrets) |
| `coding_standards` | list | | Injected into every code-generating prompt (FR-08) |
| `validation` | `test_timeout_seconds` | 120 | Timeout per subprocess |
| | `verify_red_phase` / `regenerate_green_tests` | true / true | Run tests before the code exists; rewrite tests that pass too early |
| | `run_lint`, `lint_blocking_codes` | true, E9/F63/F7/F82 | ruff: syntax errors and undefined names block |
| | `run_type_check` | true | mypy (advisory unless `require_type_hints`) |
| | `llm_review` | false | Optional advisory review by an LLM |
| `security` | `enabled`, `static_scan`, `llm_audit` | true | FR-14 audit layers |
| | `block_severity` | high | Findings at or above this severity trigger a fix loop |
| | `max_fix_loops` | 2 | Automatic security fix attempts before asking a human |
| | `max_chars_per_batch` | 12000 | Amount of code sent per audit LLM call |
| `checkpoints` | `enabled`, `stages` | true, 5 stages | When snapshots are taken (FR-17) |
| | `max_kept` | 12 | Oldest snapshots are pruned; the latest passing one is always kept |
| `release` | `generate_docker`, `generate_readme` | true | Packaging in the Release stage |

---

## 5. Persistence

A relational database through SQLAlchemy 2.0, with **SQLite in WAL mode by default** (zero setup) and **PostgreSQL** in production (`docker compose up` runs Postgres 16). There are 10 tables (runs, agent_states, tasks, events, llm_calls, approvals, guardrail_events, security_findings, checkpoints, schema_meta). Each mutation writes only the rows and columns it changed, in one transaction, with optimistic versioning across processes. On a measured run this writes about 10× fewer bytes than the old JSON file store. The schema, indexes, measurements and trade-offs are in [documentation/DATABASE.md](documentation/DATABASE.md).

```bash
python main.py db info      # dialect, file, journal mode, run count
python main.py db stats     # cross-run analytics
python main.py db migrate   # (re)import legacy logs/runs/*.json — automatic on first boot
```

## 6. Safety

- Every path an agent writes goes through `guardrails.safe_resolve`, which uses `Path.is_relative_to` against the run's project directory. Absolute paths, `..` traversal, and sibling-prefix tricks are rejected.
- The only code that deletes anything is `safe_rmtree`, and it refuses any target outside the project or the project root itself (NFR-05).
- Subprocesses use argument lists (never `shell=True`), run with `cwd` set to the project, and have timeouts.
- API keys are read from `.env`, which is git-ignored. Generated code is scanned for hard-coded secrets.

## 7. API (human-in-the-loop)

| Method | Path | Purpose |
|---|---|---|
| POST | `/api/runs` · `/api/runs/{id}/start` | Create and start a run |
| GET | `/api/runs?limit=&offset=&status=` | Paginated run summaries (no documents) |
| GET | `/api/runs/{id}?after_id=N` | Run state + only the events newer than `N` (incremental polling) |
| DELETE | `/api/runs/{id}` | Delete a run and all its rows |
| GET | `/api/analytics` | Cross-run stats: pass rates, LLM calls/tokens/latency per agent, guardrail hits, human decisions |
| POST | `/api/runs/{id}/answer` | Clarification answers |
| POST | `/api/runs/{id}/decision` | `{decision, feedback}` for plan, code, or escalation |
| POST | `/api/runs/{id}/abort` | Abort the run |
| GET | `/api/runs/{id}/summary` | Workflow summary (NFR-06) |
| GET | `/api/runs/{id}/checkpoints` | Snapshots and the last passing checkpoint |
| POST | `/api/runs/{id}/rollback` | `{checkpoint_id?, resume?}`: abort and restore (FR-17) |
| POST | `/api/runs/{id}/abort?rollback=true` | Abort and restore the last passing checkpoint |
