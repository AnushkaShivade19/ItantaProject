"""
Reporting — the end-of-workflow summary (NFR-06).

``build_summary`` is pure: it derives everything from the RunState so it
can be called at any time (successful release, failure, abort).
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from core.logger import read_events
from core.workspace import DOCS_DIRNAME, Workspace


def _seconds_between(a: str | None, b: str | None) -> float | None:
    try:
        return round((datetime.fromisoformat(b) - datetime.fromisoformat(a)).total_seconds(), 1)
    except (TypeError, ValueError):
        return None


def build_summary(run: Any) -> dict[str, Any]:
    """
    Compute the workflow summary for a run.

    Args:
        run (RunState): The run.

    Returns:
        dict[str, Any]: Summary with tasks / files / tests / API-call totals.
    """
    tasks = run.tasks
    completed = [t for t in tasks if t.test_status == "passed"]
    failed = [t for t in tasks if t.test_status in {"failed", "error"}]
    skipped = [t for t in tasks if t.test_status in {None, "skipped"}]
    tests_passed = sum(t.tests_passed for t in tasks)
    tests_failed = sum(t.tests_failed for t in tasks)
    total_tests = tests_passed + tests_failed
    red_ok = sum(1 for t in tasks if t.red_phase == "failing_as_expected")
    red_checked = sum(1 for t in tasks if t.red_phase)
    ws = Workspace(run.id)
    files = ws.list_files(include_docs=False)
    tr = run.test_results or {}
    m = run.metrics or {}
    flags = [g for g in run.guardrail_events if g.get("type") == "security_flag"]
    violations = [g for g in run.guardrail_events if g.get("type") == "violation"]
    status = run.status.value if hasattr(run.status, "value") else str(run.status)
    outcome = (
        "passed" if tr.get("passed") else
        "accepted_with_failures" if run.accept_failures else status
    )
    return {
        "run_id": run.id,
        "project_name": (run.specification or {}).get("project_name"),
        "status": status,
        "outcome": outcome,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "duration_seconds": _seconds_between(run.created_at, run.updated_at),
        "tasks": {
            "total": len(tasks),
            "completed": len(completed),
            "failed": len(failed),
            "skipped": len(skipped),
            "failed_ids": [t.id for t in failed],
            "skipped_ids": [t.id for t in skipped],
        },
        "files_generated": len(files),
        "files": files,
        "tests": {
            "passed": tests_passed,
            "failed": tests_failed,
            "total": total_tests,
            "pass_rate": round(100.0 * tests_passed / total_tests, 1) if total_tests else 0.0,
            "tdd_red_phase_verified": f"{red_ok}/{red_checked}",
        },
        "static_checks": {
            "lint_blocking": (tr.get("lint") or {}).get("blocking", 0),
            "lint_advisory": (tr.get("lint") or {}).get("advisory", 0),
            "type_errors": (tr.get("type_check") or {}).get("errors", 0),
        },
        "api_calls": {
            "total": m.get("api_calls", 0),
            "failed": m.get("failed_api_calls", 0),
            "prompt_tokens": m.get("prompt_tokens", 0),
            "completion_tokens": m.get("completion_tokens", 0),
            "per_agent": m.get("per_agent", {}),
        },
        "recovery_loops": run.recovery_loops,
        "human_interventions": m.get("human_interventions", 0),
        "approvals": run.approvals,
        "guardrails": {
            "violations_blocked": len(violations),
            "security_flags": len(flags),
        },
        "security_audit": {
            "findings": len(run.security_findings),
            "fixed": sum(1 for f in run.security_findings if f.get("status") == "fixed"),
            "open": sum(1 for f in run.security_findings if f.get("status") in {"open", "fix_requested"}),
            "accepted_risk": sum(1 for f in run.security_findings if f.get("status") == "accepted_risk"),
            "fix_loops": run.security_fix_loops,
        },
        "checkpoints": {
            "total": len(run.checkpoints),
            "passing": sum(1 for c in run.checkpoints if c.get("passing")),
            "rolled_back_to": run.rolled_back_to,
        },
    }


def _summary_markdown(s: dict[str, Any]) -> str:
    t, te, api = s["tasks"], s["tests"], s["api_calls"]
    lines = [
        f"# Workflow summary — {s.get('project_name') or s['run_id']}",
        "",
        f"**Outcome:** {s['outcome']}  ·  **Duration:** {s.get('duration_seconds')} s",
        "",
        "| Metric | Value |",
        "|---|---|",
        f"| Tasks completed | {t['completed']} / {t['total']} |",
        f"| Tasks failed | {t['failed']} |",
        f"| Tasks skipped | {t['skipped']} |",
        f"| Files generated | {s['files_generated']} |",
        f"| Tests passed / failed | {te['passed']} / {te['failed']} ({te['pass_rate']}%) |",
        f"| TDD red phase verified | {te['tdd_red_phase_verified']} |",
        f"| Total API calls | {api['total']} (failed {api['failed']}) |",
        f"| Tokens (prompt / completion) | {api['prompt_tokens']} / {api['completion_tokens']} |",
        f"| Recovery loops | {s['recovery_loops']} |",
        f"| Human interventions | {s['human_interventions']} |",
        f"| Guardrail blocks / security flags | {s['guardrails']['violations_blocked']} / {s['guardrails']['security_flags']} |",
        f"| Security findings (fixed / open / accepted) | {s['security_audit']['findings']} "
        f"({s['security_audit']['fixed']} / {s['security_audit']['open']} / {s['security_audit']['accepted_risk']}) |",
        f"| Checkpoints (passing) | {s['checkpoints']['total']} ({s['checkpoints']['passing']})"
        f"{' · rolled back to ' + s['checkpoints']['rolled_back_to'] if s['checkpoints']['rolled_back_to'] else ''} |",
        "",
        "## Human checkpoints",
        *[f"- {a.get('kind')}: **{a.get('decision')}** {('— ' + a['feedback']) if a.get('feedback') else ''}"
          for a in s.get("approvals", [])],
        "",
        "## Files",
        *[f"- `{f}`" for f in s["files"]],
    ]
    return "\n".join(lines) + "\n"


def write_summary(run: Any) -> tuple[dict[str, Any], list[str]]:
    """
    Build the summary and persist it (JSON + Markdown + activity log copy).

    Args:
        run (RunState): The run.

    Returns:
        tuple: (summary dict, list of stored artifact paths)
    """
    summary = build_summary(run)
    ws = Workspace(run.id)
    paths = [
        ws.write_direct(f"{DOCS_DIRNAME}/summary_report.json", json.dumps(summary, indent=2)),
        ws.write_direct(f"{DOCS_DIRNAME}/summary_report.md", _summary_markdown(summary)),
    ]
    events = read_events(run.id)
    if events:  # export the append-only log from the database (NFR-02)
        lines = "".join(json.dumps(e, default=str) + "\n" for e in events)
        paths.append(ws.write_direct(f"{DOCS_DIRNAME}/activity_log.jsonl", lines))
    return summary, paths
