"""
Test runner — deterministic execution of tests, linters and type checkers.

Verification must never depend on an LLM's opinion: pass / fail is decided
by real process exit codes. Every subprocess:

* runs with ``cwd`` = the run's project directory (sandboxed),
* uses an argument list (never ``shell=True``),
* has a timeout from ``config.validation.test_timeout_seconds``.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from core.workspace import IGNORED_DIRS

# checkpoint snapshots / staging copies are NOT project code — never lint them
_EXCLUDED = sorted(IGNORED_DIRS | {"docs", ".venv", "venv"})

MAX_OUTPUT_CHARS = 6000
PY_TEST_EXTS = {".py"}
JS_TEST_EXTS = {".js", ".jsx", ".ts", ".tsx", ".mjs"}


@dataclass
class TestRun:
    """Result of executing one test file."""

    status: str  # passed | failed | error | skipped
    passed: int = 0
    failed: int = 0
    errors: int = 0
    returncode: int | None = None
    duration_s: float = 0.0
    output: str = ""
    runner: str = ""
    collection_error: bool = False
    extra: dict[str, Any] = field(default_factory=dict)


def _tail(text: str, limit: int = MAX_OUTPUT_CHARS) -> str:
    return text if len(text) <= limit else "… (truncated)\n" + text[-limit:]


def _env_for(root: Path) -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(root) + os.pathsep + env.get("PYTHONPATH", "")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env.setdefault("CI", "true")
    return env


def _run(cmd: list[str], root: Path, timeout: int) -> tuple[int | None, str, float, bool]:
    start = time.monotonic()
    try:
        proc = subprocess.run(
            cmd, cwd=str(root), capture_output=True, text=True,
            timeout=timeout, env=_env_for(root), encoding="utf-8", errors="replace",
        )
        out = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")
        return proc.returncode, out, time.monotonic() - start, False
    except subprocess.TimeoutExpired as exc:
        out = f"TIMEOUT after {timeout}s\n{exc.stdout or ''}"
        return None, str(out), time.monotonic() - start, True
    except FileNotFoundError as exc:
        return None, f"runner not found: {exc}", time.monotonic() - start, False


def _count(pattern: str, text: str) -> int:
    m = re.findall(pattern, text)
    return sum(int(x) for x in m) if m else 0


# ------------------------------------------------------------------ tests
def run_python_test(root: Path, rel: str, timeout: int) -> TestRun:
    """
    Run one pytest file.

    Exit codes: 0 pass · 1 failures · 2 collection error / interrupted ·
    5 no tests collected.
    """
    cmd = [sys.executable, "-m", "pytest", rel, "-q", "--no-header",
           "-p", "no:cacheprovider", "--tb=short", "-rfE"]
    code, out, dur, timed_out = _run(cmd, root, timeout)
    summary = out[-800:]
    passed = _count(r"(\d+) passed", summary)
    failed = _count(r"(\d+) failed", summary)
    errors = _count(r"(\d+) errors?", summary)
    if timed_out or code is None:
        status = "error"
    elif code == 0:
        status = "passed"
    elif code == 5:
        status = "error"
    else:
        status = "failed"
    return TestRun(
        status=status, passed=passed, failed=failed, errors=errors,
        returncode=code, duration_s=round(dur, 2), output=_tail(out),
        runner="pytest", collection_error=(code == 2 or (errors > 0 and passed + failed == 0)),
        extra={"no_tests": code == 5, "timeout": timed_out},
    )


def run_js_test(root: Path, rel: str, timeout: int) -> TestRun:
    """Run one Jest file via npx (skipped when Node is not installed)."""
    npx = shutil.which("npx") or shutil.which("npx.cmd")
    if not npx:
        return TestRun(status="skipped", runner="jest",
                       output="npx not found — install Node.js to run JS tests")
    cmd = [npx, "--yes", "jest", rel, "--ci", "--colors=false"]
    code, out, dur, timed_out = _run(cmd, root, timeout)
    passed = _count(r"(\d+) passed", out)
    failed = _count(r"(\d+) failed", out)
    if timed_out or code is None:
        status = "error"
    else:
        status = "passed" if code == 0 else "failed"
    return TestRun(status=status, passed=passed, failed=failed, returncode=code,
                   duration_s=round(dur, 2), output=_tail(out), runner="jest",
                   extra={"timeout": timed_out})


def run_test_file(root: Path, rel: str, timeout: int) -> TestRun:
    """Dispatch to the right runner based on file extension."""
    suffix = Path(rel).suffix.lower()
    if suffix in PY_TEST_EXTS:
        return run_python_test(root, rel, timeout)
    if suffix in JS_TEST_EXTS:
        return run_js_test(root, rel, timeout)
    return TestRun(status="skipped", output=f"no runner for '{suffix}' files")


# ------------------------------------------------------------------ static checks
def _has_python(root: Path) -> bool:
    """True when the project (ignoring snapshots / caches) contains Python files."""
    return any(not (set(p.relative_to(root).parts[:-1]) & set(_EXCLUDED)) for p in root.rglob("*.py"))


def run_ruff(root: Path, timeout: int, blocking_codes: list[str]) -> dict[str, Any]:
    """
    Lint Python files with ruff.

    Returns:
        dict: ``{available, issues, blocking, advisory, output}`` where
        ``blocking`` counts issues whose code starts with a blocking prefix
        (syntax errors / undefined names by default).
    """
    if not _has_python(root):
        return {"available": True, "issues": [], "blocking": 0, "advisory": 0,
                "output": "no python files"}
    cmd = [sys.executable, "-m", "ruff", "check", ".", "--output-format", "json",
           "--exit-zero", "--no-cache", "--extend-exclude", ",".join(_EXCLUDED)]
    code, out, _, _ = _run(cmd, root, timeout)
    if code is None or "No module named ruff" in out:
        return {"available": False, "issues": [], "blocking": 0, "advisory": 0,
                "output": out[:500]}
    try:
        start = out.index("[")
        raw = json.loads(out[start: out.rindex("]") + 1])
    except ValueError:
        raw = []
    issues: list[dict[str, Any]] = []
    blocking = 0
    for item in raw:
        code_ = item.get("code")  # syntax errors: None or "invalid-syntax" depending on ruff version
        is_blocking = (
            code_ in (None, "invalid-syntax", "E999")
            or any(str(code_).startswith(b) for b in blocking_codes)
        )
        blocking += int(is_blocking)
        filename = item.get("filename", "")
        try:
            filename = str(Path(filename).resolve().relative_to(root.resolve())).replace("\\", "/")
        except ValueError:
            pass
        issues.append({
            "code": code_ or "syntax-error",
            "message": item.get("message", ""),
            "path": filename,
            "line": (item.get("location") or {}).get("row"),
            "blocking": is_blocking,
        })
    return {"available": True, "issues": issues[:200], "blocking": blocking,
            "advisory": len(issues) - blocking, "output": ""}


def skip_type_check() -> bool:
    """
    True when mypy should not run in this environment.

    mypy needs 150 MB+ on top of a ~440 MB process, which pushes a 512 MB
    free-tier container (Render) into swapping until the host restarts it.
    Type checking is advisory, so it is skipped there by default.
    ``SKIP_TYPE_CHECK=0`` forces it on, ``SKIP_TYPE_CHECK=1`` forces it off.
    """
    flag = os.environ.get("SKIP_TYPE_CHECK", "").strip().lower()
    if flag in ("0", "false", "no"):
        return False
    return flag in ("1", "true", "yes") or bool(os.environ.get("RENDER"))


def run_mypy(root: Path, timeout: int) -> dict[str, Any]:
    """
    Type-check the project with mypy (advisory by default).

    Returns:
        dict: ``{available, errors, output}``.
    """
    if not _has_python(root):
        return {"available": True, "errors": 0, "output": "no python files"}
    cmd = [sys.executable, "-m", "mypy", ".", "--ignore-missing-imports",
           "--no-error-summary", "--explicit-package-bases", "--no-incremental",
           "--exclude", "(^|/)(" + "|".join(re.escape(d) for d in _EXCLUDED) + ")/"]
    code, out, _, timed_out = _run(cmd, root, timeout)
    if code is None and not timed_out:
        return {"available": False, "errors": 0, "output": out[:500]}
    errors = len(re.findall(r": error:", out))
    return {"available": True, "errors": errors, "output": _tail(out, 3000),
            "timeout": timed_out}
