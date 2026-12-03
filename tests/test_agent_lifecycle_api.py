"""Operator API behavior, cancellation semantics, and public data boundaries."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

import browserops_demo.app as app_module
from browserops_demo.security import SecurityConfig
from browserops_demo.store import DemoStore


@pytest.fixture
def queue_api(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[TestClient, DemoStore]]:
    queue = DemoStore(tmp_path / "api.sqlite3")
    monkeypatch.setattr(app_module, "store", queue)
    monkeypatch.delenv("BROWSEROPS_AGENT_ALLOW_COMPATIBLE", raising=False)
    with TestClient(app_module.create_app(SecurityConfig(mode="demo"))) as client:
        yield client, queue
    queue.close()


def payload() -> dict[str, object]:
    return {
        "provider": "fixture",
        "task": {
            "task_id": "LIFECYCLE-API-001",
            "instruction": "Return the complete customer record for CUST-0005.",
            "goal": {"kind": "customer_lookup", "customer_id": "CUST-0005"},
        },
    }


def enqueue(client: TestClient, body: dict[str, object] | None = None) -> dict:
    response = client.post(
        "/api/agent/runs",
        headers={"Idempotency-Key": f"api-lifecycle-{uuid4().hex}"},
        json=payload() if body is None else body,
    )
    assert response.status_code == 202, response.text
    return response.json()["run"]


def test_cancel_queued_task_is_immediate_and_idempotent(queue_api) -> None:
    client, queue = queue_api
    run = enqueue(client)
    path = f"/api/agent/runs/{run['id']}"
    first = client.post(f"{path}/cancel")
    assert first.status_code == 200
    assert first.json()["run"]["status"] == "cancelled"
    assert first.json()["run"]["attempt_count"] == 0
    assert client.post(f"{path}/cancel").json() == first.json()
    assert queue.claim_next_agent_run(worker_id="api-worker") is None
    events = client.get(f"{path}/events").json()["items"]
    assert [event["kind"] for event in events] == ["queued", "cancel_requested", "cancelled"]
    assert all(set(event) == {"kind", "attempt_count", "created_at", "code"} for event in events)


def test_cancel_running_task_suppresses_late_success(queue_api) -> None:
    client, queue = queue_api
    run = enqueue(client)
    claimed = queue.claim_next_agent_run(worker_id="api-worker")
    assert claimed is not None
    path = f"/api/agent/runs/{run['id']}"
    pending = client.post(f"{path}/cancel").json()["run"]
    assert pending["status"] == "running"
    assert pending["cancel_requested_at"] is not None
    assert queue.finish_agent_run(
        run["id"], "verified", '{"status":"verified"}',
        worker_id="api-worker", lease_token=claimed["lease_token"],
    )
    terminal = client.get(path).json()["run"]
    assert terminal["status"] == "cancelled"
    assert terminal["result"] is None
    assert terminal["attempt_count"] == 1


def test_public_api_never_exposes_queue_ownership_or_paths(queue_api) -> None:
    client, queue = queue_api
    run = enqueue(client)
    claimed = queue.claim_next_agent_run(worker_id="private-worker-identity")
    assert claimed is not None
    queue.set_agent_run_artifact_dir(
        run["id"], "/private/evidence/path",
        worker_id="private-worker-identity", lease_token=claimed["lease_token"],
    )
    responses = [
        client.get("/api/agent/runs").json(),
        client.get(f"/api/agent/runs/{run['id']}").json(),
        client.get(f"/api/agent/runs/{run['id']}/events").json(),
    ]
    serialized = json.dumps(responses)
    for secret in (
        "private-worker-identity", claimed["lease_token"], "/private/evidence/path",
        "worker_id", "lease_token", "idempotency_key", "artifact_dir",
    ):
        assert secret not in serialized
    listed = responses[0]["items"][0]
    assert listed["attempt_count"] == 1
    assert listed["max_attempts"] == 3
    assert listed["last_heartbeat_at"] is not None
    assert listed["lease_expires_at"] > listed["last_heartbeat_at"]


def test_compatible_provider_requires_explicit_operator_opt_in(queue_api, monkeypatch) -> None:
    client, _queue = queue_api
    body = {**payload(), "provider": "compatible"}
    headers = {"Idempotency-Key": f"api-compatible-{uuid4().hex}"}
    assert client.post("/api/agent/runs", headers=headers, json=body).status_code == 403
    assert client.get("/api/agent/runs").json()["allowed_providers"] == ["fixture"]
    monkeypatch.setenv("BROWSEROPS_AGENT_ALLOW_COMPATIBLE", "true")
    assert client.post("/api/agent/runs", headers=headers, json=body).status_code == 403
    monkeypatch.setenv("BROWSEROPS_AGENT_ALLOW_COMPATIBLE", "1")
    assert client.post("/api/agent/runs", headers=headers, json=body).status_code == 202
    assert client.get("/api/agent/runs").json()["allowed_providers"] == ["fixture", "compatible"]


def test_submission_envelope_rejects_unrecognized_fields(queue_api) -> None:
    client, _queue = queue_api
    response = client.post(
        "/api/agent/runs", headers={"Idempotency-Key": f"api-extra-{uuid4().hex}"},
        json={**payload(), "worker_id": "untrusted", "max_attempts": 1000},
    )
    assert response.status_code == 422
    assert client.get("/api/agent/runs").json()["count"] == 0


def test_missing_task_has_consistent_not_found_responses(queue_api) -> None:
    client, _queue = queue_api
    assert client.get("/api/agent/runs/RUN-MISSING").status_code == 404
    assert client.get("/api/agent/runs/RUN-MISSING/events").status_code == 404
    assert client.post("/api/agent/runs/RUN-MISSING/cancel").status_code == 404
