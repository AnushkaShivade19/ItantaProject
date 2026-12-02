"""
Recovery Agent — diagnoses validation failures and decides what happens next (FR-15).

Failure handling is layered:

1. **Infrastructure failures** (LLM timeout, 429, invalid JSON) are retried
   by the orchestrator with back-off (``retry.max_attempts``) — they never
   reach this agent.
2. **Validation failures** come here. Each failing task is *classified*
   deterministically from its test output (missing module, syntax error,
   assertion mismatch, broken test, timeout, lint) and the LLM proposes a
   targeted fix: either regenerate the **code** or rewrite a broken **test**.
   Only the affected tasks are reset — passing tasks are never touched.
3. **Escalation.** After ``retry.max_recovery_loops`` cycles, or when the LLM
   decides the failure needs human judgment (e.g. contradictory
   requirements), a human checkpoint is opened with three options:
   retry with guidance · accept current state · abort.

Return dict: ``{"action": "retry" | "escalate", ...}`` — the orchestrator
resets the implementation loop on ``retry``.
"""

from __future__ import annotations

import json
import re
from typing import Any

from core.state_manager import AgentStatus, RunStatus
from core.workspace import Workspace

from .backend_coder_agent import related_tests
from .base_agent import BaseAgent

PAYLOAD_CHARS = 12000  # whole recovery prompt — fits the free tier's 8k tokens/minute

SYSTEM_PROMPT = """You are the Recovery Agent in a TDD-first AI software pipeline.
You receive failing tasks with: test file, implementation files, test output,
and a pre-computed failure_class. Decide, per task, the smallest fix.

Return ONLY this JSON object:
{
  "diagnosis": "<1-2 sentence overall root cause>",
  "fixes": [
    {
      "task_id": "<id>",
      "target": "code" | "test",
      "feedback": "<precise instructions: which file, what is wrong, how to fix>"
    }
  ],
  "escalate": false,
  "escalation_reason": ""
}

Rules:
- target "test" ONLY when the test itself is wrong (bad import path that contradicts
  task.files, asserts behaviour that contradicts the spec, syntax error in the test).
  Otherwise target "code" — tests are the specification.
- `related_tests` are other tasks' tests on the same module. If two tests demand
  contradictory behaviour, decide which one matches the specification / acceptance
  criteria and set target "test" for the OTHER one, explaining the correct behaviour.
  Never keep changing code back and forth between two contradictory tests.
- A test that monkeypatches attributes of built-in types (datetime.datetime.now …)
  is broken — target "test".
- RE-COMPUTE every expected value in failing / related tests from their inputs
  (do the arithmetic). If an assertion's expected value is inconsistent with its
  inputs or with the specification, the TEST is wrong — target "test" and state the
  correct value. Never tell the coder to special-case an input to match a wrong test.
- failure_class "test_gaming" means the code hard-codes test inputs: tell the coder to
  remove the special case, and fix whichever test forced it.
- Your fix for one task must not break related tests that currently pass.
- Set escalate=true only if a human decision is genuinely required (ambiguous or
  contradictory requirements, missing credentials/external service, impossible test).
- Be concrete: name functions, files, expected vs actual values.
"""

FAILURE_PATTERNS: list[tuple[str, str]] = [
    ("test_gaming", r"TEST-GAMING DETECTED"),
    ("timeout", r"TIMEOUT after"),
    ("syntax_error", r"SyntaxError|IndentationError"),
    ("missing_module", r"ModuleNotFoundError|ImportError|cannot import name"),
    ("missing_attribute", r"AttributeError|NameError"),
    ("assertion_mismatch", r"AssertionError|assert .* ==|Expected|Received"),
    ("type_error", r"TypeError"),
    ("no_tests", r"no tests ran|collected 0 items"),
]


def classify_failure(output: str) -> str:
    """
    Deterministically classify a test failure from its output.

    Args:
        output (str): Test runner output.

    Returns:
        str: Failure class label.
    """
    for label, pattern in FAILURE_PATTERNS:
        if re.search(pattern, output or ""):
            return label
    return "unknown"


class RecoveryAgent(BaseAgent):
    """
    RecoveryAgent implementation.
    """
    name = "recovery"

    async def execute(self, run_id: str, **kwargs: Any) -> dict[str, Any]:
        """
        Analyse failures, apply targeted fixes or escalate to a human.

        Args:
            run_id (str): The run ID.

        Returns:
            dict[str, Any]: ``{"action", "summary", ...}``.
        """
        run = self.state.get(run_id)
        if run is None:
            raise RuntimeError(f"unknown run_id={run_id}")

        retry_cfg = self.config.get("retry", {}) or {}
        max_loops = int(retry_cfg.get("max_recovery_loops", 3))
        failing = self._failing_tasks(run)

        history = list(run.metrics.get("validation_history", []))
        stagnation = int(retry_cfg.get("stagnation_loops", 2))
        if run.recovery_loops >= stagnation and len(history) > stagnation and \
                max(history[-stagnation:]) <= history[-stagnation - 1]:
            return self._escalate(
                run_id, run, failing,
                reason=f"no progress for {stagnation} recovery loop(s) (passing tests: "
                       f"{' → '.join(map(str, history[-stagnation - 1:]))}) — stopping early to save quota",
                diagnosis="likely contradictory requirements between tasks or a broken test",
            )
        if run.recovery_loops >= max_loops:
            return self._escalate(
                run_id, run, failing,
                reason=f"validation still failing after {run.recovery_loops} recovery loop(s) "
                       f"(retry.max_recovery_loops={max_loops})",
                diagnosis="",
            )

        if not failing:  # nothing a task owns is failing — an LLM call cannot fix it
            return self._escalate(
                run_id, run, failing,
                reason="validation failed but no task owns the failing files "
                       "(see the validator report) — needs a human decision",
                diagnosis="failure outside every task's files",
            )

        ws = Workspace(run_id)
        payload = {
            "acceptance_criteria": (run.specification or {}).get("acceptance_criteria", []),
            "failing_tasks": [self._task_context(t, ws, run, PAYLOAD_CHARS // max(1, len(failing)))
                              for t in failing],
            "blocking_lint": [
                i for i in ((run.test_results or {}).get("lint") or {}).get("issues", []) or []
                if i.get("blocking")
            ][:30],
            "human_guidance": run.human_guidance or None,
            "loop": run.recovery_loops + 1,
            "max_loops": max_loops,
        }
        result = await self.call_groq_json(
            run_id=run_id, system_prompt=SYSTEM_PROMPT,
            user_prompt=(
                "Validation failed. Diagnose and propose targeted fixes.\n\n"
                f"```json\n{json.dumps(payload, indent=1)}\n```"
            ),
        )
        diagnosis = str(result.get("diagnosis", ""))
        if result.get("escalate"):
            return self._escalate(run_id, run, failing,
                                  reason=str(result.get("escalation_reason") or "recovery agent requested human judgment"),
                                  diagnosis=diagnosis)

        fixes = {str(f.get("task_id")): f for f in result.get("fixes", []) or [] if isinstance(f, dict)}
        guidance = ("\nHuman guidance: " + " | ".join(run.human_guidance)) if run.human_guidance else ""
        for t in failing:
            fix = fixes.get(t.id, {})
            target = "test" if fix.get("target") == "test" else "code"
            feedback = str(fix.get("feedback") or f"Make the failing test pass. Failure class: {t.failure_class}.")
            self.state.update_task(
                run_id, t.id,
                recovery_feedback=feedback + guidance,
                coder_done=False,
                designer_done=False,
                rewrite_test=(target == "test"),
            )
            self.log(run_id, f"fix → {t.id} · target={target} · {t.failure_class}", task_id=t.id)

        self.state.update_run(run_id, recovery_loops=run.recovery_loops + 1)
        summary = f"recovery loop {run.recovery_loops}/{max_loops}: {len(failing)} task(s) re-queued · {diagnosis[:120]}"
        self.log(run_id, summary, level="warn")
        return {"action": "retry", "summary": summary, "diagnosis": diagnosis}

    # ------------------------------------------------------------------ helpers
    def _failing_tasks(self, run: Any) -> list[Any]:
        """Tasks with failing tests, plus tasks owning files with blocking lint."""
        failing = [t for t in run.tasks if t.test_status in {"failed", "error"}]
        lint_issues = ((run.test_results or {}).get("lint") or {}).get("issues", []) or []
        integrity = (run.test_results or {}).get("integrity") or []
        bad_files = {i["path"] for i in lint_issues if i.get("blocking")}
        gamed = {i["path"]: i for i in integrity}
        for t in run.tasks:  # code that special-cases test inputs (see core.integrity)
            owned = {p.split(f"{run.id}/", 1)[-1] for p in t.code_file_paths} | set(t.files)
            hits = [gamed[p] for p in owned if p in gamed]
            if hits and t not in failing:
                self.state.update_task(run.id, t.id, last_test_output=(
                    "TEST-GAMING DETECTED — the code special-cases test inputs instead of implementing "
                    "general behaviour: " + "; ".join(f"{h['path']}:{h['line']} {h['detail']}" for h in hits)
                    + ". Re-check every related test's expected values against the specification: if a test's "
                      "expectation is wrong, target 'test'; then the code must be general (no special cases)."))
                self.state.update_task(run.id, t.id, failure_class="test_gaming")
                failing.append(t)
        for t in run.tasks:
            if t in failing:
                continue
            owned = {p.split(f"{run.id}/", 1)[-1] for p in t.code_file_paths}
            if owned & bad_files:
                self.state.update_task(run.id, t.id, last_test_output="Blocking lint errors in: "
                                       + ", ".join(sorted(owned & bad_files)))
                failing.append(t)
        for t in failing:
            self.state.update_task(run.id, t.id, failure_class=classify_failure(t.last_test_output))
        return failing

    @staticmethod
    def _task_context(task: Any, ws: Workspace, run: Any, budget: int) -> dict[str, Any]:
        """Per-task context, sized so all failing tasks together fit the prompt budget."""
        part = max(400, budget // 5)
        code_paths = task.code_file_paths
        code = {ws.project_rel(p): (ws.read(ws.project_rel(p)) or "")[: part // max(1, len(code_paths))]
                for p in code_paths}
        test = ws.read(ws.project_rel(task.test_file_path)) if task.test_file_path else ""
        return {
            "task_id": task.id, "title": task.title, "files": task.files,
            "test_focus": task.test_focus, "failure_class": task.failure_class,
            "test_file": (test or "")[:part], "code_files": code,
            "related_tests": related_tests(ws, run, task, part) or None,
            "test_output": (task.last_test_output or "")[-part:],
            "previous_feedback": (task.recovery_feedback or "")[:400] or None,
        }

    def _escalate(self, run_id: str, run: Any, failing: list[Any], reason: str,
                  diagnosis: str) -> dict[str, Any]:
        hitl = self.config.get("hitl", {}) or {}
        if not hitl.get("escalate_on_exhausted_retries", True):
            self.log(run_id, f"escalation disabled — failing run: {reason}", level="error")
            self.state.update_run(run_id, status=RunStatus.failed)
            return {"action": "fail", "summary": reason}
        self.state.request_approval(
            run_id, kind="escalation", title="Recovery needs a human decision",
            payload={
                "reason": reason,
                "diagnosis": diagnosis,
                "recovery_loops": run.recovery_loops,
                "failing_tasks": [
                    {"id": t.id, "title": t.title, "failure_class": t.failure_class,
                     "output_tail": (t.last_test_output or "")[-1200:]}
                    for t in failing
                ],
                "options": {
                    "retry": "Run more recovery loops using your guidance",
                    "accept": "Accept the current code and finish (failures reported)",
                    "abort": "Stop the run (staged changes discarded)",
                },
            },
        )
        self.state.mark_agent(run_id, self.name, AgentStatus.awaiting)
        self.log(run_id, f"escalated to human · {reason}", level="warn")
        return {"mode": "awaiting_input", "action": "escalate", "summary": "escalated to human"}
