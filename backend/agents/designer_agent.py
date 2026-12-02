"""
Designer Agent — generates UI layouts, styles, and frontend components.

Only tasks whose target files include frontend code (.js/.jsx/.ts/.tsx/
.html/.css) reach the LLM; backend-only tasks are skipped without an API
call. Like the Coder, all output is **staged** for the ``code_review``
gate (FR-09) and passes through the guardrails.
"""

from __future__ import annotations

import json
from typing import Any

from core.guardrails import is_frontend_path
from core.workspace import Workspace, stage_generated_files

from .backend_coder_agent import MAX_FILES_CHARS, build_feedback, cap_total, current_files_for
from .base_agent import BaseAgent

SYSTEM_PROMPT = """You are the Designer Agent in an AI software-generation pipeline.

You receive ONE task with:
- task.title, task.detail
- task.files: target file paths for UI/Frontend components
- failing_test: the test the UI must satisfy (if any)
- current_files: current content of those files
- feedback: why the previous attempt failed (if any)
- architecture_modules / apis: what the UI talks to
- coding_standards: rules you must follow

Your job: write the frontend implementation (React components, HTML, CSS)
that satisfies the design requirements and the failing test. Visually clean, modern UI.

Required JSON shape — return ONLY this object:
{
  "files": [
    {"path": "<relative path matching a task.files entry>", "content": "<COMPLETE file content>"}
  ],
  "rationale": "<1 sentence describing the design choices>"
}

RULES:
- Modern, idiomatic React functional components; vanilla CSS or Tailwind.
- Only write frontend files (js/jsx/ts/tsx/html/css). Never write tests or backend code.
- Each file MUST be COMPLETE — no placeholders like `... # TODO`.
- NEVER output anything outside the JSON object.
"""


class DesignerAgent(BaseAgent):
    """
    DesignerAgent implementation.
    """
    name = "designer"

    async def execute(self, run_id: str, **kwargs: Any) -> dict[str, Any]:  # noqa: ARG002
        """
        Stage frontend files for tasks that target UI code.

        Args:
            run_id (str): The run ID.

        Returns:
            dict[str, Any]: Summary with number of staged files.
        """
        run = self.state.get(run_id)
        if run is None:
            raise RuntimeError(f"unknown run_id={run_id}")
        if not run.tasks:
            raise RuntimeError("designer requires planner tasks")
        arch = run.architecture or {}
        ws = Workspace(run_id)

        staged_total = 0
        worked = 0
        for task in run.tasks:
            if task.designer_done:
                continue
            if any(is_frontend_path(f) for f in task.files):
                staged_total += len(await self._design_for_task(run_id, task, arch, ws))
                worked += 1
            self.state.update_task(run_id, task.id, designer_done=True)

        summary = f"designer: staged {staged_total} file(s) for {worked} UI task(s)"
        self.log(run_id, summary, level="success")
        return {"summary": summary, "files_staged": staged_total}

    async def _design_for_task(self, run_id: str, task: Any, arch: dict[str, Any],
                               ws: Workspace) -> list[dict[str, Any]]:
        test_content = ws.read(ws.project_rel(task.test_file_path)) if task.test_file_path else ""
        payload = {
            "task": {"id": task.id, "title": task.title, "detail": task.detail,
                     "files": [f for f in task.files if is_frontend_path(f)]},
            "failing_test": (test_content or "")[:3500],
            "current_files": cap_total(current_files_for(ws, task), MAX_FILES_CHARS),
            "architecture_modules": arch.get("modules", []),
            "apis": arch.get("apis", []),
            "coding_standards": self.coding_standards(),
            "feedback": build_feedback(task) or None,
        }
        result = await self.call_groq_json(
            run_id=run_id,
            system_prompt=SYSTEM_PROMPT,
            user_prompt=(
                "Implement the UI/frontend code for this task.\n\n"
                f"```json\n{json.dumps(payload, indent=2)}\n```"
            ),
        )
        files = result.get("files") or []
        if not isinstance(files, list):
            raise RuntimeError(f"designer: invalid files payload for task {task.id}")
        files = [f for f in files if isinstance(f, dict) and is_frontend_path(str(f.get("path", "")))]
        staged = stage_generated_files(
            state=self.state, guardrails=self.guardrails, workspace=ws, run_id=run_id,
            agent=self.name, task_id=task.id, files=files, log=self.log,
        )
        self.log(run_id, f"task {task.id} · {len(staged)} UI file(s) staged",
                 task_id=task.id, rationale=str(result.get("rationale", ""))[:120])
        return staged
