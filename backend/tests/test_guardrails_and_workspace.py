"""Unit tests for guardrails, sandboxing, staging, planning and failure classification."""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest
import yaml

from agents.planner_agent import _normalise, _topo_sort
from agents.recovery_agent import classify_failure
from core.guardrails import GuardrailError, Guardrails, safe_resolve, safe_rmtree
from core.workspace import OUTPUT_ROOT, Workspace

CONFIG = yaml.safe_load((Path(__file__).parent.parent / "config" / "config.yaml").read_text(encoding="utf-8"))


@pytest.fixture()
def guard() -> Guardrails:
    return Guardrails(CONFIG)


# ---------------------------------------------------------------- sandbox (NFR-05)
@pytest.mark.parametrize("bad", ["../escape.py", "../../etc/passwd", "/etc/passwd", "C:/Windows/x.py", "a/../../b.py"])
def test_safe_resolve_rejects_escapes(tmp_path: Path, bad: str) -> None:
    with pytest.raises(GuardrailError):
        safe_resolve(tmp_path / "proj", bad)


def test_safe_resolve_rejects_sibling_prefix(tmp_path: Path) -> None:
    root = tmp_path / "run1"
    root.mkdir()
    (tmp_path / "run1-evil").mkdir()
    with pytest.raises(GuardrailError):
        safe_resolve(root, "../run1-evil/x.py")


def test_safe_rmtree_refuses_root_and_outside(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    with pytest.raises(GuardrailError):
        safe_rmtree(root, root)
    with pytest.raises(GuardrailError):
        safe_rmtree(root, tmp_path)


# ---------------------------------------------------------------- guardrail rules
def test_blocks_forbidden_oversized_and_disallowed(guard: Guardrails) -> None:
    assert guard.check_file(".env", "X=1")[0]["rule"] == "forbidden_path"
    assert any(v["rule"] == "max_file_bytes" for v in guard.check_file("a.py", "x" * (guard.max_file_bytes + 1)))
    assert guard.check_file("tool.exe", "binary")[0]["rule"] == "allowed_languages"
    assert guard.check_file("app/main.py", "print('ok')") == []
    assert guard.check_file("Dockerfile", "FROM python") == []


def test_coder_cannot_edit_tests(guard: Guardrails) -> None:
    rules = [v["rule"] for v in guard.check_file("tests/test_x.py", "assert True", agent="backend_coder")]
    assert "protect_tests_from_coder" in rules
    assert guard.check_file("tests/test_x.py", "assert True", agent="qa") == []


def test_security_flags(guard: Guardrails) -> None:
    flags = guard.scan_security("app/x.py", "import os\nos.system('ls')\nresult = eval(data)\n")
    assert {f["rule"] for f in flags} >= {"shell-injection", "eval-exec"}
    assert guard.scan_security("app/ok.py", "def add(a, b):\n    return a + b\n") == []


def test_network_in_tests_flag(guard: Guardrails) -> None:
    assert guard.scan_test("tests/t.py", "import requests\nrequests.get('http://x')")
    assert not guard.scan_test("tests/t.py", "from unittest.mock import patch\nrequests.get('http://x')")


# ---------------------------------------------------------------- staging (FR-09)
def test_stage_diff_and_apply() -> None:
    ws = Workspace(f"test-{uuid.uuid4()}")
    try:
        ws.write_direct("app/calc.py", "def add(a, b):\n    return a - b\n")
        change = ws.stage("app/calc.py", "def add(a, b):\n    return a + b\n")
        assert change["action"] == "modify" and change["added"] == 1 and change["removed"] == 1
        assert "-    return a - b" in change["diff"]
        # staged content is visible to agents but not yet applied
        assert "a + b" in ws.read("app/calc.py")
        assert "a - b" in ws.read("app/calc.py", include_staged=False)
        ws.apply_staged(["app/calc.py"])
        assert "a + b" in ws.read("app/calc.py", include_staged=False)
        assert not ws.staging.exists()
    finally:
        safe_rmtree(OUTPUT_ROOT, ws.root)


# ---------------------------------------------------------------- planning
def test_topo_sort_and_normalise() -> None:
    raw = [
        {"id": "t-002", "title": "routes", "depends_on": ["t-001"], "files": ["app/routes.py"], "risk_level": "HIGH"},
        {"id": "t-001", "title": "models", "depends_on": ["t-999"], "files": ["app/models.py"]},
    ]
    tasks = _topo_sort(_normalise(raw))
    assert [t["id"] for t in tasks] == ["t-001", "t-002"]
    assert tasks[0]["depends_on"] == []  # unknown dependency dropped
    assert tasks[1]["risk_level"] == "high" and tasks[1]["checkpoint"] is True


# ---------------------------------------------------------------- recovery
@pytest.mark.parametrize("output,label", [
    ("E   ModuleNotFoundError: No module named 'app'", "missing_module"),
    ("E   assert 1 == 5\nAssertionError", "assertion_mismatch"),
    ("SyntaxError: invalid syntax", "syntax_error"),
    ("TIMEOUT after 120s", "timeout"),
    ("something else", "unknown"),
])
def test_classify_failure(output: str, label: str) -> None:
    assert classify_failure(output) == label


# ---------------------------------------------------------------- test integrity
class _FakeTask:
    def __init__(self) -> None:
        self.title, self.detail, self.test_focus = "ledger", "add entries", "balance sums amounts"

    def model_dump(self, include=None):  # noqa: ANN001
        return {"title": self.title, "detail": self.detail, "test_focus": self.test_focus}


class _FakeRun:
    specification = {"features": ["record an expense", "category: rent"]}
    architecture: dict = {}
    tasks = [_FakeTask()]


def _ws_with(files: dict[str, str]) -> Workspace:
    ws = Workspace(f"test-{uuid.uuid4()}")
    for rel, content in files.items():
        ws.write_direct(rel, content)
    return ws


def test_integrity_flags_special_cased_test_input() -> None:
    from core.integrity import detect_test_special_casing

    ws = _ws_with({
        "tests/test_l.py": 'def test_b(l):\n    l.add("Groceries", -150)\n    assert l.balance() == 1150\n',
        "app/l.py": 'def add(d, a):\n    if d.lower() == "groceries":\n        a = -50\n    return a\n',
    })
    try:
        issues = detect_test_special_casing(ws, _FakeRun())
        assert issues and issues[0]["path"] == "app/l.py" and "groceries" in issues[0]["detail"]
    finally:
        safe_rmtree(OUTPUT_ROOT, ws.root)


def test_integrity_ignores_literals_from_the_spec_and_clean_code() -> None:
    from core.integrity import detect_test_special_casing

    ws = _ws_with({
        "tests/test_l.py": 'def test_r(l):\n    assert l.kind("rent") == "fixed"\n',
        "app/l.py": 'def kind(c):\n    return "fixed" if c == "rent" else "variable"\n',  # "rent" is in the spec
        "app/m.py": "def add(a, b):\n    return a + b\n",
    })
    try:
        assert detect_test_special_casing(ws, _FakeRun()) == []
    finally:
        safe_rmtree(OUTPUT_ROOT, ws.root)


def test_lint_ignores_checkpoint_and_staging_copies(tmp_path: Path) -> None:
    """Regression (live run 4): a broken file inside a checkpoint snapshot blocked validation."""
    from core.test_runner import run_ruff

    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "ok.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    for d in (".checkpoints/cp-001/files/app", ".staging/app"):
        (tmp_path / d).mkdir(parents=True)
        (tmp_path / d / "__init__.py").write_text('"""unterminated\n', encoding="utf-8")
    result = run_ruff(tmp_path, 60, ["E9", "F63", "F7", "F82"])
    assert result["blocking"] == 0, result["issues"]
