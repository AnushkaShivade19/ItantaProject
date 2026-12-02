"""
Project store — keeps each generated project in the database.

The workspace on disk (``output_projects/<run_id>``) is where agents and test
runners work; the ``project_files`` table is the durable copy. After every
pipeline step (and after a human approves a diff or rolls back) the current
tree is synced: changed files are rewritten, removed files deleted, unchanged
files left alone (SHA-256 compare).

This makes previous projects first-class database records: they can be
listed, read, downloaded as a zip and restored to disk without the
``output_projects/`` folder.
"""

from __future__ import annotations

import io
import zipfile
from pathlib import Path
from typing import Any

from core.logger import event
from core.workspace import Workspace

MAX_STORED_BYTES = 512 * 1024  # skip unusually large files (guardrails cap generated files at 64 KB)


def collect(run_id: str) -> dict[str, str]:
    """Text files of the run's project tree (docs included; staging, checkpoints, caches excluded)."""
    ws = Workspace(run_id)
    files: dict[str, str] = {}
    for rel in ws.list_files(include_docs=True):
        p = ws.root / rel
        try:
            if p.stat().st_size > MAX_STORED_BYTES:
                continue
            files[rel] = p.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue  # binary or unreadable — not part of a generated text project
    return files


def snapshot(run_id: str, repo: Any | None = None) -> dict[str, int]:
    """
    Sync the run's project tree into the database. Never raises: storage
    problems are logged and must not fail a run.
    """
    try:
        if repo is None:
            from db.repository import RunRepository

            repo = RunRepository()
        if not Workspace(run_id).root.exists():
            return {"written": 0, "deleted": 0, "unchanged": 0}
        result = repo.sync_project_files(run_id, collect(run_id))
        if result["written"] or result["deleted"]:
            event(run_id, "info", "store",
                  f"project saved to database · {result['written']} written · {result['deleted']} removed")
        return result
    except Exception as exc:  # noqa: BLE001
        event(run_id, "error", "store", f"project not saved to database: {exc}")
        return {"written": 0, "deleted": 0, "unchanged": 0}


def as_zip(run_id: str, repo: Any, root_name: str) -> bytes:
    """Zip the stored project (from the database, not the disk)."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for f in repo.project_files(run_id):
            zf.writestr(f"{root_name}/{f['path']}", f["content"])
    return buf.getvalue()


def restore(run_id: str, repo: Any, dest: Path | None = None) -> int:
    """
    Write the stored project back to disk (default: its workspace folder).

    Paths are re-validated through the workspace sandbox, so a stored path
    can never write outside the destination.
    """
    from core.guardrails import safe_resolve

    target_root = Path(dest) if dest else Workspace(run_id).root
    target_root.mkdir(parents=True, exist_ok=True)
    n = 0
    for f in repo.project_files(run_id):
        out = safe_resolve(target_root, f["path"])
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(f["content"], encoding="utf-8")
        n += 1
    return n
