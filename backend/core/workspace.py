"""
Workspace — the sandboxed project directory of one run, plus a staging area.

Production code is never written straight to the project (FR-09). The
Designer / Coder *stage* files into ``<project>/.staging/``; each staged
file gets a unified diff against the current project version. The
``code_review`` gate then either auto-applies (below the guardrail
threshold) or pauses for a human to approve the diff.

Paths recorded on tasks keep the historical format
``output_projects/<run_id>/<rel>`` (relative to ``backend/``) because the
dashboard file viewer relies on it.
"""

from __future__ import annotations

import difflib
import shutil
from pathlib import Path
from typing import Any

from core.guardrails import (
    GuardrailError,
    Guardrails,
    normalize_rel,
    safe_resolve,
    safe_rmtree,
)

BACKEND_ROOT: Path = Path(__file__).parent.parent
OUTPUT_ROOT: Path = BACKEND_ROOT / "output_projects"
STAGING_DIRNAME = ".staging"
CHECKPOINTS_DIRNAME = ".checkpoints"
DOCS_DIRNAME = "docs"
MAX_DIFF_CHARS = 6000
IGNORED_DIRS = {STAGING_DIRNAME, CHECKPOINTS_DIRNAME, "__pycache__", ".pytest_cache",
                "node_modules", ".mypy_cache", ".ruff_cache", ".git"}


class Workspace:
    """Filesystem view of a single run's generated project."""

    def __init__(self, run_id: str) -> None:
        """
        Args:
            run_id (str): The run whose project directory this wraps.
        """
        self.run_id = run_id
        self.root: Path = OUTPUT_ROOT / run_id
        self.staging: Path = self.root / STAGING_DIRNAME
        self.root.mkdir(parents=True, exist_ok=True)

    # ---------------------------------------------------------- paths
    def resolve(self, rel: str) -> Path:
        """Resolve a project-relative path safely (raises on escape)."""
        return safe_resolve(self.root, normalize_rel(rel))

    def backend_rel(self, rel: str) -> str:
        """``output_projects/<run_id>/<rel>`` — the format stored on tasks."""
        return f"output_projects/{self.run_id}/{normalize_rel(rel)}"

    def project_rel(self, stored: str) -> str:
        """Inverse of :meth:`backend_rel`."""
        s = str(stored).replace("\\", "/")
        prefix = f"output_projects/{self.run_id}/"
        return s[len(prefix):] if s.startswith(prefix) else normalize_rel(s)

    # ---------------------------------------------------------- reads
    def read(self, rel: str, include_staged: bool = True) -> str | None:
        """
        Read a project file, preferring the staged version when present.

        Args:
            rel (str): Project-relative path.
            include_staged (bool): Overlay staged content on top of applied.

        Returns:
            str | None: File content, or None when absent / unreadable.
        """
        try:
            rel = normalize_rel(rel)
            if include_staged:
                staged = safe_resolve(self.staging, rel)
                if staged.is_file():
                    return staged.read_text(encoding="utf-8")
            target = self.resolve(rel)
            return target.read_text(encoding="utf-8") if target.is_file() else None
        except (GuardrailError, UnicodeDecodeError, OSError):
            return None

    def list_files(self, include_docs: bool = False) -> list[str]:
        """
        List applied project files (posix, project-relative).

        Args:
            include_docs (bool): Whether to include the ``docs/`` artifacts.

        Returns:
            list[str]: Sorted relative paths.
        """
        out: list[str] = []
        if not self.root.exists():
            return out
        for p in self.root.rglob("*"):
            if not p.is_file():
                continue
            parts = p.relative_to(self.root).parts
            if any(part in IGNORED_DIRS for part in parts):
                continue
            if not include_docs and parts and parts[0] == DOCS_DIRNAME:
                continue
            out.append("/".join(parts))
        return sorted(out)

    # ---------------------------------------------------------- writes
    def write_direct(self, rel: str, content: str) -> str:
        """
        Write a file straight into the project (tests, artifacts, packaging).

        Args:
            rel (str): Project-relative path.
            content (str): File content.

        Returns:
            str: The backend-relative stored path.
        """
        target = self.resolve(rel)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return self.backend_rel(rel)

    def stage(self, rel: str, content: str) -> dict[str, Any]:
        """
        Stage a file and compute its diff against the applied version.

        Args:
            rel (str): Project-relative path.
            content (str): Proposed content.

        Returns:
            dict[str, Any]: ``{path, action, added, removed, diff, bytes}``.
        """
        rel = normalize_rel(rel)
        self.resolve(rel)  # validates path
        staged_target = safe_resolve(self.staging, rel)
        staged_target.parent.mkdir(parents=True, exist_ok=True)
        staged_target.write_text(content, encoding="utf-8")

        current = self.read(rel, include_staged=False)
        old_lines = (current or "").splitlines(keepends=True)
        new_lines = content.splitlines(keepends=True)
        diff_lines = list(
            difflib.unified_diff(
                old_lines, new_lines,
                fromfile=f"a/{rel}" if current is not None else "/dev/null",
                tofile=f"b/{rel}",
            )
        )
        added = sum(1 for d in diff_lines if d.startswith("+") and not d.startswith("+++"))
        removed = sum(1 for d in diff_lines if d.startswith("-") and not d.startswith("---"))
        diff = "".join(diff_lines)
        if len(diff) > MAX_DIFF_CHARS:
            diff = diff[:MAX_DIFF_CHARS] + "\n… (diff truncated)\n"
        return {
            "path": rel,
            "action": "create" if current is None else "modify",
            "added": added,
            "removed": removed,
            "diff": diff,
            "bytes": len(content.encode("utf-8")),
        }

    def apply_staged(self, paths: list[str]) -> list[str]:
        """
        Move staged files into the project, then clear the staging area.

        Args:
            paths (list[str]): Project-relative paths to apply.

        Returns:
            list[str]: Backend-relative stored paths that were applied.
        """
        applied: list[str] = []
        for rel in paths:
            src = safe_resolve(self.staging, normalize_rel(rel))
            if not src.is_file():
                continue
            dst = self.resolve(rel)
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dst)
            applied.append(self.backend_rel(rel))
        self.discard_staged()
        return applied

    def discard_staged(self) -> None:
        """Delete the staging area (sandbox-checked)."""
        if self.staging.exists():
            safe_rmtree(self.root, self.staging)


# ------------------------------------------------------------------ helpers
def stage_generated_files(
    *,
    state: Any,
    guardrails: Guardrails,
    workspace: Workspace,
    run_id: str,
    agent: str,
    task_id: str,
    files: list[dict[str, Any]],
    log: Any,
) -> list[dict[str, Any]]:
    """
    Validate LLM-proposed files against guardrails and stage the survivors.

    Blocked files are logged as guardrail violations and dropped; security
    flags are attached to the change record (forcing human review).

    Args:
        state: The StateManager.
        guardrails (Guardrails): Rule set.
        workspace (Workspace): Target workspace.
        run_id (str): Run ID.
        agent (str): Proposing agent.
        task_id (str): Task the files belong to.
        files (list[dict]): ``[{path, content}]`` from the LLM.
        log: Callable ``log(run_id, message, level=...)``.

    Returns:
        list[dict[str, Any]]: Change records that were staged.
    """
    run = state.get(run_id)
    existing = {c["path"]: c for c in (run.staged_changes if run else [])}
    staged: list[dict[str, Any]] = []
    for f in files or []:
        if not isinstance(f, dict):
            continue
        rel = normalize_rel(f.get("path", ""))
        content = f.get("content", "")
        if not rel or not isinstance(content, str) or not content.strip():
            continue
        try:
            workspace.resolve(rel)
        except GuardrailError as exc:
            state.add_guardrail_event(run_id, {"type": "violation", "rule": "sandbox",
                                               "path": rel, "detail": str(exc),
                                               "severity": "blocking", "agent": agent})
            continue
        violations = guardrails.check_file(rel, content, agent=agent)
        if violations:
            for vio in violations:
                state.add_guardrail_event(run_id, vio)
            log(run_id, f"blocked {rel} · {violations[0]['rule']}", level="error")
            continue
        change = workspace.stage(rel, content)
        flags = guardrails.scan_security(rel, content)
        for fl in flags:
            state.add_guardrail_event(run_id, {**fl, "agent": agent})
        prior = existing.get(rel)
        task_ids = sorted({task_id, *(prior.get("task_ids", []) if prior else [])})
        agents = sorted({agent, *(prior.get("agents", []) if prior else [])})
        change.update(task_ids=task_ids, agents=agents, security_flags=flags)
        existing[rel] = change
        staged.append(change)
        # One event per file so the activity log reads like an editor's history.
        verb = "write" if change["action"] == "create" else "edit"
        log(run_id, f"{verb} {rel} · +{change['added']} -{change['removed']}",
            kind="file", path=rel, action=change["action"], added=change["added"],
            removed=change["removed"], task_id=task_id)
    state.set_staged_changes(run_id, list(existing.values()))
    return staged
