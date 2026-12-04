"""
Planner Agent — turns specification + architecture into atomic, testable tasks.

Each task is a small unit a coder can complete in 1-3 functions plus tests,
with the plan metadata the brief requires (Section 8.1):

* ``risk_level``            — low | medium | high
* ``estimated_file_scope``  — number of files the task touches
* ``checkpoint``            — True when a human must approve this task's code

Tasks are validated (unique ids, known dependencies, guardrail task limit)
and topologically sorted so dependencies are always implemented first.
If a human rejected a previous plan, their feedback is fed back in.
"""

from __future__ import annotations

import json
from typing import Any

from core.artifacts import write_plan

from .base_agent import BaseAgent

SYSTEM_PROMPT = """You are the Planner Agent in an autonomous AI software-generation pipeline.

Given a project specification + system architecture, break the project into
ATOMIC, TESTABLE tasks. Each task must:
- Be small (~1-3 functions, ~30-100 LOC).
- Have ONE clear responsibility and produce an independently testable unit.
- Reference specific files it will create or modify.
- Specify a test_focus — exactly what behaviour the QA agent should verify.
- Declare dependencies on prior task ids.
- Be implementable BEFORE its dependents (topological order).

Required JSON shape — return ONLY this object:
{
  "tasks": [
    {
      "id": "t-001",
      "title": "<short imperative>",
      "detail": "<2-4 sentences of what to build>",
      "depends_on": [],
      "files": ["app/main.py", "app/routers/links.py"],
      "test_focus": "<single sentence: which behaviour to assert>",
      "risk_level": "low | medium | high",
      "checkpoint": false
    }
  ]
}

Rules:
- {min_tasks} to {max_tasks} tasks total. Cover ALL features and acceptance_criteria in the spec.
  Prefer FEWER, meaningful tasks — each one costs LLM calls.
- Every task must produce BEHAVIOUR that a unit test can verify. NEVER create tasks
  for README, LICENSE, pyproject/setup files, requirements.txt, Dockerfile, CI or
  docs — the Release stage generates packaging automatically.
- Tasks that modify the SAME file must not contradict each other: state precisely
  which behaviour each task owns (e.g. whether a getter returns a copy).
- ids are t-001, t-002, ... NO duplicates.
- Use depends_on to model real dependencies (e.g. routes depend on models).
- Files must match the architecture's folder_structure. Never list test files
  (the QA agent owns tests/).
- risk_level: high for auth/security, payments, data deletion, concurrency,
  external integrations; medium for business rules; low for simple CRUD/glue.
- checkpoint: true for high-risk tasks a human should review before code lands.
- If the spec asks for a UI, web page or frontend, include at least one task whose
  files are the UI files named in the spec or architecture (.html / .css / .js),
  e.g. static/index.html — the Designer agent writes those. Its test_focus should
  check something a server-side test can see (e.g. GET / returns the page).
- Test_focus is mandatory — never blank.
- NEVER output anything outside the JSON object.
"""

RISK_LEVELS = {"low", "medium", "high"}

# Files the Release stage generates — tasks touching ONLY these are dropped.
BOILERPLATE_NAMES = {
    "readme", "readme.md", "license", "license.md", "license.txt", "pyproject.toml", "setup.py",
    "setup.cfg", "requirements.txt", "dockerfile", "docker-compose.yml", ".gitignore", "makefile",
    "changelog.md", "manifest.in",
}


def is_boilerplate_task(task: dict[str, Any]) -> bool:
    """True when every target file is packaging / docs boilerplate."""
    files = [f.replace("\\", "/").rsplit("/", 1)[-1].lower() for f in task.get("files", [])]
    return bool(files) and all(f in BOILERPLATE_NAMES or f.endswith(".md") for f in files)


def _shape_payload(spec: dict[str, Any], arch: dict[str, Any], feedback: list[str]) -> str:
    """
    Format the specification, architecture and human feedback for the prompt.

    Args:
        spec (dict[str, Any]): The project specification.
        arch (dict[str, Any]): The project architecture.
        feedback (list[str]): Feedback from rejected plans.

    Returns:
        str: A JSON-formatted string of the combined payload.
    """
    safe_spec = {k: v for k, v in spec.items() if k not in {"clarifications", "mode", "pending_questions"}}
    payload: dict[str, Any] = {"specification": safe_spec, "architecture": arch}
    if feedback:
        payload["human_feedback_on_previous_plan"] = feedback
    return json.dumps(payload, indent=2)


def _topo_sort(tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """
    Order tasks so every dependency precedes its dependents (Kahn's algorithm).
    Unknown dependency ids are dropped; cycles fall back to original order.
    """
    ids = [t["id"] for t in tasks]
    known = set(ids)
    for t in tasks:
        t["depends_on"] = [d for d in t["depends_on"] if d in known and d != t["id"]]
    by_id = {t["id"]: t for t in tasks}
    indeg = {i: len(by_id[i]["depends_on"]) for i in ids}
    ready = [i for i in ids if indeg[i] == 0]
    ordered: list[str] = []
    while ready:
        cur = ready.pop(0)
        ordered.append(cur)
        for i in ids:
            if cur in by_id[i]["depends_on"]:
                indeg[i] -= 1
                if indeg[i] == 0:
                    ready.append(i)
    if len(ordered) != len(ids):  # cycle — keep remaining in original order
        ordered += [i for i in ids if i not in ordered]
    return [by_id[i] for i in ordered]


def _normalise(raw_tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Coerce LLM output into well-formed task dicts with unique ids."""
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for n, raw in enumerate(raw_tasks, start=1):
        if not isinstance(raw, dict):
            continue
        tid = str(raw.get("id") or _next_task_id(n)).strip()
        if tid in seen:
            tid = _next_task_id(n)
        seen.add(tid)
        files = [str(f) for f in (raw.get("files") or []) if f]
        risk = str(raw.get("risk_level", "low")).lower()
        risk = risk if risk in RISK_LEVELS else "medium"
        out.append({
            "id": tid,
            "title": str(raw.get("title", "untitled task")),
            "detail": str(raw.get("detail", "")),
            "depends_on": [str(d) for d in (raw.get("depends_on") or [])],
            "files": files,
            "test_focus": str(raw.get("test_focus", "") or raw.get("title", "")),
            "risk_level": risk,
            "estimated_file_scope": max(1, len(files)),
            "checkpoint": bool(raw.get("checkpoint", False)) or risk == "high",
        })
    return out


class PlannerAgent(BaseAgent):
    """
    PlannerAgent implementation.
    """
    name = "planner"

    async def execute(self, run_id: str, **kwargs: Any) -> dict[str, Any]:  # noqa: ARG002
        """
        Execute the Planner agent to break the project into tasks.

        Args:
            run_id (str): The run ID.
            **kwargs: Additional parameters (unused).

        Returns:
            dict[str, Any]: A dictionary containing a summary and the task count.
        """
        run = self.state.get(run_id)
        if run is None:
            raise RuntimeError(f"unknown run_id={run_id}")
        spec = run.specification or {}
        arch = run.architecture or {}
        if not spec or not arch:
            raise RuntimeError("planner requires both specification and architecture")
        if run.tasks:  # retry after a partial failure — start clean
            self.state.clear_tasks(run_id)

        user_prompt = (
            "Break this project into atomic testable tasks:\n\n"
            f"```json\n{_shape_payload(spec, arch, run.plan_feedback)}\n```"
        )
        pcfg = self.config.get("planning", {}) or {}
        system_prompt = SYSTEM_PROMPT.replace("{min_tasks}", str(pcfg.get("min_tasks", 3))).replace(
            "{max_tasks}", str(pcfg.get("max_tasks", 8)))
        result = await self.call_groq_json(
            run_id=run_id,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
        )
        raw_tasks = result.get("tasks") or []
        if not isinstance(raw_tasks, list) or not raw_tasks:
            raise RuntimeError("planner returned no tasks")

        tasks = _normalise(raw_tasks)
        dropped = [t["id"] for t in tasks if is_boilerplate_task(t)]
        if dropped and len(dropped) < len(tasks):
            tasks = [t for t in tasks if not is_boilerplate_task(t)]
            self.log(run_id, f"dropped boilerplate task(s) {', '.join(dropped)} — Release generates packaging",
                     level="warn")
        tasks = _topo_sort(tasks)
        limit = min(self.guardrails.max_tasks, int(pcfg.get("max_tasks", 8)) + 2)
        if len(tasks) > limit:
            self.state.add_guardrail_event(run_id, {
                "type": "violation", "rule": "max_tasks_per_project", "path": "",
                "detail": f"{len(tasks)} tasks > {limit}; truncated", "severity": "blocking",
                "agent": self.name,
            })
            tasks = tasks[:limit]

        for t in tasks:
            tid = t.pop("id")
            title = t.pop("title")
            detail = t.pop("detail")
            self.state.add_task(run_id, title=title, detail=detail, id=tid, **t)

        run = self.state.get(run_id)
        write_plan(run_id, run.tasks)
        high = sum(1 for t in run.tasks if t.risk_level == "high")
        cps = sum(1 for t in run.tasks if t.checkpoint)
        summary = f"plan: {len(run.tasks)} atomic tasks · {high} high-risk · {cps} checkpoints"
        self.log(run_id, summary, level="success")
        return {"summary": summary, "task_count": len(run.tasks)}


def _next_task_id(n: int) -> str:
    """
    Generate a formatted task ID.

    Args:
        n (int): The sequence number.

    Returns:
        str: A string in the format 't-XXX'.
    """
    return f"t-{n:03d}"
