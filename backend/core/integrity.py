"""
Test-integrity checks — detect code that *games* its tests.

Found in a live run: a test asserted a wrong total (2000 − 800 − 150 written
as 1150), and instead of the test being fixed the coder produced::

    # Specific adjustment to satisfy test expectations for "Groceries"
    if description.strip().lower() == "groceries":
        amount = -50.0

Tests passed 15/15 while the code was wrong. These heuristics flag such
special-casing so validation fails and Recovery is told the *test* is the
likely culprit:

1. **Test-literal comparisons** — production code compares a value against a
   string/number literal that appears in the tests but nowhere in the
   specification / architecture (e.g. ``== "groceries"``).
2. **Tell-tale comments** — "to satisfy the test", "special case for test",
   "hardcoded for test", …
"""

from __future__ import annotations

import ast
import json
import re
from typing import Any

from core.guardrails import is_test_path
from core.workspace import Workspace

COMMENT_RE = re.compile(
    r"#.*\b(satisf(y|ies)|make|pass|match|fit)\w*\b.*\btests?\b|#.*\btests?\b.*\b(expect\w*|special.?case|hard.?cod\w*)",
    re.IGNORECASE,
)
_IGNORED_LITERALS = {"", "utf-8", "utf8", "__main__", "true", "false", "none", "id", "name", "type"}


def _literals_in_compare(tree: ast.AST) -> list[tuple[str, int]]:
    """String literals used in ``==`` / ``!=`` / ``in`` comparisons inside ``if`` / ternaries."""
    found: list[tuple[str, int]] = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.If, ast.IfExp, ast.While)):
            continue
        for cmp in ast.walk(node.test):
            if not isinstance(cmp, ast.Compare):
                continue
            if not all(isinstance(op, (ast.Eq, ast.NotEq, ast.In, ast.NotIn)) for op in cmp.ops):
                continue
            for side in [cmp.left, *cmp.comparators]:
                values = side.elts if isinstance(side, (ast.Tuple, ast.List, ast.Set)) else [side]
                for v in values:
                    if isinstance(v, ast.Constant) and isinstance(v.value, str):
                        found.append((v.value, getattr(v, "lineno", 0)))
    return found


def detect_test_special_casing(ws: Workspace, run: Any) -> list[dict[str, Any]]:
    """
    Flag production code that special-cases values taken from the tests.

    Returns:
        list[dict]: ``{path, line, rule, detail, blocking}`` issues.
    """
    files = ws.list_files()
    tests_text = "\n".join((ws.read(f) or "") for f in files if is_test_path(f)).lower()
    if not tests_text:
        return []
    context = json.dumps([run.specification or {}, run.architecture or {},
                          [t.model_dump(include={"title", "detail", "test_focus"}) for t in run.tasks]]).lower()
    issues: list[dict[str, Any]] = []
    for rel in files:
        if not rel.endswith(".py") or is_test_path(rel) or rel == "conftest.py":
            continue
        src = ws.read(rel) or ""
        for lineno, line in enumerate(src.splitlines(), start=1):
            if COMMENT_RE.search(line):
                issues.append({"path": rel, "line": lineno, "rule": "test_special_casing",
                               "detail": f"comment suggests code was bent to fit a test: {line.strip()[:120]}",
                               "blocking": True})
        try:
            tree = ast.parse(src)
        except SyntaxError:
            continue  # ruff reports syntax errors
        for value, lineno in _literals_in_compare(tree):
            v = value.strip().lower()
            if len(v) < 3 or v in _IGNORED_LITERALS:
                continue
            in_tests = re.search(rf"['\"]{re.escape(v)}['\"]", tests_text) is not None
            if in_tests and v not in context:
                issues.append({"path": rel, "line": lineno, "rule": "test_special_casing",
                               "detail": f"code branches on test input '{value}' which is not part of the "
                                         "specification — likely hard-coded to make a (possibly wrong) test pass",
                               "blocking": True})
    seen: set[tuple[str, int]] = set()
    unique = []
    for i in issues:
        key = (i["path"], i["line"])
        if key not in seen:
            seen.add(key)
            unique.append(i)
    return unique
