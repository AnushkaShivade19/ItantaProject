# Skynet — Agentic AI Software Development Framework

Describe a project in plain English. Twelve AI agents take it through the whole software life cycle — requirements, design, planning, **failing tests first**, code, verification, security audit and release — and hand back a tested, Dockerised project. You stay in control at defined checkpoints: clarifying questions, plan approval, risky diffs and stuck recoveries.

**Stack:** Python · FastAPI · LangGraph · LiteLLM (Groq `gpt-oss-120b` / `20b`) · PostgreSQL 16 · React 19

| | |
|---|---|
| **Live demo** | Frontend on Vercel · API on Render · database on Neon — see [Deployment](documentation/DEPLOYMENT.md) |
| **Tests** | 66 framework tests, no API key needed |
| **Config** | One file: [`backend/config/config.yaml`](backend/config/config.yaml) |

---

## How it works

```mermaid
flowchart LR
    Spec([Your prompt]) --> Intake --> Architect --> Planner --> PR{{Plan review}}
    PR --> QA["QA · failing tests"] --> Coder["Coder · staged diff"] --> CR{{Code review}}
    CR --> Validator["Validator · pytest, ruff, mypy"]
    Validator -- pass --> Security["Security audit"] --> Release["Release · Docker + report"]
    Validator -- fail --> Recovery -- retry --> QA
    Recovery -. stuck .-> Esc{{Escalation}}
    classDef human fill:#d97757,color:#1a0f0b,stroke:#b5543a;
    class PR,CR,Esc human;
```

| Stage | Agent | Produces |
|---|---|---|
| Requirements | Intake | Clarifying questions, then a structured spec (JSON · YAML · Markdown) |
| Design | Architect | Folder layout, modules, data models, API contracts |
| Planning | Planner → **you** | Ordered atomic tasks with risk, file scope and checkpoint flags |
| Test first | QA | One test file per task, **run before the code exists** to prove it fails |
| Build | Designer, Backend Coder → **you** | Staged files shown as a diff before anything is written |
| Verify | Validator | Test, lint, type-check and test-integrity results |
| Recover | Recovery → **you** if stuck | Failure classification, targeted fixes, bounded retries |
| Secure | Security Audit | Static rules + AI review, automatic fix loop, resolution for every finding |
| Ship | Release | `Dockerfile`, `docker-compose.yml`, README, summary report |

Details: [Architecture](documentation/ARCHITECTURE.md).

---

## Quick start (local)

Requires Python 3.11+, Node 18+, Docker and a [Groq API key](https://console.groq.com) (free).

```bash
# 1. Database (repo root)
echo POSTGRES_PASSWORD=choose_a_password > .env
docker compose up -d postgres

# 2. Backend
cd backend
python -m venv .venv && .venv\Scripts\activate          # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
echo GROQ_API_KEY=your_key > .env
echo DATABASE_URL=postgresql://agentic:choose_a_password@127.0.0.1:5432/agentic >> .env
uvicorn server:app --port 8000

# 3. Frontend (new terminal)
cd frontend
echo REACT_APP_BACKEND_URL=http://localhost:8000 > .env
yarn install && yarn start                              # http://localhost:3000
```

Prefer the terminal? `python main.py run "A FastAPI service that stores notes with tags"` runs the same pipeline with checkpoints as prompts.

`.env` files are git-ignored. Never commit API keys.

---

## Using it

1. Type a project description on the home screen and press Enter.
2. Answer any clarifying questions, then approve the plan in the chat.
3. Watch the agents work: the agent graph shows who is busy and what they did; Preview and Code show the result as it is written.
4. Approve large or risky diffs when asked.
5. Download the finished project as a zip — every project is also stored in PostgreSQL.

---

## Documentation

| Document | What's inside |
|---|---|
| [Architecture](documentation/ARCHITECTURE.md) | Agents, execution graph, human checkpoints, failure handling, rollback, safety |
| [Configuration](documentation/CONFIGURATION.md) | Every `config.yaml` setting and environment variable |
| [API & CLI](documentation/API.md) | REST endpoints and command-line usage |
| [Database](documentation/DATABASE.md) | Schema, why relational, performance, operations |
| [Deployment](documentation/DEPLOYMENT.md) | Free hosting on Vercel + Render + Neon, with troubleshooting |
| [Problem statement](documentation/problem_statement.md) | The original brief and requirement IDs (FR-xx, NFR-xx) |

---

## Project layout

```text
backend/
  agents/          one file per agent (intake … release) + review gates
  core/            orchestrator (LangGraph), state, guardrails, workspace, checkpoints,
                   rate limiter, test runner, project store, reporting, logger
  db/              SQLAlchemy engine, 11-table schema, repository, migrations
  config/          config.yaml — the only configuration file
  tests/           framework tests (end-to-end with a fake LLM, guardrails, API, database)
  main.py          CLI
  server.py        FastAPI app
frontend/          React dashboard — see frontend/README.md
documentation/     the documents listed above
docker-compose.yml PostgreSQL + backend + frontend
render.yaml        Render blueprint for the API
```

## Tests

```bash
cd backend
python -m pytest -q                                   # SQLite, ~2 min
TEST_DATABASE_URL=postgresql://agentic:pw@127.0.0.1:5432/agentic_test python -m pytest -q   # PostgreSQL
```

## Known limitations

- Generated tests run on the host, not in a sandbox container.
- JavaScript-only backends are not supported (the brief requires Python backends).
- Groq's free tier allows about 200k tokens per model per day — roughly four small projects.
- Runs are sequential; one server process owns a run at a time.
