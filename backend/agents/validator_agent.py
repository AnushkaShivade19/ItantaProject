"""
Validator Agent — deterministic verification (FR-12).

After code is applied, this agent:

1. runs **each task's test file** separately (pytest / jest) with a timeout
   and records per-task status, pass / fail counts and output;
2. runs **ruff** (lint) — syntax errors / undefined names are blocking;
3. runs **mypy** (type check) — advisory unless
   ``guardrails.require_type_hints`` is true;
4. optionally asks an LLM for an *advisory* review (``validation.llm_review``).

Any test failure or blocking lint issue makes ``test_results.passed`` false,
which the orchestrator treats as a blocking event that routes to Recovery.
"""

from __future__ import annotations

import json
from typing import Any

from core.integrity import detect_test_special_casing
from core.state_manager import TaskStatus
from core.test_runner import run_mypy, run_ruff, run_test_file, skip_type_check
from core.workspace import Workspace

from .base_agent import BaseAgent

REVIEW_PROMPT = """You are a strict senior code reviewer. Given a task and its generated
files, list concrete correctness or security problems. Return ONLY:
{"issues": ["<specific issue>", ...]}"""


class ValidatorAgent(BaseAgent):
    """
    ValidatorAgent implementation.
    """
    name = "validator"

    async def execute(self, run_id: str, **kwargs: Any) -> dict[str, Any]:  # noqa: ARG002
        """
        Run tests, lint and type checks; store structured results.

        Args:
            run_id (str): The run ID.

        Returns:
            dict[str, Any]: Summary and ``passed`` flag.
        """
        run = self.state.get(run_id)
        if run is None:
            raise RuntimeError(f"unknown run_id={run_id}")
        ws = Workspace(run_id)
        vcfg = self.config.get("validation", {}) or {}
        timeout = int(vcfg.get("test_timeout_seconds", 120))

        per_task: list[dict[str, Any]] = []
        sections: list[str] = []
        tests_failed_any = False
        for task in run.tasks:
            if not task.test_file_path:
                self.state.update_task(run_id, task.id, test_status="skipped")
                self.state.mark_task(run_id, task.id, TaskStatus.skipped)
                continue
            rel = ws.project_rel(task.test_file_path)
            res = run_test_file(ws.root, rel, timeout)
            self.state.bump_metric(run_id, "test_runs")
            self.state.update_task(
                run_id, task.id, test_status=res.status, tests_passed=res.passed,
                tests_failed=res.failed + res.errors, last_test_output=res.output[-4000:],
            )
            status_map = {"passed": TaskStatus.passed, "skipped": TaskStatus.skipped}
            self.state.mark_task(run_id, task.id, status_map.get(res.status, TaskStatus.failed))
            if res.status in {"failed", "error"}:
                tests_failed_any = True
            per_task.append({
                "task_id": task.id, "title": task.title, "test_file": rel,
                "status": res.status, "passed": res.passed,
                "failed": res.failed + res.errors, "runner": res.runner,
                "duration_s": res.duration_s,
            })
            sections.append(f"=== {res.runner or 'tests'} · {rel} · {res.status} ===\n{res.output}")
            self.log(run_id, f"{task.id} tests {res.status} ({res.passed} passed, "
                             f"{res.failed + res.errors} failed)",
                     level="success" if res.status == "passed" else "error", task_id=task.id)

        lint: dict[str, Any] = {}
        if vcfg.get("run_lint", True):
            lint = run_ruff(ws.root, timeout, list(vcfg.get("lint_blocking_codes", ["E9", "F63", "F7", "F82"])))
            self.log(run_id, f"lint · {lint.get('blocking', 0)} blocking · {lint.get('advisory', 0)} advisory")
            if lint.get("issues"):
                sections.append("=== ruff ===\n" + "\n".join(
                    f"{'BLOCKING ' if i['blocking'] else ''}{i['path']}:{i['line']} {i['code']} {i['message']}"
                    for i in lint["issues"][:60]))

        types: dict[str, Any] = {}
        if vcfg.get("run_type_check", True) and not skip_type_check():
            types = run_mypy(ws.root, timeout)
            self.log(run_id, f"type check · {types.get('errors', 0)} error(s)")
            if types.get("errors"):
                sections.append("=== mypy ===\n" + types.get("output", ""))
        elif vcfg.get("run_type_check", True):
            self.log(run_id, "type check skipped · low-memory host")
        types_blocking = bool(self.guardrails.require_type_hints and types.get("errors"))

        integrity: list[dict[str, Any]] = []
        if vcfg.get("detect_test_special_casing", True):
            integrity = detect_test_special_casing(ws, run)
            for issue in integrity:
                self.log(run_id, f"integrity · {issue['path']}:{issue['line']} · {issue['detail']}", level="error")
            if integrity:
                sections.append("=== test integrity ===\n" + "\n".join(
                    f"BLOCKING {i['path']}:{i['line']} {i['detail']}" for i in integrity))

        issues: list[str] = []
        if vcfg.get("llm_review", False):
            issues = await self._llm_review(run_id, run, ws)

        tests_total = sum(p["passed"] + p["failed"] for p in per_task)
        tests_passed = sum(p["passed"] for p in per_task)
        # progress history across recovery loops (used for early stagnation escalation)
        run.metrics["validation_history"] = list(run.metrics.get("validation_history", [])) + [tests_passed]
        self.state.update_run(run_id, metrics=run.metrics)
        lint_blocking = int(lint.get("blocking", 0))
        passed = (not tests_failed_any) and lint_blocking == 0 and not types_blocking and not integrity
        results = {
            "passed": passed,
            "tests_passed": tests_passed,
            "tests_failed": tests_total - tests_passed,
            "tests_total": tests_total,
            "pass_rate": round(100.0 * tests_passed / tests_total, 1) if tests_total else 0.0,
            "per_task": per_task,
            "lint": {k: lint.get(k) for k in ("available", "blocking", "advisory", "issues")} if lint else {},
            "type_check": {k: types.get(k) for k in ("available", "errors")} if types else {},
            "advisory_issues": issues,
            "integrity": integrity,
            "iteration": run.recovery_loops,
            "output": "\n\n".join(sections) or "No tests found.",
        }
        self.state.set_test_results(run_id, results)

        summary = (
            f"validation {'passed' if passed else 'failed'} · tests {tests_passed}/{tests_total}"
            f" · lint blocking {lint_blocking}"
        )
        self.log(run_id, summary, level="success" if passed else "error")
        return {"summary": summary, "passed": passed}

    async def _llm_review(self, run_id: str, run: Any, ws: Workspace) -> list[str]:
        issues: list[str] = []
        for task in run.tasks:
            files = {ws.project_rel(p): (ws.read(ws.project_rel(p)) or "")[:3000]
                     for p in task.code_file_paths}
            if not files:
                continue
            result = await self.call_groq_json(
                run_id=run_id, system_prompt=REVIEW_PROMPT,
                user_prompt=json.dumps({"task": task.title, "files": files})[:12000],
            )
            issues += [f"[{task.id}] {i}" for i in result.get("issues", []) if i]
        return issues
