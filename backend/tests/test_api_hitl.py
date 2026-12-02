"""API tests for the human-in-the-loop endpoints (no LLM calls are made)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

import server
from core.guardrails import safe_rmtree
from core.state_manager import state_manager
from core.workspace import OUTPUT_ROOT


@pytest.fixture()
def client_and_run():
    client = TestClient(server.app)
    run_id = client.post("/api/runs", json={"spec_input": "api test"}).json()["run"]["id"]
    yield client, run_id
    safe_rmtree(OUTPUT_ROOT, OUTPUT_ROOT / run_id) if (OUTPUT_ROOT / run_id).exists() else None
    state_manager.delete(run_id)


def test_pipeline_lists_all_sdlc_nodes(client_and_run) -> None:
    client, _ = client_and_run
    names = [n["name"] for n in client.get("/api/pipeline").json()]
    assert names[0] == "intake" and names[-1] == "release"
    assert {"plan_review", "code_review", "recovery"} <= set(names)


def test_decision_requires_pending_checkpoint(client_and_run) -> None:
    client, run_id = client_and_run
    r = client.post(f"/api/runs/{run_id}/decision", json={"decision": "approve"})
    assert r.status_code == 409


def test_invalid_decision_rejected(client_and_run) -> None:
    client, run_id = client_and_run
    state_manager.request_approval(run_id, "plan", "review", {"tasks": []})
    r = client.post(f"/api/runs/{run_id}/decision", json={"decision": "accept"})
    assert r.status_code == 409 and "invalid decision" in r.json()["detail"]
    # start is refused while a human decision is pending
    assert client.post(f"/api/runs/{run_id}/start").status_code == 409


def test_abort_and_summary(client_and_run) -> None:
    client, run_id = client_and_run
    assert client.post(f"/api/runs/{run_id}/abort").status_code == 200
    assert state_manager.get(run_id).status.value == "aborted"
    assert client.post(f"/api/runs/{run_id}/abort").status_code == 409
    summary = client.get(f"/api/runs/{run_id}/summary").json()
    assert summary["status"] == "aborted"
    assert {"tasks", "files_generated", "tests", "api_calls"} <= set(summary)


def test_file_endpoint_blocks_traversal(client_and_run) -> None:
    client, run_id = client_and_run
    r = client.get(f"/api/runs/{run_id}/file", params={"path": "../../server.py"})
    assert r.status_code == 400


def test_checkpoint_endpoints(client_and_run) -> None:
    client, run_id = client_and_run
    body = client.get(f"/api/runs/{run_id}/checkpoints").json()
    assert body == {"checkpoints": [], "last_passing": None, "rolled_back_to": None}
    r = client.post(f"/api/runs/{run_id}/rollback", json={})
    assert r.status_code == 409 and "no checkpoints" in r.json()["detail"]
    names = [n["name"] for n in client.get("/api/pipeline").json()]
    assert names.index("validator") < names.index("security_audit") < names.index("release")
