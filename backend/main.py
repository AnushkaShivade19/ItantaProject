"""
Agentic AI Software Development Framework — CLI entry point.

Usage (from backend/):
    python main.py run "Build a todo app with FastAPI"     # interactive checkpoints
    python main.py run "..." --auto-approve                # headless (no plan/code review)
    python main.py status
    python main.py checkpoints <run>                      # FR-17 snapshots
    python main.py rollback <run> [--checkpoint id] [--resume]
    python main.py db info|stats|migrate|copy-sqlite|sync-files|restore-files                  # database utilities
    python main.py config
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import yaml
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

ROOT = Path(__file__).parent
CONFIG_PATH = ROOT / "config" / "config.yaml"

console = Console()


def load_config() -> dict:
    """
    Load the framework configuration from the YAML file.

    Returns:
        dict: The parsed configuration data.
    """
    with CONFIG_PATH.open("r", encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def cmd_config(_: argparse.Namespace) -> int:
    """
    Handle the 'config' CLI command.

    Prints the resolved configuration details, including framework
    version and agent assignments, in a formatted table using Rich.

    Args:
        _: The parsed CLI arguments (unused).

    Returns:
        int: The exit status code (0 for success).
    """
    cfg = load_config()
    console.print(
        Panel.fit(
            f"[bold]{cfg['framework']['name']}[/] v{cfg['framework']['version']}",
            border_style="white",
        )
    )

    tbl = Table(title="Agent -> Model assignments", show_lines=False)
    tbl.add_column("Agent", style="bold")
    tbl.add_column("Model")
    tbl.add_column("Temp")
    tbl.add_column("Description", style="dim")
    for name, spec in cfg["agents"].items():
        tbl.add_row(name, spec["model"], str(spec["temperature"]), spec["description"])
    console.print(tbl)
    return 0


def cmd_status(_: argparse.Namespace) -> int:
    """
    Handle the 'status' CLI command: list recent runs and their SDLC stage.

    Returns:
        int: The exit status code (0 for success).
    """
    from core.state_manager import state_manager

    tbl = Table(title="Recent runs")
    for col in ("Run", "Status", "Stage", "Tasks", "Project"):
        tbl.add_column(col)
    for run in state_manager.list(limit=10):
        tbl.add_row(run["id"][:8], run["status"], run["phase"] or "",
                    f"{run['tasks_passed']}/{run['task_count']}", run["project_name"] or "—")
    console.print(tbl)
    return 0


# ------------------------------------------------------------------ HITL prompts
def _ask(prompt: str, choices: list[str] | None = None, default: str | None = None) -> str:
    """Prompt on stdin (validated against choices when given)."""
    hint = f" [{'/'.join(choices)}]" if choices else ""
    while True:
        raw = input(f"{prompt}{hint}{f' ({default})' if default else ''}: ").strip()
        raw = raw or (default or "")
        if not choices or raw.lower() in choices:
            return raw
        console.print(f"[red]choose one of {choices}[/]")


def _prompt_clarifications(state_manager, run) -> None:
    from core import hitl

    spec = run.specification or {}
    console.print(Panel.fit(spec.get("reasoning") or "Clarification needed", title="Intake · questions"))
    answers = []
    for q in spec.get("pending_questions", []):
        opts = q.get("options") or []
        console.print(f"[bold]{q.get('text')}[/]" + (f"  options: {', '.join(opts)}" if opts else ""))
        answers.append({"id": q.get("id"), "question": q.get("text"), "answer": _ask("  answer")})
    hitl.submit_answers(state_manager, run.id, answers)


def _prompt_checkpoint(state_manager, run) -> bool:
    """Show the pending checkpoint and record the decision. Returns resume flag."""
    from core import hitl

    pa = run.pending_approval
    kind, payload = pa["kind"], pa.get("payload", {})
    console.print(Panel.fit(pa.get("title", kind), title=f"Human checkpoint · {kind}", border_style="yellow"))
    if kind == "plan":
        tbl = Table()
        for col in ("#", "Task", "Risk", "Files", "Checkpoint", "Test focus"):
            tbl.add_column(col)
        for t in payload.get("tasks", []):
            tbl.add_row(str(t["order"]), f"{t['id']} {t['title']}", t["risk_level"],
                        str(t["estimated_file_scope"]), "yes" if t["checkpoint"] else "",
                        t["test_focus"][:60])
        console.print(tbl)
    elif kind == "code":
        console.print("Reasons: " + "; ".join(payload.get("reasons", [])))
        for c in payload.get("changes", []):
            flags = " ⚠ " + ",".join(f["rule"] for f in c.get("security_flags", [])) if c.get("security_flags") else ""
            console.print(f"  {c['action']:6} {c['path']}  +{c['added']} −{c['removed']}{flags}")
        if _ask("Show full diff?", ["y", "n"], "n") == "y":
            for c in payload.get("changes", []):
                console.print(c.get("diff", ""), markup=False, highlight=False)
    elif kind == "security":
        console.print(f"[red]{payload.get('reason')}[/]")
        for f in payload.get("findings", []):
            console.print(f"  ⚠ [{f['severity']}] {f['file']}:{f.get('line') or '?'} {f['title']}"
                          f"\n      fix: {f.get('recommendation', '')}")
    else:
        console.print(f"[red]{payload.get('reason')}[/]")
        if payload.get("diagnosis"):
            console.print(f"Diagnosis: {payload['diagnosis']}")
        for t in payload.get("failing_tasks", []):
            console.print(f"  ✗ {t['id']} {t['title']} · {t['failure_class']}")
    choices = sorted(hitl.DECISIONS[kind])
    default = {"escalation": "retry", "security": "fix"}.get(kind, choices[0])
    decision = _ask("Decision", choices, default)
    feedback = ""
    if decision in {"reject", "retry", "fix", "accept"}:
        feedback = _ask("Feedback / guidance for the agents (optional)", default="")
    return hitl.decide(state_manager, run.id, decision, feedback)["resume"]


def cmd_checkpoints(args: argparse.Namespace) -> int:
    """List the checkpoints of a run (FR-17)."""
    from core.state_manager import state_manager

    run = _find_run(state_manager, args.run_id)
    if run is None:
        return 1
    tbl = Table(title=f"Checkpoints · run {run.id[:8]}")
    for col in ("Id", "Label", "Stage", "Passing", "Files", "Tests", "Created"):
        tbl.add_column(col)
    for c in run.checkpoints:
        tbl.add_row(c["id"], c["label"], c["stage"], "✔" if c["passing"] else "",
                    str(c["files"]), f"{c['tests_passed']}/{c['tests_total']}", c["created_at"][11:19])
    console.print(tbl)
    return 0


def cmd_rollback(args: argparse.Namespace) -> int:
    """Abort + restore a checkpoint (default: last passing), optionally resume."""
    import asyncio

    from dotenv import load_dotenv

    from core import hitl
    from core.orchestrator import Orchestrator
    from core.state_manager import RunStatus, state_manager

    run = _find_run(state_manager, args.run_id)
    if run is None:
        return 1
    if run.status not in (RunStatus.aborted, RunStatus.completed, RunStatus.failed):
        hitl.abort(state_manager, run.id, reason="abort before rollback (CLI)")
    try:
        res = hitl.rollback(state_manager, run.id, args.checkpoint, reason="CLI rollback", resume=args.resume)
    except hitl.HITLError as exc:
        console.print(f"[red]{exc}[/]")
        return 1
    cp = res["checkpoint"]
    console.print(f"[yellow]Rolled back to {cp['id']} · {cp['label']}[/] "
                  f"({res['restored_files']} files restored, {res['removed_files']} removed)")
    if args.resume:
        load_dotenv(ROOT / ".env")
        orchestrator = Orchestrator(state=state_manager, config=load_config())
        run = asyncio.run(orchestrator.run(run.id))
        console.print(f"Resumed run is now [bold]{run.status.value}[/]")
    return 0


def _find_run(state_manager, prefix: str):
    """Resolve a full or abbreviated run id."""
    matches = state_manager.find(prefix)
    if len(matches) != 1:
        console.print(f"[red]{'no' if not matches else 'ambiguous'} run matching '{prefix}'[/]")
        return None
    return state_manager.get(matches[0])


def cmd_db(args: argparse.Namespace) -> int:
    """Database utilities: info, cross-run stats, legacy JSON import."""
    from db.engine import describe
    from db.migrate_json import import_legacy
    from core.state_manager import state_manager

    if args.action == "info":
        info = describe()
        info["runs"] = str(state_manager.repo.count_runs())
        for k, v in info.items():
            console.print(f"[bold]{k:>14}[/]  {v}")
    elif args.action == "migrate":
        console.print(f"imported {import_legacy(state_manager.repo)} legacy run(s)")
    elif args.action == "copy-sqlite":
        from db.migrate_sqlite import copy_sqlite

        for name, n in copy_sqlite(Path(args.source) if args.source else None).items():
            console.print(f"{name:>18}  {n} row(s) copied")
    elif args.action == "sync-files":
        from core.project_store import snapshot

        total = 0
        for r in state_manager.repo.list_summaries(limit=10_000):
            res = snapshot(r["id"], state_manager.repo)
            stored = len(state_manager.repo.project_files(r["id"], with_content=False))
            total += stored
            if stored:
                console.print(f"{r['id'][:8]}  {(r['project_name'] or '')[:28]:28}  {stored:3} file(s) stored"
                              f"  (+{res['written']} / -{res['deleted']})")
        console.print(f"[bold]{total} file(s) stored across all projects[/]")
    elif args.action == "restore-files":
        from core.project_store import restore

        if not args.run:
            console.print("[red]--run <id prefix> is required[/]")
            return 1
        ids = state_manager.repo.find_ids(args.run)
        if len(ids) != 1:
            console.print(f"[red]run prefix matches {len(ids)} runs[/]")
            return 1
        n = restore(ids[0], state_manager.repo, Path(args.dest) if args.dest else None)
        console.print(f"restored {n} file(s) of {ids[0][:8]} to {args.dest or 'output_projects/' + ids[0]}")
    else:
        stats = state_manager.repo.analytics()
        console.print(Panel.fit(
            f"runs: {stats['runs_by_status']}\n"
            f"tests passed/failed: {stats['tasks']['tests_passed']}/{stats['tasks']['tests_failed']} "
            f"({stats['tasks']['pass_rate']}%) · avg recovery loops {stats['avg_recovery_loops']}",
            title="Cross-run statistics"))
        tbl = Table(title="LLM usage by agent")
        for col in ("Agent", "Calls", "Failed", "Prompt tok", "Completion tok", "Avg ms"):
            tbl.add_column(col)
        for r in stats["llm_by_agent"]:
            tbl.add_row(r["agent"], str(r["calls"]), str(r["failed"]), str(r["prompt_tokens"]),
                        str(r["completion_tokens"]), str(r["avg_latency_ms"] or "—"))
        console.print(tbl)
    return 0


def _print_summary(run) -> None:
    s = run.summary_report
    if not s:
        return
    t, te, api = s["tasks"], s["tests"], s["api_calls"]
    tbl = Table(title="Workflow summary")
    tbl.add_column("Metric")
    tbl.add_column("Value")
    for k, v in [
        ("Outcome", s["outcome"]),
        ("Tasks completed / failed / skipped", f"{t['completed']} / {t['failed']} / {t['skipped']}"),
        ("Files generated", s["files_generated"]),
        ("Tests passed / failed", f"{te['passed']} / {te['failed']} ({te['pass_rate']}%)"),
        ("TDD red phase verified", te["tdd_red_phase_verified"]),
        ("Total API calls", api["total"]),
        ("Recovery loops", s["recovery_loops"]),
        ("Human interventions", s["human_interventions"]),
    ]:
        tbl.add_row(k, str(v))
    console.print(tbl)


def cmd_run(args: argparse.Namespace) -> int:
    """
    Handle the 'run' CLI command: execute the full SDLC pipeline with
    interactive human-in-the-loop checkpoints in the terminal.

    Args:
        args: Parsed CLI arguments (``spec``, ``auto_approve``).

    Returns:
        int: 0 when the run completed, 1 otherwise.
    """
    import asyncio

    from dotenv import load_dotenv

    from core.orchestrator import Orchestrator
    from core.state_manager import RunStatus, state_manager

    load_dotenv(ROOT / ".env")
    cfg = load_config()
    if args.auto_approve:
        cfg.setdefault("hitl", {}).update(plan_approval=False, code_review="never")
        console.print("[yellow]--auto-approve: plan and code checkpoints disabled[/]")

    run = state_manager.create(spec_input=args.spec)
    console.print(f"Run [bold]{run.id}[/] created")
    orchestrator = Orchestrator(state=state_manager, config=cfg)

    while True:
        run = asyncio.run(orchestrator.run(run.id))
        if run.status != RunStatus.awaiting_input:
            break
        if run.pending_approval:
            if not _prompt_checkpoint(state_manager, run):
                orchestrator.finalize_report(run.id)
                run = state_manager.get(run.id)
                break
        else:
            _prompt_clarifications(state_manager, run)

    color = "green" if run.status == RunStatus.completed else "red"
    console.print(f"\n[{color}]Run {run.status.value}[/] · project: {run.output_dir or '—'}")
    _print_summary(run)
    return 0 if run.status == RunStatus.completed else 1


def build_parser() -> argparse.ArgumentParser:
    """
    Construct and return the argument parser for the CLI.

    Returns:
        argparse.ArgumentParser: The configured parser with subcommands.
    """
    p = argparse.ArgumentParser(
        prog="agentic-framework",
        description="Agentic AI Software Development Framework",
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    run = sub.add_parser("run", help="Run the full agent pipeline on a spec")
    run.add_argument("spec", help="Natural-language project specification")
    run.add_argument("--auto-approve", action="store_true",
                     help="Skip plan/code human checkpoints (clarifications + escalation still apply)")
    run.set_defaults(func=cmd_run)

    status = sub.add_parser("status", help="List recent runs and their SDLC stage")
    status.set_defaults(func=cmd_status)

    cps = sub.add_parser("checkpoints", help="List a run's checkpoints")
    cps.add_argument("run_id", help="Run id (or unique prefix)")
    cps.set_defaults(func=cmd_checkpoints)

    rb = sub.add_parser("rollback", help="Abort and roll back to a checkpoint (default: last passing)")
    rb.add_argument("run_id", help="Run id (or unique prefix)")
    rb.add_argument("--checkpoint", default=None, help="Checkpoint id (default: last passing)")
    rb.add_argument("--resume", action="store_true", help="Continue the pipeline from the checkpoint")
    rb.set_defaults(func=cmd_rollback)

    dbp = sub.add_parser("db", help="Database utilities")
    dbp.add_argument("action", choices=["info", "stats", "migrate", "copy-sqlite", "sync-files", "restore-files"],
                     help="info | stats | migrate (legacy JSON) | copy-sqlite (SQLite file -> PostgreSQL) | "
                          "sync-files (store every project's files in the DB) | restore-files (DB -> disk)")
    dbp.add_argument("--run", help="restore-files: run id or prefix")
    dbp.add_argument("--dest", help="restore-files: target folder (default: the run's output folder)")
    dbp.add_argument("--source", help="copy-sqlite: SQLite file (default backend/data/agentic.db)")
    dbp.set_defaults(func=cmd_db)

    cfg = sub.add_parser("config", help="Print resolved configuration")
    cfg.set_defaults(func=cmd_config)

    return p


def main(argv: list[str] | None = None) -> int:
    """
    Entry point for the CLI execution.

    Args:
        argv (list[str] | None): Optional command-line arguments. Defaults to sys.argv.

    Returns:
        int: The exit status code.
    """
    parser = build_parser()
    ns = parser.parse_args(argv)
    return ns.func(ns)


if __name__ == "__main__":
    sys.exit(main())
