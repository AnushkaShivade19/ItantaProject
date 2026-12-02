"""
Backend Coder Agent — TDD "green" implementation generator (FR-08).

For every task that still needs code (``coder_done == False``), the LLM
receives:

* the structured specification (summary, constraints, acceptance criteria),
* the failing test it must satisfy,
* the **current project state** — file list + current content of the
  task's target files (including anything the Designer staged),
* recovery feedback / reviewer feedback / last test output when retrying,
* the project's coding standards from ``config.yaml``.

Output files are **staged**, never written directly (FR-09); the
``code_review`` gate applies them. Guardrails block writes to tests,
forbidden paths, oversized files and disallowed languages.
"""

from __future__ import annotations

import json
from typing import Any

from core.workspace import Workspace, stage_generated_files

from .base_agent import BaseAgent

SYSTEM_PROMPT = """You are the Backend Coder Agent in a TDD-first AI software-generation pipeline.

You receive ONE task with:
- task.title, task.detail, task.test_focus
- task.files: target file paths you must create or modify
- failing_test: the test (pytest or jest) that MUST pass once you're done
- related_tests: OTHER tasks' tests on the same modules — they MUST keep passing too.
  Your code has to satisfy failing_test AND every related test at the same time.
- current_files: current content of the target files (may be empty / partial)
- project_files: every file that already exists in the project
- feedback: why the previous attempt failed (if any) — fix exactly that
- coding_standards: rules you must follow

Required JSON shape — return ONLY this object:
{
  "files": [
    {"path": "<relative path>", "content": "<COMPLETE file content>"}
  ],
  "rationale": "<1 sentence describing what was implemented>"
}

RULES:
- HONOR the import paths used by `failing_test` exactly.
- NEVER create or edit test files (tests/, test_*.py, *.test.js) — tests are the spec.
- NEVER special-case specific test inputs or hard-code expected outputs (e.g.
  `if description == "Groceries": amount = -50`). Implement the GENERAL behaviour from
  the specification. If a test's expected value looks wrong, still write correct general
  code and say so in `rationale` — the recovery agent will fix the test. Special-casing
  is detected automatically and fails validation.
- Include `__init__.py` files needed for Python packages.
- When modifying an existing file, return its FULL new content and keep
  unrelated existing behaviour intact.
- Each file MUST be COMPLETE — no placeholders like `... # TODO`.
- Prefer simplicity over cleverness. No premature abstractions.
- NEVER output anything outside the JSON object.
"""

MAX_CONTEXT_CHARS = 3500   # per-section caps keep prompt + answer inside 8k tokens/minute
MAX_FILES_CHARS = 3500
MAX_RELATED_CHARS = 2500


def cap_total(files: dict[str, str], total: int) -> dict[str, str]:
    """Keep a dict of file contents under a total character budget."""
    out: dict[str, str] = {}
    left = total
    for path, content in files.items():
        if left <= 200:
            out[path] = "…(omitted to fit the token budget)"
            continue
        out[path] = content[:left]
        left -= len(out[path])
    return out


def build_feedback(task: Any) -> str:
    """Combine recovery + review feedback and the last failing output."""
    parts = []
    if task.review_feedback:
        parts.append(f"Human reviewer: {task.review_feedback}")
    if task.recovery_feedback:
        parts.append(f"Recovery agent: {task.recovery_feedback}")
    if task.last_test_output and task.test_status in {"failed", "error"}:
        parts.append(f"Last test output (tail):\n{task.last_test_output[-2500:]}")
    return "\n\n".join(parts)


def _module_names(rel: str) -> set[str]:
    """``app/ledger.py`` → {"app.ledger", "app"} (names a test would import)."""
    rel = rel.replace("\\", "/")
    if not rel.endswith(".py"):
        return set()
    dotted = rel[:-3].replace("/", ".").removesuffix(".__init__")
    parts = dotted.split(".")
    return {".".join(parts[:i]) for i in range(1, len(parts) + 1)} - {""}


def related_tests(ws: Workspace, run: Any, task: Any, max_chars: int = 6000) -> dict[str, str]:
    """
    Tests of OTHER tasks that exercise the same files as ``task``.

    The previous live run oscillated (26 → 26 → 25 → 23 passing) because each
    fix only saw its own test: making one task pass broke another task's test
    on the same module. Code generation and recovery now get every test that
    touches the same files, so a fix must satisfy all of them.
    """
    targets = set(task.files) | {ws.project_rel(p) for p in task.code_file_paths}
    module_names = {m for f in targets for m in _module_names(f) if "." in m or len(targets) == 1}
    out: dict[str, str] = {}
    budget = max_chars
    for other in run.tasks:
        if other.id == task.id or not other.test_file_path:
            continue
        rel = ws.project_rel(other.test_file_path)
        content = ws.read(rel) or ""
        shares_file = bool(targets & (set(other.files) | {ws.project_rel(p) for p in other.code_file_paths}))
        imports_module = any(f"from {m} import" in content or f"import {m}" in content for m in module_names)
        if (shares_file or imports_module) and content and budget > 0:
            out[rel] = content[:budget]
            budget -= len(out[rel])
    return out


def current_files_for(ws: Workspace, task: Any) -> dict[str, str]:
    """Current content (staged overlay) of the task's target files."""
    out: dict[str, str] = {}
    paths = list(task.files) + [ws.project_rel(p) for p in task.code_file_paths]
    for rel in dict.fromkeys(paths):
        content = ws.read(rel)
        if content is not None:
            out[rel] = content[:MAX_CONTEXT_CHARS]
    return out


class BackendCoderAgent(BaseAgent):
    """
    BackendCoderAgent implementation.
    """
    name = "backend_coder"

    async def execute(self, run_id: str, **kwargs: Any) -> dict[str, Any]:  # noqa: ARG002
        """
        Generate (and stage) implementation code for pending tasks.

        Args:
            run_id (str): The run ID.

        Returns:
            dict[str, Any]: Summary with number of staged files.
        """
        run = self.state.get(run_id)
        if run is None:
            raise RuntimeError(f"unknown run_id={run_id}")
        if not run.tasks:
            raise RuntimeError("backend_coder requires planner tasks")
        arch = run.architecture or {}
        ws = Workspace(run_id)

        staged_total = 0
        worked = 0
        for task in run.tasks:
            if task.coder_done:
                continue
            staged = await self._code_for_task(run_id, run, task, arch, ws)
            staged_total += len(staged)
            worked += 1
            self.state.update_task(run_id, task.id, coder_done=True,
                                   fix_attempts=task.fix_attempts + (1 if task.recovery_feedback else 0))

        summary = f"backend_coder: staged {staged_total} file(s) for {worked} task(s)"
        self.log(run_id, summary, level="success")
        return {"summary": summary, "files_staged": staged_total}

    async def _code_for_task(self, run_id: str, run: Any, task: Any,
                             arch: dict[str, Any], ws: Workspace) -> list[dict[str, Any]]:
        test_content = ws.read(ws.project_rel(task.test_file_path)) if task.test_file_path else ""
        payload = {
            "specification": self.spec_context(run),
            "task": {
                "id": task.id, "title": task.title, "detail": task.detail,
                "files": task.files, "test_focus": task.test_focus,
            },
            "failing_test": (test_content or "")[:MAX_CONTEXT_CHARS],
            "related_tests": related_tests(ws, run, task, MAX_RELATED_CHARS) or None,
            "current_files": cap_total(current_files_for(ws, task), MAX_FILES_CHARS),
            "project_files": ws.list_files()[:60],
            "architecture": {
                "modules": arch.get("modules", []),
                "apis": arch.get("apis", [])[:12],
                "db_schema": arch.get("db_schema", [])[:6],
            },
            "coding_standards": self.coding_standards(),
            "feedback": build_feedback(task) or None,
            "human_guidance": run.human_guidance or None,
        }
        result = await self.call_groq_json(
            run_id=run_id,
            system_prompt=SYSTEM_PROMPT,
            user_prompt=(
                "Implement the code that makes the failing tests pass.\n\n"
                f"```json\n{json.dumps(payload, indent=2)}\n```"
            ),
        )
        files = result.get("files") or []
        if not isinstance(files, list):
            raise RuntimeError(f"backend_coder: invalid files payload for task {task.id}")
        staged = stage_generated_files(
            state=self.state, guardrails=self.guardrails, workspace=ws, run_id=run_id,
            agent=self.name, task_id=task.id, files=files, log=self.log,
        )
        self._stage_package_inits(run_id, task, ws, staged)
        self.log(run_id, f"task {task.id} · {len(staged)} file(s) staged",
                 task_id=task.id, rationale=str(result.get("rationale", ""))[:120])
        return staged

    def _stage_package_inits(self, run_id: str, task: Any, ws: Workspace,
                             staged: list[dict[str, Any]]) -> None:
        """Stage empty ``__init__.py`` for new Python package directories."""
        inits: list[dict[str, str]] = []
        for change in staged:
            parts = change["path"].split("/")[:-1]
            if not change["path"].endswith(".py") or not parts or parts[0] == "tests":
                continue
            for i in range(1, len(parts) + 1):
                rel = "/".join(parts[:i]) + "/__init__.py"
                if ws.read(rel) is None and rel not in {f["path"] for f in inits}:
                    inits.append({"path": rel, "content": '"""Package marker."""\n'})
        if inits:
            stage_generated_files(state=self.state, guardrails=self.guardrails, workspace=ws,
                                  run_id=run_id, agent=self.name, task_id=task.id,
                                  files=inits, log=self.log)
