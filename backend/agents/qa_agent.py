"""
QA Agent — TDD-first failing test generator (FR-11).

For every task produced by the Planner, this agent asks the LLM to write a
test file that imports the (yet-to-exist) modules in ``task.files`` and
asserts ``task.test_focus``.

**Red-phase verification.** Immediately after writing a test — before any
production code exists for the task — the test is executed:

* fails / errors on import  -> ``red_phase = failing_as_expected``  (valid TDD)
* passes                    -> ``unexpected_pass`` — the test asserts nothing
  real; it is regenerated once with a stricter instruction
* collects no tests         -> ``invalid``

Test files always land at ``tests/test_<task>.py`` (or ``tests/<task>.test.js``)
inside the sandbox — the LLM never chooses the path.
"""

from __future__ import annotations

import json
import re
from typing import Any

from core.guardrails import is_frontend_path
from core.state_manager import TaskStatus
from core.test_runner import run_test_file
from core.workspace import Workspace

from .backend_coder_agent import related_tests
from .base_agent import BaseAgent

SYSTEM_PROMPT = """You are the QA Agent in an autonomous TDD-first AI software-generation pipeline.

You receive ONE task from the planner plus the project architecture context.
Your job: write a test file that tests the task's behaviour BEFORE any implementation exists.

LANGUAGE:
- Python target files (.py) -> a `pytest` test file.
- Javascript/React target files (.js, .jsx) -> a `Jest` test file (React Testing Library if UI).

Required JSON shape — return ONLY this object:
{
  "language": "python | javascript",
  "code": "<complete test file content. MUST NOT BE EMPTY>",
  "rationale": "<1 sentence describing what's being verified>"
}

Rules for `code`:
- Real, complete, importable code. Import from the module paths listed in task.files
  (e.g. file `app/models.py` -> `from app.models import ...`). The project root is on sys.path.
- 2-4 test cases thoroughly covering `test_focus`, including at least one edge case.
- Assert concrete behaviour (return values, status codes, raised errors). A test that
  would pass without the implementation is WORTHLESS.
- Compute every expected value step by step and write the arithmetic in a comment
  (e.g. `# 2000 - 800 - 150 = 1050`). A wrong expected value forces broken code.
- Mock every external dependency (network, third-party APIs, databases) — tests must
  never make real network calls.
- NEVER monkeypatch attributes of built-in / C types (datetime.datetime.now, time.time on
  the class, str, dict …) — that raises TypeError. Patch the name where the module under
  test imports it (e.g. `monkeypatch.setattr("app.ledger.datetime", FakeDatetime)`), or
  avoid time-dependent assertions.
- Test BEHAVIOUR of code only — never assert on README, LICENSE or packaging files.
- `existing_tests` are other tasks' tests for the same modules: your test MUST be
  consistent with them (same function names, signatures, return types, error types)
  and must not contradict them or the acceptance criteria.
- If feedback about a previous version of this test is provided, fix those problems.
- NEVER output anything outside the JSON object.
"""

STRICTER_HINT = (
    "Your previous test PASSED before any implementation existed, so it verifies nothing. "
    "Rewrite it so it imports the real module under test and asserts concrete behaviour "
    "that only a correct implementation satisfies."
)

CONFTEST = '''"""Root conftest — puts the project root on sys.path for test imports."""
'''


def _slugify(s: str) -> str:
    """Convert a string into a safe slug for filenames."""
    s = re.sub(r"[^a-zA-Z0-9_]+", "_", s)
    return s.strip("_") or "task"


def _is_js_task(task: Any, language: str | None = None) -> bool:
    if language and language.lower().startswith(("js", "javascript", "typescript", "react")):
        return True
    files = task.files or []
    return bool(files) and all(is_frontend_path(f) for f in files)


def _test_rel_path(task: Any, js: bool) -> str:
    slug = _slugify(task.id or task.title)
    return f"tests/{slug}.test.js" if js else f"tests/test_{slug}.py"


def _arch_summary(arch: dict[str, Any]) -> dict[str, Any]:
    """Trim architecture to just what QA needs (keeps prompt small)."""
    return {
        "modules": arch.get("modules", []),
        "apis": arch.get("apis", []),
        "db_schema": arch.get("db_schema", []),
    }


class QAAgent(BaseAgent):
    """
    QAAgent implementation.
    """
    name = "qa"

    async def execute(self, run_id: str, **kwargs: Any) -> dict[str, Any]:  # noqa: ARG002
        """
        Generate failing tests for every task that lacks one (or needs a rewrite).

        Args:
            run_id (str): The run ID.

        Returns:
            dict[str, Any]: Summary + counts.
        """
        run = self.state.get(run_id)
        if run is None:
            raise RuntimeError(f"unknown run_id={run_id}")
        if not run.tasks:
            raise RuntimeError("qa agent requires planner tasks")
        arch = run.architecture or {}
        ws = Workspace(run_id)
        self.state.update_run(run_id, output_dir=str(ws.root))
        if not (ws.root / "conftest.py").exists():
            ws.write_direct("conftest.py", CONFTEST)
        if not (ws.root / "pytest.ini").exists():
            # stops pytest from inheriting the framework's own backend/pytest.ini
            ws.write_direct("pytest.ini", "[pytest]\ntestpaths = tests\n")

        written = 0
        for task in run.tasks:
            existing = ws.read(ws.project_rel(task.test_file_path)) if task.test_file_path else None
            if existing and not task.rewrite_test:
                continue
            await self._write_test_for_task(run_id, run, task, arch, ws, prior=existing)
            written += 1

        run = self.state.get(run_id)
        red_ok = sum(1 for t in run.tasks if t.red_phase == "failing_as_expected")
        checked = sum(1 for t in run.tasks if t.red_phase)
        summary = f"qa: {written} test file(s) written · red phase verified {red_ok}/{checked}"
        self.log(run_id, summary, level="success")
        return {"summary": summary, "files_written": written}

    # ---------------- helpers ----------------
    async def _generate(self, run_id: str, run: Any, task: Any, arch: dict[str, Any], ws: Workspace,
                        feedback: str | None, prior: str | None) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "acceptance_criteria": (run.specification or {}).get("acceptance_criteria", []),
            "existing_tests": related_tests(ws, run, task, 3000) or None,
            "task": {
                "id": task.id, "title": task.title, "detail": task.detail,
                "files": task.files, "test_focus": task.test_focus,
                "depends_on": task.depends_on,
            },
            "architecture": _arch_summary(arch),
            "coding_standards": self.coding_standards(),
        }
        if feedback:
            payload["feedback_on_previous_test"] = feedback
        if prior:
            payload["previous_test"] = prior[:3000]
        return await self.call_groq_json(
            run_id=run_id,
            system_prompt=SYSTEM_PROMPT,
            user_prompt=(
                "Write the failing test file for this task.\n\n"
                f"```json\n{json.dumps(payload, indent=2)}\n```"
            ),
        )

    async def _write_test_for_task(self, run_id: str, run: Any, task: Any, arch: dict[str, Any],
                                   ws: Workspace, prior: str | None) -> None:
        feedback = task.recovery_feedback if task.rewrite_test else None
        validation = self.config.get("validation", {}) or {}
        attempts = 2 if validation.get("regenerate_green_tests", True) else 1

        for attempt in range(attempts):
            result = await self._generate(run_id, run, task, arch, ws, feedback, prior)
            code = str(result.get("code", "")).strip()
            if not code:
                raise RuntimeError(f"qa: empty code for task {task.id}")
            rel = _test_rel_path(task, _is_js_task(task, result.get("language")))
            violations = [v for v in self.guardrails.check_file(rel, code, agent=self.name)]
            if violations:
                for v in violations:
                    self.state.add_guardrail_event(run_id, v)
                raise RuntimeError(f"qa: test for {task.id} blocked by guardrail {violations[0]['rule']}")
            for flag in self.guardrails.scan_test(rel, code):
                self.state.add_guardrail_event(run_id, {**flag, "agent": self.name})

            stored = ws.write_direct(rel, code + "\n")
            self.state.set_task_test_file(run_id, task.id, stored)
            self.state.bump_metric(run_id, "files_written")
            self.log(run_id, f"test written · {rel} · {len(code.splitlines())} lines",
                     task_id=task.id, rationale=str(result.get("rationale", ""))[:120])

            red = self._verify_red(run_id, task, ws, rel)
            if red != "unexpected_pass" or attempt == attempts - 1:
                break
            feedback, prior = STRICTER_HINT, code
            self.log(run_id, f"test for {task.id} passed with no implementation — regenerating",
                     level="warn")

        self.state.update_task(run_id, task.id, rewrite_test=False)
        self.state.mark_task(run_id, task.id, TaskStatus.in_progress)

    def _verify_red(self, run_id: str, task: Any, ws: Workspace, rel: str) -> str | None:
        """Run the fresh test before implementation exists (TDD red phase)."""
        validation = self.config.get("validation", {}) or {}
        if not validation.get("verify_red_phase", True):
            return None
        if task.code_file_paths:  # code already exists (test rewrite during recovery)
            return None
        timeout = int(validation.get("test_timeout_seconds", 120))
        result = run_test_file(ws.root, rel, timeout)
        self.state.bump_metric(run_id, "test_runs")
        if result.status == "skipped":
            red = None
        elif result.status == "passed":
            red = "unexpected_pass"
        elif result.extra.get("no_tests"):
            red = "invalid"
        else:
            red = "failing_as_expected"
        self.state.update_task(run_id, task.id, red_phase=red)
        level = "success" if red == "failing_as_expected" else "warn"
        self.log(run_id, f"red phase · {task.id} · {red or 'not run'} ({result.runner})",
                 level=level, task_id=task.id)
        return red
