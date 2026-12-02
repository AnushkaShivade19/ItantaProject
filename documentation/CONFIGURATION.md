# Configuration

All behaviour is set in one file, [`backend/config/config.yaml`](../backend/config/config.yaml) (NFR-03). Secrets never go there — they come from environment variables.

## Environment variables

| Variable | Where | Example | Purpose |
|---|---|---|---|
| `GROQ_API_KEY` | backend | `gsk_…` | Model access for every agent |
| `<AGENT>_API_KEY` | backend | `QA_API_KEY` | Optional per-agent key override |
| `DATABASE_URL` | backend | `postgresql://user:pw@host/db?sslmode=require` | PostgreSQL. `postgres://`, `postgresql://` and `postgresql+psycopg://` all work. Unset → SQLite file `backend/data/agentic.db` |
| `CORS_ORIGINS` | backend | `https://your-app.vercel.app` | Comma-separated origins allowed to call the API. Exact match, no trailing `/` |
| `REACT_APP_BACKEND_URL` | frontend (build time) | `https://your-api.onrender.com` | API address compiled into the site. No trailing `/`, no `/api` |
| `POSTGRES_PASSWORD` | repo root `.env` | — | Password for the local `docker compose` database |
| `TEST_DATABASE_URL` | tests only | `…/agentic_test` | Run the test suite on PostgreSQL (that database is wiped) |

Locally these live in `backend/.env`, `frontend/.env` and `.env` — all git-ignored. In production they are set in the Render and Vercel dashboards.

## `config.yaml`

### Models — `llm`

| Key | Default | Meaning |
|---|---|---|
| `default_model` / `fast_model` | `openai/gpt-oss-120b` / `openai/gpt-oss-20b` | Routed through LiteLLM; any provider works |
| `temperature`, `max_tokens`, `timeout_seconds` | 0.2 · 3000 · 90 s | Defaults for every call |
| `reasoning_effort` | `low` | Fewer hidden reasoning tokens on gpt-oss |
| `fallback_models` | both gpt-oss models | Used when the primary model's per-minute budget is busy |
| `rate_limit_retries` | 6 | 429s retried inside the call, not by re-running the agent |
| `rate_limits` | 8k TPM · 30 RPM · 1k RPD · 200k TPD per model, `safety_factor` 0.85 | Free-tier protection: calls wait for budget before reaching Groq |

### Agents — `agents.<name>`

`model`, `temperature`, `max_tokens` per agent. Intake uses gpt-oss-20b; architect, planner, QA, coders, security and recovery use gpt-oss-120b; plan review, code review and release use no model.

### Retries — `retry`

| Key | Default | Meaning |
|---|---|---|
| `max_attempts` / `backoff_seconds` | 5 / 5 | Infrastructure retries for one node (timeouts, invalid JSON) |
| `max_recovery_loops` | 3 | Validation fix cycles before asking you |
| `stagnation_loops` | 2 | Ask you early if passing tests stop improving |
| `hard_fail_after` | 50 | Absolute cap on infrastructure retries per run |

### Human checkpoints — `hitl`

| Key | Default | Meaning |
|---|---|---|
| `plan_approval` | `true` | Pause for plan approval (FR-06) |
| `code_review` | `threshold` | `always` · `threshold` · `never` (FR-09) |
| `require_approval_on_security_flags` | `true` | A flagged diff always needs you |
| `respect_task_checkpoints` | `true` | Tasks the planner marks as checkpoints need you |
| `escalate_on_exhausted_retries` | `true` | `false` fails the run instead of asking |

### Guardrails — `guardrails`

| Key | Default | Meaning |
|---|---|---|
| `require_approval_above_files` | 5 | Staged-file threshold for code review |
| `max_file_bytes` / `max_tasks_per_project` | 64 KB / 40 | Hard limits |
| `allowed_languages` | python, javascript, typescript, html, css | Other file types are blocked |
| `forbidden_paths` | `.git/*`, `.env`, `*.pem`, `*.key` | Never writable |
| `protect_tests_from_coder` | `true` | The coder cannot edit tests |
| `forbid_network_calls_in_tests` | `true` | Flags unmocked network calls |
| `require_type_hints` | `false` | `true` makes mypy errors blocking |
| `security_patterns` | 6 rules | eval/exec, shell, file deletion, unsafe deserialisation, SQL string formatting, hard-coded secrets |

### Planning, validation, security, checkpoints

| Section | Key | Default | Meaning |
|---|---|---|---|
| `planning` | `min_tasks` / `max_tasks` | 3 / 8 | Plan size; packaging-only tasks are dropped |
| `validation` | `test_timeout_seconds` | 120 | Per test process |
| | `verify_red_phase` / `regenerate_green_tests` | `true` / `true` | Tests must fail before code exists |
| | `run_lint`, `lint_blocking_codes` | `true`, E9 F63 F7 F82 | ruff: syntax errors and undefined names block |
| | `run_type_check` | `true` | mypy, advisory by default |
| | `detect_test_special_casing` | `true` | Fail when code hard-codes test inputs |
| `security` | `block_severity` | `high` | Findings at or above this trigger a fix loop |
| | `max_fix_loops` | 2 | Automatic fixes before asking you |
| | `max_chars_per_batch` | 9000 | Code per audit call (fits the free-tier minute budget) |
| `checkpoints` | `stages` / `max_kept` | 5 stages / 12 | When snapshots are taken; latest passing one is always kept |
| `release` | `generate_docker`, `generate_readme` | `true` | Packaging |
| `coding_standards` | — | 5 rules | Added to every code-writing prompt (FR-08) |
