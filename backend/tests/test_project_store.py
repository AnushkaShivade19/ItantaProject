"""The generated project is kept in the database (project_files)."""

from __future__ import annotations

import io
import zipfile

from core import project_store
from core.guardrails import safe_rmtree
from core.state_manager import state_manager
from core.workspace import OUTPUT_ROOT, Workspace


def _run_with_files(files: dict[str, str]):
    run = state_manager.create(spec_input="store test")
    ws = Workspace(run.id)
    for rel, content in files.items():
        ws.write_direct(rel, content)
    return run, ws


def test_snapshot_writes_only_changes_and_deletes_removed() -> None:
    run, ws = _run_with_files({"app/a.py": "A = 1\n", "app/b.py": "B = 2\n", "docs/spec.md": "# spec\n"})
    try:
        repo = state_manager.repo
        first = project_store.snapshot(run.id, repo)
        assert first == {"written": 3, "deleted": 0, "unchanged": 0}
        assert project_store.snapshot(run.id, repo) == {"written": 0, "deleted": 0, "unchanged": 3}

        ws.write_direct("app/a.py", "A = 10\n")
        (ws.root / "app" / "b.py").unlink()
        ws.write_direct(".staging/app/c.py", "staged, not part of the project\n")
        assert project_store.snapshot(run.id, repo) == {"written": 1, "deleted": 1, "unchanged": 1}
        stored = {f["path"]: f["content"] for f in repo.project_files(run.id)}
        assert stored == {"app/a.py": "A = 10\n", "docs/spec.md": "# spec\n"}
    finally:
        safe_rmtree(OUTPUT_ROOT, ws.root)


def test_project_survives_workspace_deletion_and_restores(tmp_path) -> None:
    run, ws = _run_with_files({"app/main.py": "print('hi')\n", "tests/test_main.py": "def test_x():\n    assert 1\n"})
    repo = state_manager.repo
    project_store.snapshot(run.id, repo)
    safe_rmtree(OUTPUT_ROOT, ws.root)  # the folder is gone …

    data = project_store.as_zip(run.id, repo, "demo")  # … but the project is not
    names = set(zipfile.ZipFile(io.BytesIO(data)).namelist())
    assert names == {"demo/app/main.py", "demo/tests/test_main.py"}

    assert project_store.restore(run.id, repo, tmp_path / "restored") == 2
    assert (tmp_path / "restored" / "app" / "main.py").read_text(encoding="utf-8") == "print('hi')\n"


def test_project_files_are_deleted_with_the_run() -> None:
    run, ws = _run_with_files({"app/x.py": "X = 1\n"})
    try:
        project_store.snapshot(run.id, state_manager.repo)
        assert state_manager.repo.project_files(run.id)
        state_manager.repo.delete_run(run.id)
        assert state_manager.repo.project_files(run.id) == []
    finally:
        safe_rmtree(OUTPUT_ROOT, ws.root)
