# Interview Guide — Agentic AI Project Framework

A prep document. It covers what the project does, how it's built, why each technology was chosen, how it compares with other approaches, and how to answer the usual follow-up questions.

---

## 1. Thirty-second pitch

> "AI coding assistants are reactive: a developer still has to break the work down, prompt each piece, check the output, and stitch it together. I built an orchestration layer that does that work itself. It takes a plain-English spec and runs the whole SDLC as a LangGraph state machine of specialised agents: requirements, design, planning, test-first QA, implementation, verification, recovery, and release. Tests are written and **proven to fail before any code exists**. Code is **staged and shown as a diff** before it touches disk. Failures go through a **bounded, targeted recovery loop**, and a human is pulled in only at defined checkpoints: clarifications, plan approval, risky diffs, and escalation. The output is a runnable, tested, Dockerized project plus a summary report."

---

## 2. Problem statement → implementation map

| Requirement | Where it lives | How it's met |
|---|---|---|
| FR-01 clarifying questions | `agents/intake_agent.py` | At most 3 targeted questions per round. The run pauses (`awaiting_input`) and resumes with the answers |
| FR-02 structured spec | `intake_agent.py`, `core/artifacts.py` | Summary, features, acceptance criteria, **proposed architecture**, constraints, written as JSON + YAML + Markdown |
| FR-04 design before code | `agents/architect_agent.py` | Folder tree, modules, data models (`db_schema`), API contracts |
| FR-05 atomic ordered tasks | `agents/planner_agent.py` | Normalised, deduplicated, topologically sorted (Kahn's algorithm), with a task-limit guardrail |
| FR-06 plan approval | `agents/review_gates.py::PlanReviewGate` | Pauses the graph. Reject + feedback triggers a re-plan |
| FR-08 LLM gets spec + project state + standards | `backend_coder_agent.py` | Prompt includes the spec, the failing test, the current file contents, the project file list, and `coding_standards` |
| FR-09 diff before write | `core/workspace.py`, `CodeReviewGate` | Files are staged in `.staging/` with unified diffs. Auto-applied or reviewed by a human |
| FR-11 TDD first | `agents/qa_agent.py::_verify_red` | Each test **runs before the implementation exists**. A test that passes too early is rewritten |
| FR-12 tests block | `agents/validator_agent.py` | Pass/fail comes from real subprocess exit codes. Failure routes to Recovery |
| FR-14 security audit *(extended)* | `agents/security_agent.py` | Static regex rules + LLM audit (injection, auth flaws, logic errors) after validation goes green. A blocking finding triggers a fix loop for the affected tasks, then a human decision. `security_report` records a resolution for every finding |
| FR-15 retry with error output | `agents/recovery_agent.py` | Test output, classification, and targeted feedback go to the coder. Limited by `max_recovery_loops` |
| FR-17 rollback *(extended)* | `core/checkpoints.py`, `hitl.rollback` | Snapshots of files + state after key stages; "passing" ones are taken while validation is green. Abort → restore the last passing (or a chosen) checkpoint, optionally resume from it |
| NFR-02 activity log | `core/logger.py` | Append-only JSONL with a timestamped event for every LLM call, file write, test run, and decision |
| NFR-03 one config file | `config/config.yaml` | Guardrails, retries, HITL, models, validation |
| NFR-04 portability | `server.py` | No required infrastructure. State is JSON files and MongoDB is optional. Runs on Windows and Linux |
| NFR-05 no deletes outside the project | `core/guardrails.py` | `safe_resolve` and `safe_rmtree` check `Path.is_relative_to` |
| NFR-06 summary | `core/reporting.py`, `agents/release_agent.py` | Tasks completed/failed/skipped, files, tests, API calls, tokens, interventions |
| §8 artifacts | `docs/` folder of each generated project | spec, architecture, plan, summary, activity log, Dockerfile, compose file |

---

## 3. Architecture

### 3.1 Layers

```
┌────────────── Interfaces ──────────────┐
│  React dashboard   │   CLI (main.py)   │   both call core/hitl.py for decisions
└─────────┬──────────┴─────────┬──────────┘
          │ REST (FastAPI)     │ in-process
┌─────────▼────────────────────▼──────────┐
│ Orchestrator (LangGraph StateGraph)     │  routing, retries, pause/resume
├─────────────────────────────────────────┤
│ Agents (BaseAgent → LiteLLM)            │  one responsibility each
├──────────────┬──────────────┬───────────┤
│ StateManager │ Workspace +  │ Guardrails│  durable state · sandbox · rules
│ (pydantic →  │ staging/diff │ + TestRun │
│  JSON)       │              │ -ner      │
├──────────────┴──────────────┴───────────┤
│ Logger (JSONL activity log per run)     │
└─────────────────────────────────────────┘
```

### 3.2 Data flow (handoffs)

Agents never call each other. They hand off through **typed, persisted state** (`RunState`):

`spec_input` → **intake** → `specification` → **architect** → `architecture` → **planner** → `tasks[]` → **qa** → `task.test_file_path`, `task.red_phase` → **designer/coder** → `staged_changes[]` (diffs) → **code_review** → `task.code_file_paths` → **validator** → `test_results`, `task.test_status` → **recovery** → `task.recovery_feedback`, `task.rewrite_test` → … → **release** → `summary_report`

Why this matters: every handoff can be inspected (the dashboard renders it), replayed (it's on disk), and tested (the E2E test asserts on it).

### 3.3 Agents and responsibilities (no overlap)

| Agent | Uses an LLM? | One-line responsibility |
|---|---|---|
| Intake | yes (8B) | Turn an ambiguous brief into a precise spec, or ask questions |
| Architect | yes (8B) | Decide structure, data models, and API contracts |
| Planner | yes (8B) | Decompose into ordered, testable tasks with risk metadata |
| Plan Review | **no** | Human gate |
| QA | yes (70B) | Write the tests (the executable spec) and prove they fail |
| Designer | yes (70B) | UI files only |
| Backend Coder | yes (70B) | Make the tests pass. **Not allowed to edit tests** |
| Code Review | **no** | Diff gate: auto-apply or ask a human |
| Validator | **no** (optional advisory LLM) | Run tests, lint, and type checks deterministically |
| Security Auditor | yes (70B) + static rules | Find exploitable flaws, send them back to the coder, track each resolution |
| Recovery | yes (8B) | Classify the failure, target a fix, decide whether to escalate |
| Release | **no** | Package and report |

**Design principle:** use the LLM where judgment is needed (understanding, design, code), and **deterministic code where trust is needed** (verification, gates, safety, reporting). A model is never asked "did the tests pass?" because the exit code already says so.

### 3.4 Human-in-the-loop design

- Checkpoints are **graph nodes**, not ad-hoc `input()` calls, so they look the same in the CLI and the web UI, and they can be configured.
- The approval rule follows risk, so humans aren't asked about everything: a diff needs a human only when it is **large** (more files than the threshold), **security-flagged** (regex rules), or touches a **planner-flagged high-risk task**. Small recovery fixes are applied automatically.
- Each decision is recorded with a timestamp, the decision, and the feedback, and the summary counts interventions. That maps directly to the "Agentic Autonomy" score: humans intervened *only* at defined checkpoints.

---

## 4. Tech stack and why

| Layer | Choice | Why | Alternatives considered |
|---|---|---|---|
| Orchestration | **LangGraph** | Explicit state machine with conditional edges and cycles (needed for the recovery loop), async nodes, supports pause/resume | See §5 |
| LLM gateway | **LiteLLM** | One `acompletion()` call for Groq, OpenAI, Anthropic, Gemini, or local models. Switching provider is a config change. Usage data powers the token and API-call metrics | Direct provider SDKs (lock-in), the LangChain chat-model wrappers (heavier) |
| Default model | **Groq · Llama 3.3 70B / 3.1 8B** | Very fast inference, which matters for multi-agent loops with many calls. Open weights, free tier, JSON mode. 70B for code, 8B for structured or ceremonial steps to save tokens and rate limit | GPT-4o / Claude (stronger code but slower and paid; one config line to switch) |
| Structured output | JSON mode + defensive parsing + pydantic models | Every agent returns a fixed JSON shape, so handoffs are machine-checkable | Free-text parsing (brittle) |
| API | **FastAPI** | Async-native (matches async agents), pydantic validation, OpenAPI docs, `BackgroundTasks` for long runs | Flask (sync), Django (heavy) |
| State / DB | **SQLAlchemy 2.0 → SQLite (WAL) by default, PostgreSQL in production**. 10 relational tables + JSON columns for LLM documents | The data is relational (run → tasks, events, approvals, LLM calls, findings, checkpoints) and needs transactions, FK cascades and cross-run aggregates. SQLite needs zero infrastructure (NFR-04). Postgres comes from one env var | MongoDB (mostly-relational data, needs a server), Redis (memory-first, no relational queries), JSON files (the old approach: ~90× write amplification, see DATABASE.md) |
| Verification | **pytest, jest, ruff, mypy** as subprocesses | Industry standard, deterministic exit codes, fast (ruff is written in Rust) | Asking an LLM to judge correctness (non-deterministic) |
| Frontend | **React 19 + Tailwind + Sandpack** | The brief requires React or Angular. Sandpack gives an in-browser live preview of generated UIs | Angular |
| CLI | **argparse + rich** | A terminal interface is enough per the brief, and rich gives readable tables for plans and diffs | Typer |
| Packaging | **Docker / docker-compose** (generated) | Optional extra in the brief. Isolated `docker compose up` with a health check | — |

---

## 5. Why LangGraph, compared with other architectures

The problem is a **long-running, branching, cyclic workflow** with **human pauses**. That shape drives the choice.

| Option | What it is | Fit for this problem | Verdict |
|---|---|---|---|
| **LangGraph** | Graph or state machine of nodes, with conditional edges, cycles, and state | Native **cycles** (validate → recover → regenerate), **conditional routing** (pass → release, fail → recovery), explicit **END/interrupt points** for humans, async, inspectable graph | ✅ Chosen |
| **CrewAI** | Role-based "crew" of agents with tasks, sequential or hierarchical | Great for role-play collaboration. Control flow is implicit (a manager LLM decides), loops and conditional exits are harder to make **deterministic**, and human gates are less precise | ❌ Too much control handed to the LLM |
| **AutoGen (Microsoft)** | Agents chatting with each other in conversation loops | Flexible, but flow emerges from conversation. Hard to guarantee "tests before code" or "no file write without approval". Termination is conversational, which makes token cost unpredictable | ❌ Can't enforce SDLC ordering |
| **LangChain AgentExecutor / LCEL chains** | One ReAct agent with tools, or linear chains | A single agent juggling every tool loses separation of concerns. Chains are linear (DAGs) and have **no cycles** for recovery | ❌ No loops or multi-agent state |
| **OpenAI Agents SDK / Swarm** | Lightweight handoffs between agents | Ties you to one provider. Handoffs are LLM-decided and there's no first-class graph | ❌ Provider lock-in |
| **Hand-written asyncio state machine** | `while` loop + `if/else` | Fully possible, but I'd be reimplementing routing, the recursion guard, graph visualisation, and eventually checkpointing | ⚠️ Reinvents LangGraph |
| **Temporal / Celery / Airflow** | Durable workflow and task-queue engines | Excellent durability, but heavy infrastructure (violates NFR-04 "no mandatory cloud infra"). Airflow DAGs don't allow cycles. Not built for LLMs | ❌ Overkill, infra-heavy |

**The key argument:** in LangGraph the **control flow is deterministic code** and the **content is LLM-generated**. The model decides *what code to write*, never *whether tests are skipped* or *whether a human is asked*. For autonomous software generation that guarantee matters more than conversational flexibility.

**How I use it:** the graph state is deliberately thin (`run_id`, retry counter). The rich domain state lives in `StateManager`, persisted on every change. Nodes are **idempotent**: completed nodes skip themselves. A pause is "route to END"; a resume is "invoke again" (`core/orchestrator.py`).
*Likely follow-up:* "Why not LangGraph's built-in checkpointer and `interrupt()`?" Answer: the dashboard needed a plain JSON state document it could poll and render, and the idempotent-node approach gives the same pause/resume semantics with one source of truth. Moving to `SqliteSaver` + `interrupt()` is a straightforward next step if I need time-travel and branching history.

---

## 6. Failure strategy

**Detect:** real exit codes (pytest/jest), ruff blocking codes (syntax errors, undefined names), timeouts on every subprocess, JSON-schema checks on every LLM response, and guardrail violations.

**Classify (deterministically, before any LLM call):** `missing_module`, `syntax_error`, `assertion_mismatch`, `missing_attribute`, `type_error`, `timeout`, `no_tests`. This reaches the Recovery LLM as context.

**Respond by failure type:**

| Type | Response |
|---|---|
| LLM or infrastructure (429, timeout, bad JSON) | Retry the same node with back-off. Honour a 429's `retry-after`. `max_attempts`, then the run fails |
| Wrong implementation | Recovery writes targeted feedback; **only the failing tasks** are reset; the coder regenerates with the test output plus current file contents |
| Broken test (contradicts the spec, wrong import path) | Recovery sets `target: "test"` and QA rewrites only that test |
| Test that passes too early (a weak test) | Caught in the red phase and regenerated once with a stricter instruction |
| Guardrail violation | The file is blocked and logged; nothing reaches disk |
| Retries exhausted, or a human judgment call | **Escalation checkpoint**: retry with guidance / accept / abort |
| Crash or restart | State is persisted on every change; old snapshots load (new fields have defaults); a failed or aborted run still gets a summary report |

**Bug I fixed (a good story to tell):** in the first version, after Recovery ran, the coder skipped every task that already had files, so the "retry" re-validated the same broken code until LangGraph's recursion limit crashed the run. The fix was per-task `coder_done` flags reset only for failing tasks, recovery-node reset after each validation, a configurable `max_recovery_loops`, and a computed `recursion_limit`. There is an E2E regression test for it: a buggy first attempt must recover in exactly one loop.

---

## 7. Keeping TDD honest

1. QA writes tests from `task.test_focus` **before** any code exists.
2. The test is **executed immediately**. It must fail (`red_phase = failing_as_expected`). A passing test gets rewritten.
3. The coder is **blocked by guardrails from editing tests** (`protect_tests_from_coder`), so it can't "fix" a failure by weakening the test.
4. Only Recovery can decide a test is wrong, and then QA, not the coder, rewrites it.
5. The summary reports `TDD red phase verified: n/n` and the final pass rate.

---

## 8. Guardrails and safety

- **Sandbox:** every path is resolved against the run's directory with `Path.is_relative_to`. String-prefix checks (my original code) could be bypassed by a sibling folder such as `<run_id>-evil`, and I fixed that.
- **File rules:** forbidden paths (`.env`, `*.pem`, `.git/*`), size cap, language allow-list.
- **Security patterns:** eval/exec, shell execution, recursive delete, pickle/yaml.load, SQL string formatting, hard-coded secrets. A match **forces human review** of the diff.
- **Tests:** network calls without mocks are flagged.
- **Execution:** no `shell=True`, `cwd` set to the project, timeouts on everything, deletion only through `safe_rmtree`.

---

## 9. Observability

- `logs/events/<run_id>.jsonl`: append-only, timestamped log of every node transition, LLM call (model, tokens), file staged or applied, test run, guardrail event, and human decision.
- `logs/runs/<run_id>.json`: a full state snapshot after every change.
- Dashboard: live pipeline view, task list with risk and red-phase badges, diff viewer, validator output, recovery feedback, workflow summary.
- `summary_report.json|md` in each generated project.

---

## 10. Honest limitations (from the reflection document)

- **LLM non-determinism:** the same spec can produce different plans. Mitigated by low temperature, JSON schemas, and deterministic verification, but not removed.
- **Abort is cooperative:** it stops at the next node boundary. An LLM call already in flight finishes first.
- **JS tests need a Node/Jest setup** in the generated project. If `npx` is missing, those tasks are reported as *skipped*, not passed.
- **Per-task unit tests:** there's no generated cross-module integration suite yet.
- **Security audit coverage:** regex rules plus an LLM reviewer. There's no taint analysis or dependency CVE scan yet (adding `bandit` / `pip-audit` would help), and the LLM can miss issues or report false positives. Findings are tracked by fingerprint, so a renamed function can look "fixed".
- **Checkpoints are file copies:** simple and portable, but they use disk space (capped by `max_kept`) and don't capture external side effects such as a database the generated app wrote to.
- **Scaling:** state is in a database with optimistic versioning, so the CLI and the server can share it. Several API workers on PostgreSQL would still need a job queue so that only one worker executes a given run. PostgreSQL is verified at DDL level only (no live Postgres test yet).
- **Free-tier rate limits** on Groq slow down long runs (hence the 30-second back-off).

**With more time:** bandit / pip-audit in the security stage, git-based checkpoints (with diffs between checkpoints), the LangGraph checkpointer with `interrupt()`, running independent tasks in parallel, sandboxing test execution in Docker, and an evaluation harness across the five complexity tiers.

---

## 11. Likely interview questions and answers

**Q: Why multiple agents instead of one big prompt?**
Separation of concerns and context control. Each agent gets a small, focused prompt and a strict JSON contract. A single prompt that designs, plans, tests, and codes loses focus, can't be retried in part, and can't be gated by a human between steps.

**Q: How do agents communicate?**
Through persisted, typed state (pydantic `RunState`), never directly. That makes handoffs inspectable, replayable, and testable.

**Q: How do you stop infinite loops?**
`max_recovery_loops` (validation), `max_attempts` and `hard_fail_after` (infrastructure), and a LangGraph `recursion_limit` computed from the loop budget. When the budget runs out the run *escalates to a human*; it doesn't spin or crash.

**Q: How is pause and resume implemented?**
A gate calls `request_approval`, which sets the status to `awaiting_input`. Every edge routes to END. The human's decision updates state through `core/hitl.py`, then the graph runs again and completed nodes skip themselves. The same code serves the REST API and the CLI.

**Q: What stops the coder from cheating?**
Guardrails block it from writing test files; tests are proven to fail before any code exists; pass/fail comes from exit codes, not from the model.

**Q: Why a relational database and not MongoDB?**
The access patterns are relational: tasks of a run in plan order, events after id N for a run, LLM calls per agent across all runs, cascade-deleting a run. Those need joins, indexes, aggregates, FK integrity and multi-row transactions. LLM-shaped documents (spec, architecture, reports) live in JSON/JSONB columns, so I keep document flexibility where it matters. SQLite gives all of this as a single file (NFR-04: no mandatory infrastructure). PostgreSQL is one `DATABASE_URL` away. MongoDB was configured in the original code but never used, and a dead Atlas URL actually stopped the server from starting.

**Q: What did you optimise, with numbers?**
The old store rewrote the whole run JSON on every state change: 121 rewrites and ~920 KB for a ~10 KB run, O(n²) in tasks. Now every mutation writes one row and only the changed columns, in one transaction: ~96 KB *including* the event log, and 55 ms of total storage time per run. The dashboard used to re-download the whole log every 700 ms; it now polls `after_id` on a `(run_id, id)` index. The project list went from every full run to one summary row each, paginated.

**Q: What happens if the CLI and the server touch the same run?**
SQLite WAL with a busy timeout handles concurrent access. Each process caches runs, and `get()` checks `runs.version` (a PK lookup) to reload stale copies. Writes use `WHERE version = :expected`, so a race is detected and logged, then resolved last-writer-wins. Because writes are column-level, the other process's changes to other columns survive. On startup, runs a crashed process left `running` are marked failed and can be rolled back or resumed from a checkpoint.

**Q: Why Groq and Llama?**
Speed and cost for a call-heavy loop, open weights, and a free tier for a hackathon. Because of LiteLLM, switching to GPT-4o or Claude for harder tiers is one line in `config.yaml`, and each agent can use a different model.

**Q: How do you know it works?**
44 framework tests, including end-to-end LangGraph runs with a scripted fake LLM. They check plan approval, the red phase, recovery from deliberately buggy code, diff rejection and regeneration, escalation, abort, a security fix loop (code using `eval` is flagged, fixed, and re-audited as resolved), accepting security risk, rollback to the last passing checkpoint, rollback-and-resume from the red-phase checkpoint, artifact generation, API-call accounting, and the database layer (row-level writes, cross-process visibility, race detection, cascade delete, FK enforcement, analytics, crash recovery, legacy import). They need no API key, use a throw-away SQLite DB, and run in about a minute.

**Q: How does the security audit avoid blocking everything on false positives?**
Only findings at or above `block_severity` (default *high*) block. Lower ones are reported as *open*. Blocking findings get an automatic fix loop first. After that a human can **accept the risk with a written justification**, which is recorded in `security_report.md`. That gives a clear audit trail rather than a silent pass.

**Q: What exactly does rollback restore?**
The project files (byte-for-byte copies; files created later are deleted, only inside the sandbox) and the workflow part of the run state (spec, plan, tasks, test results, agent statuses, loop counters). The audit history is preserved: approvals, metrics, guardrail events, and the checkpoint list itself. Because the agent statuses are restored too, **resume** continues from exactly that point in the graph.

**Q: What's the hardest part?**
State handoffs across loops: making every node idempotent so resume and recovery re-run exactly the right work (only failing tasks, only unapproved code). That's where the original recursion bug lived.

**Q: How would you scale this to Tier 5 (MongoDB joins with Change Streams)?**
The planner would put sync, join, and stream tasks in dependency order and mark the stream task as high-risk, so it's a checkpoint. QA would mock Mongo (`mongomock`) for unit tests, and the coder would get the 70B or a stronger model through per-agent config. The main missing piece is an integration test stage against a real Mongo container, run via the generated `docker-compose.yml`.

---

## 12. Demo script (about 5 minutes)

1. `python main.py run "Tier 1: a FastAPI CRUD 'Ledger' service with strict pydantic validation"`
2. Answer the clarifying questions, which shows **FR-01**.
3. **Plan review:** show the risk and checkpoint columns. Reject once with feedback ("split validation into its own task") and show the re-plan, then approve.
4. Point at the log line `red phase · t-001 · failing_as_expected` (**TDD**).
5. **Code review:** open the diff in the dashboard and approve.
6. **Deliberate failure:** set `retry.max_recovery_loops: 0`, or give an underspecified spec, to show classification, targeted fixes, and escalation with *retry with guidance*.
7. Show the **Security Audit** tab: findings, their resolutions, and `docs/security_report.md`.
8. **Rollback:** open **Checkpoints**, click *Roll back to last passing*, or restore the red-phase checkpoint with ▶ resume.
9. End on the **workflow summary**, then run `cd output_projects/<id> && python -m pytest -q && docker compose up --build`.
