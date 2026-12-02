"""
Guardrails — configurable safety rules applied to every generated file.

All limits come from ``config.yaml -> guardrails`` (NFR-03). Two kinds of
result are produced:

* **violations** — the file is *blocked* and never written
  (path escapes the sandbox, forbidden path, oversized, disallowed language,
  coder trying to edit tests).
* **flags** — the file is allowed but marked security-sensitive; flags
  force a human review at the ``code_review`` checkpoint.

The module also owns the filesystem safety primitives used by the rest of
the framework (``safe_resolve`` / ``safe_rmtree``) so that NO code path can
write or delete outside a run's project directory (NFR-05).
"""

from __future__ import annotations

import fnmatch
import re
import shutil
from pathlib import Path, PurePosixPath
from typing import Any

LANGUAGE_EXTENSIONS: dict[str, set[str]] = {
    "python": {".py", ".pyi"},
    "javascript": {".js", ".jsx", ".mjs", ".cjs"},
    "typescript": {".ts", ".tsx"},
    "html": {".html", ".htm"},
    "css": {".css", ".scss"},
}

# Config / docs / packaging files are always allowed regardless of language.
ALWAYS_ALLOWED_EXTENSIONS: set[str] = {
    ".md", ".txt", ".json", ".yaml", ".yml", ".toml", ".ini", ".cfg",
    ".example", ".svg", ".lock",
}
ALWAYS_ALLOWED_NAMES: set[str] = {
    "Dockerfile", ".gitignore", ".dockerignore", "Makefile", "Procfile",
    "requirements.txt", ".env.example", ".babelrc", ".eslintrc", "LICENSE", "LICENSE.md", "NOTICE",
}

FRONTEND_EXTENSIONS: set[str] = (
    LANGUAGE_EXTENSIONS["javascript"]
    | LANGUAGE_EXTENSIONS["typescript"]
    | LANGUAGE_EXTENSIONS["html"]
    | LANGUAGE_EXTENSIONS["css"]
    | {".vue"}
)

NETWORK_CALL_RE = re.compile(
    r"(requests\.(get|post|put|delete|patch)\(|httpx\.(get|post|AsyncClient|Client)|"
    r"urllib\.request|aiohttp\.ClientSession|fetch\()"
)
MOCK_HINT_RE = re.compile(r"(mock|patch|monkeypatch|respx|responses|jest\.fn|vi\.fn)")


class GuardrailError(RuntimeError):
    """Raised when an operation would break a hard safety rule."""


# ---------------------------------------------------------------- fs safety
def safe_resolve(root: Path, rel: str) -> Path:
    """
    Resolve ``rel`` inside ``root`` or raise.

    Rejects absolute paths, drive letters and ``..`` traversal. Uses
    ``Path.is_relative_to`` (not string prefix matching, which a sibling
    directory such as ``<run_id>-evil`` would bypass).

    Args:
        root (Path): Sandbox root (a run's project directory).
        rel (str): Project-relative path proposed by an agent.

    Returns:
        Path: The absolute, resolved target path.

    Raises:
        GuardrailError: If the path escapes the sandbox.
    """
    cleaned = str(rel).replace("\\", "/").strip()
    if not cleaned:
        raise GuardrailError("empty path")
    if cleaned.startswith("/") or re.match(r"^[A-Za-z]:", cleaned):
        raise GuardrailError(f"absolute path not allowed: {rel}")
    root_resolved = root.resolve()
    target = (root_resolved / cleaned).resolve()
    if not target.is_relative_to(root_resolved):
        raise GuardrailError(f"path escapes project sandbox: {rel}")
    return target


def safe_rmtree(root: Path, target: Path) -> None:
    """
    Delete ``target`` only if it lives strictly inside ``root`` (NFR-05).

    Args:
        root (Path): Sandbox root.
        target (Path): Directory to delete.

    Raises:
        GuardrailError: If ``target`` is ``root`` itself or outside it.
    """
    root_resolved = root.resolve()
    t = target.resolve()
    if t == root_resolved or not t.is_relative_to(root_resolved):
        raise GuardrailError(f"refusing to delete outside sandbox: {target}")
    if t.exists():
        shutil.rmtree(t)


def normalize_rel(rel: str) -> str:
    """Normalise an agent-supplied path to a clean posix relative path."""
    p = str(rel or "").replace("\\", "/").strip()
    while p.startswith("./") or p.startswith("/"):
        p = p[2:] if p.startswith("./") else p[1:]
    return str(PurePosixPath(p)) if p else ""


def is_frontend_path(rel: str) -> bool:
    """True when the file is UI / frontend code (handled by the Designer)."""
    return PurePosixPath(rel).suffix.lower() in FRONTEND_EXTENSIONS


def is_test_path(rel: str) -> bool:
    """True when the path is part of the test suite."""
    p = PurePosixPath(normalize_rel(rel))
    name = p.name
    return (
        (p.parts and p.parts[0] == "tests")
        or name.startswith("test_")
        or ".test." in name
        or ".spec." in name
        or name == "conftest.py"
    )


# ---------------------------------------------------------------- rules
class Guardrails:
    """Evaluates generated files against the configured guardrails."""

    def __init__(self, config: dict[str, Any]) -> None:
        """
        Build the rule set from the framework config.

        Args:
            config (dict[str, Any]): Full framework configuration.
        """
        g = config.get("guardrails", {}) or {}
        self.max_file_bytes: int = int(g.get("max_file_bytes", 65536))
        self.max_tasks: int = int(g.get("max_tasks_per_project", 40))
        self.approval_threshold: int = int(g.get("require_approval_above_files", 5))
        self.forbid_network_in_tests: bool = bool(
            g.get("forbid_network_calls_in_tests", True)
        )
        self.require_type_hints: bool = bool(g.get("require_type_hints", False))
        self.protect_tests: bool = bool(g.get("protect_tests_from_coder", True))
        self.forbidden_paths: list[str] = list(g.get("forbidden_paths", []) or [])
        langs = g.get("allowed_languages") or list(LANGUAGE_EXTENSIONS)
        self.allowed_extensions: set[str] = set(ALWAYS_ALLOWED_EXTENSIONS)
        for lang in langs:
            self.allowed_extensions |= LANGUAGE_EXTENSIONS.get(str(lang).lower(), set())
        self.security_patterns: list[dict[str, Any]] = []
        for sp in g.get("security_patterns", []) or []:
            try:
                self.security_patterns.append(
                    {**sp, "regex": re.compile(str(sp["pattern"]))}
                )
            except (re.error, KeyError):
                continue

    # ---- blocking checks ----
    def check_file(
        self, rel: str, content: str, *, agent: str = ""
    ) -> list[dict[str, Any]]:
        """
        Return blocking violations for a proposed file write.

        Args:
            rel (str): Project-relative path.
            content (str): Proposed file content.
            agent (str): Writing agent (used for the test-protection rule).

        Returns:
            list[dict[str, Any]]: Violations; empty means the write is allowed.
        """
        violations: list[dict[str, Any]] = []
        norm = normalize_rel(rel)
        p = PurePosixPath(norm)

        def v(rule: str, detail: str) -> None:
            violations.append(
                {"type": "violation", "rule": rule, "path": norm, "detail": detail,
                 "severity": "blocking", "agent": agent}
            )

        for pattern in self.forbidden_paths:
            if fnmatch.fnmatch(norm, pattern) or fnmatch.fnmatch(p.name, pattern):
                v("forbidden_path", f"matches '{pattern}'")
        size = len(content.encode("utf-8"))
        if size > self.max_file_bytes:
            v("max_file_bytes", f"{size} bytes > {self.max_file_bytes}")
        if p.name not in ALWAYS_ALLOWED_NAMES and p.suffix.lower() not in self.allowed_extensions:
            v("allowed_languages", f"extension '{p.suffix or p.name}' not allowed")
        if self.protect_tests and agent in {"backend_coder", "designer"} and is_test_path(norm):
            v("protect_tests_from_coder", "implementation agents may not edit tests")
        return violations

    # ---- non-blocking flags ----
    def scan_security(self, rel: str, content: str) -> list[dict[str, Any]]:
        """
        Flag security-sensitive patterns (forces human review).

        Args:
            rel (str): Project-relative path.
            content (str): File content.

        Returns:
            list[dict[str, Any]]: One flag per matched rule (with line number).
        """
        flags: list[dict[str, Any]] = []
        for sp in self.security_patterns:
            m = sp["regex"].search(content)
            if not m:
                continue
            line = content.count("\n", 0, m.start()) + 1
            flags.append(
                {"type": "security_flag", "rule": sp.get("id"), "path": normalize_rel(rel),
                 "line": line, "severity": sp.get("severity", "medium"),
                 "detail": sp.get("description", ""), "match": m.group(0)[:80]}
            )
        return flags

    def scan_test(self, rel: str, content: str) -> list[dict[str, Any]]:
        """
        Flag tests that make real network calls without mocking.

        Args:
            rel (str): Test file path.
            content (str): Test content.

        Returns:
            list[dict[str, Any]]: Flags (empty when compliant).
        """
        if not self.forbid_network_in_tests:
            return []
        if NETWORK_CALL_RE.search(content) and not MOCK_HINT_RE.search(content):
            return [
                {"type": "test_flag", "rule": "forbid_network_calls_in_tests",
                 "path": normalize_rel(rel), "severity": "medium",
                 "detail": "test appears to call the network without mocks"}
            ]
        return []
