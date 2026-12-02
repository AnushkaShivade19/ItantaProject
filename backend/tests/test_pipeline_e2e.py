"""
End-to-end tests of the LangGraph SDLC pipeline with a scripted fake LLM.

No network / API key needed: ``BaseAgent.call_groq_json`` is replaced by a
script keyed on the agent name. Real pytest subprocesses run the generated
tests, so the TDD red phase, validation, recovery loop, human checkpoints
and release reporting are all exercised for real.
"""

from __future__ import annotations

import asyncio
import copy
from pathlib import Path
from typing import Any

import pytest
import yaml

from agents.base_agent import BaseAgent
from core import hitl
from core.guardrails import safe_rmtree
from core.orchestrator import Orchestrator
from core.state_manager import RunStatus, state_manager
from core.workspace import OUTPUT_ROOT

BASE_CONFIG = yaml.safe_load((Path(__file__).parent.parent / "config" / "config.yaml").read_text(encoding="utf-8"))

SPEC = {"mode": "spec", "specification": {
    "project_name": "calc", "description": "Tiny calculator library",
    "summary": "A calculator.", "proposed_architecture": "Single Python module.",
    "features": ["add numbers"], "constraints": [], "acceptance_criteria": ["add(2,3)==5"],
    "tech_stack": {"backend": "Python"}}}
ARCH = {"folder_structure": {"name": "calc", "type": "dir", "children": []},
        "apis": [], "db_schema": [], "modules": [{"name": "calc", "responsibility": "math"}]}
PLAN = {"tasks": [{"id": "t-001", "title": "Implement add", "detail": "add(a, b)",
                   "depends_on": [], "files": ["app/calc.py"], "test_focus": "add returns the sum",
                   "risk_level": "low", "checkpoint": False}]}
TEST = {"language": "python", "rationale": "sum",
        "code": "from app.calc import add\n\n\ndef test_add():\n    assert add(2, 3) == 5\n\n\n"
                "def test_add_negative():\n    assert add(-1, 1) == 0\n"}
BUGGY = {"files": [{"path": "app/calc.py", "content": "def add(a: int, b: int) -> int:\n    return a - b\n"}]}
FIXED = {"files": [{"path": "app/calc.py", "content": "def add(a: int, b: int) -> int:\n    return a + b\n"}]}
RECOVERY = {"diagnosis": "add subtracts", "escalate": False,
            "fixes": [{"task_id": "t-001", "target": "code", "feedback": "use + instead of -"}]}


class FakeLLM:
    """Scripted responses per agent; coder answers are consumed in order."""

    def __init__(self, coder_answers: list[dict[str, Any]]) -> None:
        self.coder = list(coder_answers)
        self.calls: list[str] = []

    async def __call__(self, agent: BaseAgent, run_id: str, system_prompt: str,
                       user_prompt: str, extra_messages: Any = None) -> dict[str, Any]:
        self.calls.append(agent.name)
        agent.state.record_llm_call(run_id, agent.name, ok=True)
        return copy.deepcopy({
            "intake": SPEC, "architect": ARCH, "planner": PLAN, "qa": TEST,
            "recovery": RECOVERY,
        }.get(agent.name) or (self.coder.pop(0) if agent.name == "backend_coder" else {}))


def _config(**overrides: Any) -> dict[str, Any]:
    cfg = copy.deepcopy(BASE_CONFIG)
    cfg["retry"].update(max_attempts=1, backoff_seconds=0)
    cfg["validation"].update(run_lint=False, run_type_check=False)
    for section, values in overrides.items():
        cfg.setdefault(section, {}).update(values)
    return cfg


@pytest.fixture()
def run_env(monkeypatch: pytest.MonkeyPatch):
    created: list[str] = []

    def make(coder_answers: list[dict[str, Any]], **cfg_overrides: Any):
        fake = FakeLLM(coder_answers)

        async def patched(self, run_id, system_prompt, user_prompt, extra_messages=None):
            return await fake(self, run_id, system_prompt, user_prompt, extra_messages)

        monkeypatch.setattr(BaseAgent, "call_groq_json", patched)
        run = state_manager.create("build a calculator")
        created.append(run.id)
        return Orchestrator(state=state_manager, config=_config(**cfg_overrides)), run.id, fake

    yield make
    for rid in created:  # keep the real logs/output dirs clean
        safe_rmtree(OUTPUT_ROOT, OUTPUT_ROOT / rid)
        state_manager.delete(rid)


def _go(orch: Orchestrator, run_id: str):
    return asyncio.run(orch.run(run_id))


def test_full_sdlc_with_plan_approval_and_recovery(run_env) -> None:
    orch, rid, fake = run_env([BUGGY, FIXED])

    run = _go(orch, rid)
    assert run.status == RunStatus.awaiting_input
    assert run.pending_approval["kind"] == "plan"          # FR-06
    assert run.pending_approval["payload"]["tasks"][0]["risk_level"] == "low"
    assert "qa" not in fake.calls                           # nothing ran past the gate

    hitl.decide(state_manager, rid, "approve")
    run = _go(orch, rid)

    assert run.status == RunStatus.completed
    task = run.tasks[0]
    assert task.red_phase == "failing_as_expected"          # FR-11 tests failed first
    assert task.test_status == "passed" and task.tests_passed == 2
    assert run.recovery_loops == 1                          # FR-15 recovered from buggy code
    assert fake.calls.count("backend_coder") == 2
    s = run.summary_report                                  # NFR-06
    assert s["tasks"]["completed"] == 1 and s["tests"]["passed"] == 2
    assert s["api_calls"]["total"] == len(fake.calls)
    assert s["human_interventions"] == 1
    root = OUTPUT_ROOT / rid
    for artifact in ("docs/specification.json", "docs/specification.yaml",
                     "docs/implementation_plan.json", "docs/summary_report.md",
                     "docs/activity_log.jsonl", "Dockerfile", "docker-compose.yml"):
        assert (root / artifact).exists(), artifact


def test_code_review_reject_then_approve(run_env) -> None:
    orch, rid, fake = run_env([BUGGY, FIXED], hitl={"plan_approval": False, "code_review": "always"})

    run = _go(orch, rid)
    assert run.pending_approval["kind"] == "code"           # FR-09 diff before write
    change = run.pending_approval["payload"]["changes"][0]
    assert "return a - b" in change["diff"]
    assert not (OUTPUT_ROOT / rid / "app" / "calc.py").exists()  # nothing applied yet

    hitl.decide(state_manager, rid, "reject", "you subtract — use addition")
    run = _go(orch, rid)
    assert run.pending_approval["kind"] == "code"
    assert "return a + b" in run.pending_approval["payload"]["changes"][0]["diff"]

    hitl.decide(state_manager, rid, "approve")
    run = _go(orch, rid)
    assert run.status == RunStatus.completed
    assert run.recovery_loops == 0


def test_escalation_after_exhausted_recovery(run_env) -> None:
    orch, rid, _ = run_env([BUGGY], hitl={"plan_approval": False, "code_review": "never"},
                           retry={"max_recovery_loops": 0})
    run = _go(orch, rid)
    assert run.pending_approval["kind"] == "escalation"
    assert run.pending_approval["payload"]["failing_tasks"][0]["failure_class"] == "assertion_mismatch"

    hitl.decide(state_manager, rid, "accept")
    run = _go(orch, rid)
    assert run.status == RunStatus.completed
    assert run.summary_report["outcome"] == "accepted_with_failures"
    assert run.summary_report["tasks"]["failed"] == 1


def test_abort_discards_staged_changes(run_env) -> None:
    orch, rid, _ = run_env([BUGGY], hitl={"plan_approval": False, "code_review": "always"})
    run = _go(orch, rid)
    assert run.pending_approval["kind"] == "code"
    hitl.abort(state_manager, rid, "changed my mind")
    run = state_manager.get(rid)
    assert run.status == RunStatus.aborted
    assert not (OUTPUT_ROOT / rid / ".staging").exists()
    with pytest.raises(hitl.HITLError):
        hitl.decide(state_manager, rid, "approve")


# ----------------------------------------------------------------------------
# FR-14 security audit
# ----------------------------------------------------------------------------
EVAL_CODE = {"files": [{"path": "app/calc.py",
                        "content": "def add(a: int, b: int) -> int:\n    return eval(f\"{a}+{b}\")\n"}]}
NO_HITL = {"plan_approval": False, "code_review": "never"}


def test_security_audit_fix_loop_resolves_finding(run_env) -> None:
    orch, rid, fake = run_env([EVAL_CODE, FIXED], hitl=NO_HITL)
    run = _go(orch, rid)
    assert run.status == RunStatus.completed
    assert run.security_fix_loops == 1                       # audit sent code back once
    assert fake.calls.count("backend_coder") == 2
    statuses = {f["rule"]: f["status"] for f in run.security_findings}
    assert statuses.get("eval-exec") == "fixed"
    report = run.security_report
    assert report["totals"]["fixed"] == 1 and report["totals"]["open"] == 0
    assert (OUTPUT_ROOT / rid / "docs" / "security_report.md").exists()
    assert run.summary_report["security_audit"]["fixed"] == 1


def test_security_escalation_accept_risk(run_env) -> None:
    orch, rid, _ = run_env([EVAL_CODE], hitl=NO_HITL, security={"max_fix_loops": 0})
    run = _go(orch, rid)
    assert run.pending_approval["kind"] == "security"
    assert run.pending_approval["payload"]["findings"][0]["severity"] == "high"
    hitl.decide(state_manager, rid, "accept", "internal tool, inputs are trusted ints")
    run = _go(orch, rid)
    assert run.status == RunStatus.completed
    assert [f["status"] for f in run.security_findings] == ["accepted_risk"]
    assert "accepted by human" in run.security_findings[0]["resolution"]


# ----------------------------------------------------------------------------
# FR-17 checkpoints + rollback
# ----------------------------------------------------------------------------
def test_rollback_to_last_passing_and_resume_from_earlier(run_env) -> None:
    orch, rid, fake = run_env([FIXED, FIXED], hitl=NO_HITL)
    run = _go(orch, rid)
    assert run.status == RunStatus.completed
    labels = [c["label"] for c in run.checkpoints]
    assert "failing tests written (red)" in labels and "validation passed" in labels
    assert any(c["passing"] for c in run.checkpoints)

    root = OUTPUT_ROOT / rid
    (root / "app" / "calc.py").write_text("def add(a, b):\n    return 0\n", encoding="utf-8")
    (root / "app" / "junk.py").write_text("x = 1\n", encoding="utf-8")

    res = hitl.rollback(state_manager, rid)                   # default → last passing
    assert res["checkpoint"]["passing"] is True
    assert "a + b" in (root / "app" / "calc.py").read_text(encoding="utf-8")
    assert not (root / "app" / "junk.py").exists()
    run = state_manager.get(rid)
    assert run.status == RunStatus.aborted and run.rolled_back_to == res["checkpoint"]["id"]

    # roll back further to the red-phase checkpoint and resume from there
    red_cp = next(c for c in run.checkpoints if c["stage"] == "qa")
    hitl.rollback(state_manager, rid, red_cp["id"], resume=True)
    assert not (root / "app" / "calc.py").exists()           # code did not exist yet
    run = _go(orch, rid)
    assert run.status == RunStatus.completed
    assert fake.calls.count("backend_coder") == 2            # implementation re-done
    assert run.tasks[0].test_status == "passed"


def test_escalation_rollback_decision(run_env) -> None:
    orch, rid, _ = run_env([BUGGY], hitl=NO_HITL, retry={"max_recovery_loops": 0})
    run = _go(orch, rid)
    assert run.pending_approval["kind"] == "escalation"
    hitl.decide(state_manager, rid, "rollback")
    run = state_manager.get(rid)
    assert run.status == RunStatus.aborted
    assert run.rolled_back_to is not None
    assert run.pending_approval is None


def test_rollback_refused_without_checkpoints(run_env) -> None:
    _, rid, _ = run_env([])
    with pytest.raises(hitl.HITLError):
        hitl.rollback(state_manager, rid)


# ----------------------------------------------------------------------------
# Free tier: stop recovery early when it makes no progress (saves quota)
# ----------------------------------------------------------------------------
def test_recovery_escalates_early_on_stagnation(run_env) -> None:
    orch, rid, fake = run_env([BUGGY, BUGGY, BUGGY, BUGGY], hitl=NO_HITL,
                              retry={"max_recovery_loops": 5, "stagnation_loops": 2})
    run = _go(orch, rid)
    assert run.pending_approval["kind"] == "escalation"
    assert "no progress" in run.pending_approval["payload"]["reason"]
    assert run.recovery_loops == 2                     # stopped before the 5-loop budget
    assert fake.calls.count("backend_coder") == 3      # initial + 2 fixes, not 6


# ----------------------------------------------------------------------------
# Test integrity: code that games its tests must not pass validation
# ----------------------------------------------------------------------------
GAMED = {"files": [{"path": "app/calc.py", "content":
                    "def add(a: int, b: int) -> int:\n"
                    "    # special adjustment to satisfy the test expectations\n"
                    "    return a + b\n"}]}


def test_gamed_code_fails_validation_and_is_fixed(run_env) -> None:
    orch, rid, fake = run_env([GAMED, FIXED], hitl=NO_HITL)
    run = _go(orch, rid)
    assert run.status == RunStatus.completed
    assert run.recovery_loops == 1                      # tests passed, but integrity check failed
    assert run.metrics["validation_history"] == [2, 2]  # 2/2 tests both times — only integrity differed
    assert run.tasks[0].failure_class == "test_gaming"
    assert not (run.test_results or {}).get("integrity")
