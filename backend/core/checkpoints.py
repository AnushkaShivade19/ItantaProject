"""
Checkpoints & rollback (FR-17).

After key pipeline stages (``config.checkpoints.stages``) the orchestrator
takes a **snapshot** of:

* every project file (``output_projects/<run>/``, excluding staging/caches), and
* the workflow part of the RunState (spec, architecture, tasks, test results,
  agent statuses, loop counters …).

A snapshot taken while validation is green is a **passing checkpoint**.
If the user aborts mid-workflow they can roll back to the last passing
checkpoint (or any checkpoint): files are restored exactly (files created
later are removed — sandbox-checked) and the run state is restored so the
run can optionally be **resumed from that point**.

Storage: project files are copied under ``<project>/.checkpoints/<id>/files``;
the run-state snapshot and metadata live in the ``checkpoints`` table
(``db.models.CheckpointRow``) — no git or external service required (NFR-04).
"""

from __future__ import annotations

import shutil
import uuid
from datetime import datetime, timezone
from typing import Any

from core.guardrails import GuardrailError, safe_resolve, safe_rmtree
from core.logger import event
from core.state_manager import PRESERVED_ON_RESTORE, StateManager
from core.workspace import CHECKPOINTS_DIRNAME, Workspace


class CheckpointError(RuntimeError):
    """Raised when a checkpoint cannot be found or restored."""


def _cp_dir(ws: Workspace, cp_id: str):
    return ws.root / CHECKPOINTS_DIRNAME / cp_id


def create_checkpoint(state: StateManager, run_id: str, label: str, stage: str,
                      config: dict[str, Any]) -> dict[str, Any] | None:
    """
    Snapshot project files + workflow state.

    Args:
        state (StateManager): State store.
        run_id (str): Run ID.
        label (str): Human-readable label.
        stage (str): Node after which the snapshot was taken.
        config (dict[str, Any]): Framework config (``checkpoints`` section).

    Returns:
        dict | None: The checkpoint record, or None when disabled.
    """
    cfg = config.get("checkpoints", {}) or {}
    if not cfg.get("enabled", True):
        return None
    run = state.get(run_id)
    ws = Workspace(run_id)
    cp_id = f"cp-{len(run.checkpoints) + 1:03d}-{uuid.uuid4().hex[:6]}"
    target = _cp_dir(ws, cp_id)
    files = ws.list_files(include_docs=True)
    for rel in files:
        dst = safe_resolve(target / "files", rel)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ws.resolve(rel), dst)
    snapshot = {k: v for k, v in run.model_dump(mode="json").items() if k not in PRESERVED_ON_RESTORE}
    snapshot["staged_changes"] = []

    tr = run.test_results or {}
    passing = bool(tr.get("passed")) and stage in {"validator", "security_audit", "release"}
    record = {
        "id": cp_id,
        "label": label,
        "stage": stage,
        "passing": passing,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "files": len(files),
        "tests_passed": tr.get("tests_passed", 0),
        "tests_total": tr.get("tests_total", 0),
        "recovery_loops": run.recovery_loops,
    }
    state.add_checkpoint(run_id, record, snapshot)
    _prune(state, run_id, ws, int(cfg.get("max_kept", 12)))
    event(run_id, "info", "checkpoint",
          f"checkpoint {cp_id} · {label}{' · PASSING' if passing else ''} · {len(files)} files")
    return record


def _prune(state: StateManager, run_id: str, ws: Workspace, max_kept: int) -> None:
    """Drop the oldest checkpoints, always keeping the latest passing one."""
    run = state.get(run_id)
    if len(run.checkpoints) <= max_kept:
        return
    latest_passing = next((c["id"] for c in reversed(run.checkpoints) if c["passing"]), None)
    while len(run.checkpoints) > max_kept:
        victim = next((c for c in run.checkpoints if c["id"] != latest_passing), None)
        if victim is None:
            break
        state.remove_checkpoint(run_id, victim["id"])
        safe_rmtree(ws.root, _cp_dir(ws, victim["id"]))


def last_passing(run: Any) -> dict[str, Any] | None:
    """The most recent passing checkpoint, if any."""
    return next((c for c in reversed(run.checkpoints) if c.get("passing")), None)


def resolve_target(run: Any, checkpoint_id: str | None) -> dict[str, Any]:
    """
    Pick the checkpoint to restore: explicit id → last passing → latest.

    Raises:
        CheckpointError: If the run has no checkpoints / the id is unknown.
    """
    if checkpoint_id:
        cp = next((c for c in run.checkpoints if c["id"] == checkpoint_id), None)
        if cp is None:
            raise CheckpointError(f"unknown checkpoint '{checkpoint_id}'")
        return cp
    cp = last_passing(run) or (run.checkpoints[-1] if run.checkpoints else None)
    if cp is None:
        raise CheckpointError("run has no checkpoints yet")
    return cp


def restore_checkpoint(state: StateManager, run_id: str, cp: dict[str, Any]) -> dict[str, Any]:
    """
    Restore project files and workflow state from a checkpoint.

    Files present now but absent from the snapshot are deleted — only inside
    the project sandbox (NFR-05).

    Args:
        state (StateManager): State store.
        run_id (str): Run ID.
        cp (dict): Checkpoint record.

    Returns:
        dict: ``{checkpoint, restored_files, removed_files}``.
    """
    ws = Workspace(run_id)
    src_root = _cp_dir(ws, cp["id"])
    data = state.checkpoint_state(cp["id"])
    if data is None:
        raise CheckpointError(f"checkpoint {cp['id']} data missing")

    ws.discard_staged()
    snap_files = {
        "/".join(p.relative_to(src_root / "files").parts)
        for p in (src_root / "files").rglob("*") if p.is_file()
    } if (src_root / "files").exists() else set()

    removed = 0
    for rel in ws.list_files(include_docs=True):
        if rel not in snap_files:
            try:
                ws.resolve(rel).unlink()
                removed += 1
            except (GuardrailError, OSError):
                continue
    for rel in snap_files:
        dst = ws.resolve(rel)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(safe_resolve(src_root / "files", rel), dst)

    state.restore_snapshot(run_id, data)
    state.update_run(run_id, rolled_back_to=cp["id"], pending_approval=None, staged_changes=[])
    event(run_id, "warn", "checkpoint",
          f"rolled back to {cp['id']} · {cp['label']} · {len(snap_files)} files restored, {removed} removed")
    return {"checkpoint": cp, "restored_files": len(snap_files), "removed_files": removed}
