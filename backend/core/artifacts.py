"""
Artifacts — machine-readable (JSON/YAML) and human-readable (Markdown)
deliverables written into ``<project>/docs/`` (Section 8 of the brief).

* ``specification.json|yaml|md``   — refined requirements (FR-02)
* ``architecture.json``            — structure, modules, data models, APIs (FR-04)
* ``implementation_plan.json|md``  — ordered tasks + risk + scope + checkpoints
* ``summary_report.json|md``       — workflow summary (NFR-06), see core.reporting
* ``activity_log.jsonl``           — copy of the append-only event log (NFR-02)
"""

from __future__ import annotations

import json
from typing import Any

import yaml

from core.workspace import DOCS_DIRNAME, Workspace


def _doc(rel: str) -> str:
    return f"{DOCS_DIRNAME}/{rel}"


def _clean_spec(spec: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in spec.items() if k not in {"mode", "pending_questions"}}


def write_specification(run_id: str, spec: dict[str, Any]) -> list[str]:
    """Write the structured specification in JSON, YAML and Markdown."""
    ws = Workspace(run_id)
    data = _clean_spec(spec)
    paths = [
        ws.write_direct(_doc("specification.json"), json.dumps(data, indent=2)),
        ws.write_direct(_doc("specification.yaml"), yaml.safe_dump(data, sort_keys=False, allow_unicode=True)),
    ]
    ts = data.get("tech_stack") or {}
    lines = [
        f"# Specification — {data.get('project_name', 'project')}",
        "",
        "## Summary",
        str(data.get("summary") or data.get("description") or ""),
        "",
        "## Features",
        *[f"- {f}" for f in data.get("features", [])],
        "",
        "## Acceptance criteria",
        *[f"- [ ] {c}" for c in data.get("acceptance_criteria", [])],
        "",
        "## Proposed architecture",
        str(data.get("proposed_architecture") or "—"),
        "",
        "## Tech stack",
        *[f"- **{k}**: {v}" for k, v in ts.items()],
        "",
        "## Known constraints",
        *[f"- {c}" for c in data.get("constraints", [])],
    ]
    clar = data.get("clarifications") or []
    if clar:
        lines += ["", "## Clarifications (human answers)"]
        lines += [f"- **Q:** {c.get('question')}  \n  **A:** {c.get('answer')}" for c in clar]
    paths.append(ws.write_direct(_doc("specification.md"), "\n".join(lines) + "\n"))
    return paths


def write_architecture(run_id: str, arch: dict[str, Any]) -> list[str]:
    """Write the architecture design as JSON."""
    ws = Workspace(run_id)
    return [ws.write_direct(_doc("architecture.json"), json.dumps(arch, indent=2))]


def write_plan(run_id: str, tasks: list[Any]) -> list[str]:
    """Write the implementation plan (ordered tasks) as JSON + Markdown."""
    ws = Workspace(run_id)
    rows = [
        {
            "order": i + 1,
            "id": t.id,
            "title": t.title,
            "detail": t.detail,
            "depends_on": t.depends_on,
            "files": t.files,
            "test_focus": t.test_focus,
            "risk_level": t.risk_level,
            "estimated_file_scope": t.estimated_file_scope,
            "checkpoint": t.checkpoint,
        }
        for i, t in enumerate(tasks)
    ]
    md = [
        "# Implementation plan",
        "",
        "| # | Task | Risk | Files | Checkpoint | Depends on |",
        "|---|------|------|-------|------------|------------|",
    ]
    for r in rows:
        md.append(
            f"| {r['order']} | `{r['id']}` {r['title']} | {r['risk_level']} | "
            f"{r['estimated_file_scope']} | {'yes' if r['checkpoint'] else ''} | "
            f"{', '.join(r['depends_on']) or '—'} |"
        )
    md += ["", "## Test focus per task", *[f"- `{r['id']}` — {r['test_focus']}" for r in rows]]
    return [
        ws.write_direct(_doc("implementation_plan.json"), json.dumps(rows, indent=2)),
        ws.write_direct(_doc("implementation_plan.md"), "\n".join(md) + "\n"),
    ]
