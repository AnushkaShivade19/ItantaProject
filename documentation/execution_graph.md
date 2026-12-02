# Agentic Pipeline Execution Graph

The pipeline is a LangGraph `StateGraph` defined in [`backend/core/orchestrator.py`](../backend/core/orchestrator.py).
Every node maps to one SDLC stage. Yellow nodes are **human-in-the-loop checkpoints**.

```mermaid
flowchart LR
    START([spec]) --> Intake
    Intake -- "ambiguous" --> HQ{{"Human: answer<br/>clarifying questions"}}
    HQ --> Intake
    Intake --> Architect --> Planner --> PlanReview{{"Plan Review<br/>(human)"}}
    PlanReview -- "reject + feedback" --> Planner
    PlanReview -- approve --> QA["QA (TDD)<br/>write failing tests<br/>+ verify RED"]
    QA --> Designer["Designer<br/>(UI, staged)"] --> Coder["Backend Coder<br/>(staged)"]
    Coder --> CodeReview{{"Code Review<br/>diff · human above threshold"}}
    CodeReview -- "reject + feedback" --> Designer
    CodeReview -- "approve / auto" --> Validator["Validator<br/>pytest · jest · ruff · mypy"]
    Validator -- pass --> Security["Security Audit<br/>static rules + AI review"]
    Security -- clean --> Release["Release<br/>Docker + summary report"] --> DONE([completed])
    Security -- "blocking finding (≤ max_fix_loops)" --> QA
    Security -- "fix budget spent" --> SecH{{"Security decision (human)<br/>fix · accept risk · rollback · abort"}}
    SecH -- "fix + guidance" --> Security
    SecH -- accept --> Release
    Validator -- fail --> Recovery["Recovery<br/>classify + targeted fix"]
    Recovery -- "retry (≤ max_recovery_loops)" --> QA
    Recovery -- "exhausted / needs judgment" --> Esc{{"Escalation (human)<br/>retry · accept · abort"}}
    Esc -- "retry + guidance" --> Recovery
    Esc -- accept --> Security
    Esc -- abort --> ABORT([aborted])
    Esc -- rollback --> RB([restore last passing checkpoint])
    SecH -- rollback --> RB

    classDef human fill:#f59e0b,color:#000,stroke:#b45309;
    class HQ,PlanReview,CodeReview,Esc,SecH human;
```

Checkpoints (snapshots of files and state) are taken after `plan_review`, `qa`, `validator`, `security_audit` and `release`. Those taken while validation is green are **passing** checkpoints. `POST /api/runs/{id}/rollback` (or `python main.py rollback <run>`) aborts the run and restores the last passing checkpoint, or any checkpoint you choose. With `resume: true` the pipeline continues from that point.

## Nodes and SDLC stages

| # | Node | SDLC stage | Responsibility | Requirement |
|---|------|-----------|----------------|-------------|
| 1 | `intake` | Requirements | Ask ≤3 clarifying questions, or emit the structured spec (summary, features, acceptance criteria, proposed architecture, constraints) | FR-01, FR-02 |
| 2 | `architect` | Design | Folder layout, modules, data models (`db_schema`), API contracts | FR-04 |
| 3 | `planner` | Planning | Ordered atomic tasks with `risk_level`, `estimated_file_scope`, `checkpoint`; topologically sorted | FR-05, §8.1 |
| 4 | `plan_review` | Planning (human) | Pause for approval; reject sends feedback back to the Planner | FR-06 |
| 5 | `qa` | Test-first | Write failing tests per task, **run them before code exists** (red phase) | FR-11 |
| 6 | `designer` | Implementation | UI files for frontend tasks, **staged** | FR-08 |
| 7 | `backend_coder` | Implementation | Code to make the tests pass, **staged**, can't edit tests | FR-08 |
| 8 | `code_review` | Implementation (human) | Shows a unified diff. Auto-applies below the threshold; needs a human above the threshold, on security flags, or for checkpoint tasks | FR-09 |
| 9 | `validator` | Verification | Per-task tests, lint (blocking: syntax errors/undefined names), type check | FR-12 |
| 9b | `security_audit` | Security | Static pattern scan + LLM audit (injection, auth, logic). A blocking finding sends the affected tasks back to the coder. Every finding gets a resolution: fixed / open / accepted_risk | FR-14 |
| 10 | `recovery` | Recovery | Classify the failure, fix only the failing tasks (code or test), bounded loop, escalate | FR-15 |
| 11 | `release` | Release | `requirements.txt`, `Dockerfile`, `docker-compose.yml`, README, summary report | NFR-06, §9.1 |

## How pause and resume work

Durable state lives in `StateManager` (`backend/logs/runs/<run_id>.json`). A checkpoint:

1. A gate calls `state.request_approval(...)`, which sets `run.status = awaiting_input`.
2. Every conditional edge sees the halted status and routes to `END`, so the graph invocation finishes.
3. The human decides through `POST /api/runs/{id}/decision` or the CLI prompt. `core/hitl.py` updates the state: it marks the gate `success`, or resets the nodes that need to run again.
4. The graph is invoked again from `START`. Nodes already `success` are skipped, so execution continues at the right node.

## Two classes of failure

| Failure | Example | Handled by | Limit |
|---------|---------|-----------|-------|
| Infrastructure | LLM timeout, HTTP 429, invalid JSON | Orchestrator retries the same node with back-off | `retry.max_attempts`, `retry.hard_fail_after` |
| Validation | Test fails, syntax error | Recovery node, a targeted fix, then the loop to QA | `retry.max_recovery_loops`, then human escalation |
