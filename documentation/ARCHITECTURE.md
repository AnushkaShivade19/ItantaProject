# Architecture

Skynet is a LangGraph state machine of twelve nodes. Each node is one agent with one job; agents never call each other — they read and write a typed run state that is saved to PostgreSQL after every change. The model decides *what to write*; code decides *what happens next*.

## Execution graph

```mermaid
flowchart LR
    START([prompt]) --> Intake
    Intake -- ambiguous --> HQ{{"You: answer questions"}}
    HQ --> Intake
    Intake --> Architect --> Planner --> PlanReview{{"Plan review"}}
    PlanReview -- "reject + feedback" --> Planner
    PlanReview -- approve --> QA["QA · write failing tests, verify RED"]
    QA --> Designer["Designer · UI (staged)"] --> Coder["Backend Coder (staged)"]
    Coder --> CodeReview{{"Code review"}}
    CodeReview -- "reject + feedback" --> Designer
    CodeReview -- "approve / auto" --> Validator["Validator · pytest, jest, ruff, mypy, integrity"]
    Validator -- pass --> Security["Security audit · rules + AI"]
    Security -- clean --> Release["Release · Docker + report"] --> DONE([done])
    Security -- "blocking finding" --> QA
    Security -- "fix budget spent" --> SecH{{"Security decision"}}
    Validator -- fail --> Recovery["Recovery · classify + targeted fix"]
    Recovery -- retry --> QA
    Recovery -- "stuck / out of loops" --> Esc{{"Escalation"}}
    classDef human fill:#d97757,color:#1a0f0b,stroke:#b5543a;
    class HQ,PlanReview,CodeReview,Esc,SecH human;
```

Defined in [`backend/core/orchestrator.py`](../backend/core/orchestrator.py).

## Agents

| # | Node | Model | Responsibility | Requirement |
|---|---|---|---|---|
| 1 | `intake` | gpt-oss-20b | Up to 3 clarifying questions, then the structured spec (summary, features, acceptance criteria, proposed architecture, constraints) | FR-01, FR-02 |
| 2 | `architect` | gpt-oss-120b | Folder layout, modules, data models, API contracts | FR-04 |
| 3 | `planner` | gpt-oss-120b | 3–8 atomic tasks, topologically sorted, with risk, file scope, checkpoint flag | FR-05 |
| 4 | `plan_review` | — | Pauses for your approval; rejection re-plans with your feedback | FR-06 |
| 5 | `qa` | gpt-oss-120b | One test file per task, run immediately; a test that passes before code exists is rewritten | FR-11 |
| 6 | `designer` | gpt-oss-120b | UI files for frontend tasks, staged | FR-08 |
| 7 | `backend_coder` | gpt-oss-120b | Code that makes the tests pass, staged; cannot edit tests | FR-08 |
| 8 | `code_review` | — | Applies small safe diffs; asks you about large, flagged or checkpoint changes | FR-09 |
| 9 | `validator` | — | Exit codes from pytest/jest, ruff, mypy, plus a test-integrity check | FR-12 |
| 10 | `security_audit` | rules + gpt-oss-120b | Injection, auth and logic flaws; automatic fix loop; resolution per finding | FR-14 |
| 11 | `recovery` | gpt-oss-120b | Classifies failures, fixes only failing tasks (code or test), bounded loop, escalates | FR-15 |
| 12 | `release` | — | `requirements.txt`, `Dockerfile`, `docker-compose.yml`, README, summary report | NFR-06 |

Pass/fail always comes from real process exit codes, never from asking a model.

## Human checkpoints

| Checkpoint | Opens when | Your choices |
|---|---|---|
| Clarification | The prompt is ambiguous | Answer up to 3 questions |
| Plan review | Always (unless `hitl.plan_approval: false`) | Approve · reject with feedback |
| Code review | More than `require_approval_above_files` files change, a security pattern matches, or a checkpoint task is touched | Approve · reject with feedback |
| Escalation | Recovery runs out of loops, stops making progress, or needs judgment | Retry with guidance · accept · roll back · abort |
| Security decision | Blocking findings remain after `security.max_fix_loops` | Fix with guidance · accept the risk · roll back · abort |

**Pause and resume.** A checkpoint sets the run to `awaiting_input` and every edge routes to the graph's end. Your decision updates the saved state through [`core/hitl.py`](../backend/core/hitl.py) (shared by the API and the CLI); the graph is invoked again and finished nodes skip themselves.

## Failure handling

| Failure | Example | Handled by | Limit |
|---|---|---|---|
| Infrastructure | Timeout, HTTP 429, invalid JSON | Retry the same node with back-off | `retry.max_attempts` |
| Permanent | Unknown model, bad key, daily quota gone | Fail immediately with a clear message | — |
| Validation | Failing test, syntax error | Recovery → targeted fix → back to QA | `retry.max_recovery_loops`, early stop on no progress |
| Test gaming | Code special-cases a test's input | Integrity check fails validation; Recovery fixes the test or the code | same as validation |

Recovery classifies each failure from the test output (`missing_module`, `syntax_error`, `assertion_mismatch`, `timeout`, `test_gaming`, …) before calling the model, and resets only the failing tasks.

**Rate limits.** A client-side limiter ([`core/rate_limiter.py`](../backend/core/rate_limiter.py)) reserves tokens per model in a 60-second window before each call, moves to the fallback model when the primary is busy, and remembers daily usage across restarts — keeping runs inside Groq's free tier.

## Checkpoints and rollback (FR-17)

After `plan_review`, `qa`, `validator`, `security_audit` and `release`, project files and run state are snapshotted into `<project>/.checkpoints/`. Snapshots taken while validation passes are *passing* checkpoints. Rolling back restores files exactly (newer files are removed, only inside the project folder) and the workflow state, keeps the audit history, and can resume the pipeline from that point.

## Where things live

| Data | Location |
|---|---|
| Run state, tasks, approvals, events, model calls, findings, checkpoints | PostgreSQL — see [Database](DATABASE.md) |
| Generated project files | PostgreSQL `project_files` (durable) + `backend/output_projects/<run_id>/` (working copy) |
| Activity log | `events` table, shown live in the dashboard chat |

## Safety

- Every write goes through `guardrails.safe_resolve` (`Path.is_relative_to` the project folder): absolute paths, `..` and sibling-prefix tricks are rejected.
- Only `safe_rmtree` deletes, and never outside the project (NFR-05).
- Blocked: `.env`, `*.pem`, `*.key`, `.git/*`, files over 64 KB, unlisted languages. The coder cannot edit tests.
- Subprocesses use argument lists (no `shell=True`), run inside the project folder, and time out.
- API keys come only from environment variables; generated code is scanned for hard-coded secrets.
