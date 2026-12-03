from __future__ import annotations

import json
import socket
import threading
import time
from collections.abc import Iterator
from uuid import uuid4

import pytest
import uvicorn
from fastapi.testclient import TestClient

from browserops_agent.worker import process_one_run
from browserops_demo.app import create_app
from browserops_demo.security import SecurityConfig
from browserops_demo.store import DemoStore, store


@pytest.fixture(autouse=True)
def explicit_demo_worker_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BROWSEROPS_AUTH_MODE", "demo")

app = create_app(SecurityConfig(mode="demo"))

client = TestClient(app)


@pytest.fixture
def demo_server() -> Iterator[str]:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if server.started:
            break
        if not thread.is_alive():
            sock.close()
            raise RuntimeError("demo server stopped before startup")
        time.sleep(0.05)
    if not server.started:
        server.should_exit = True
        thread.join(timeout=3)
        sock.close()
        raise RuntimeError("demo server did not start")
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=5)
        sock.close()


def _payload(task_id: str = "QUEUE-CUSTOMER-001") -> dict[str, object]:
    return {
        "provider": "fixture",
        "task": {
            "task_id": task_id,
            "instruction": "Find customer CUST-0005 and return its complete record.",
            "goal": {"kind": "customer_lookup", "customer_id": "CUST-0005"},
        },
    }


def test_agent_run_submission_is_queued_and_idempotent() -> None:
    key = f"queue-idem-{uuid4().hex}"
    first = client.post(
        "/api/agent/runs",
        headers={"Idempotency-Key": key},
        json=_payload(),
    )
    second = client.post(
        "/api/agent/runs",
        headers={"Idempotency-Key": key},
        json=_payload(),
    )

    assert first.status_code == second.status_code == 202
    assert first.json()["created"] is True
    assert second.json()["created"] is False
    assert first.json()["run"]["id"] == second.json()["run"]["id"]
    assert first.json()["run"]["status"] == "queued"
    assert client.get(f"/api/agent/runs/{first.json()['run']['id']}").status_code == 200


def test_agent_run_idempotency_conflict_and_task_validation() -> None:
    key = f"queue-conflict-{uuid4().hex}"
    first = client.post(
        "/api/agent/runs", headers={"Idempotency-Key": key}, json=_payload()
    )
    changed = _payload("QUEUE-CUSTOMER-002")
    conflict = client.post(
        "/api/agent/runs", headers={"Idempotency-Key": key}, json=changed
    )
    invalid = client.post(
        "/api/agent/runs",
        headers={"Idempotency-Key": f"queue-invalid-{uuid4().hex}"},
        json={
            "provider": "fixture",
            "task": {
                "task_id": "BAD",
                "instruction": "Try to delete a record.",
                "goal": {"kind": "delete_customer", "customer_id": "CUST-0005"},
            },
        },
    )
    assert first.status_code == 202
    assert conflict.status_code == 409
    assert invalid.status_code == 422


def test_agent_run_history_is_persistent(tmp_path) -> None:
    db = tmp_path / "queue.sqlite3"
    first = DemoStore(db)
    run, created = first.create_agent_run(
        run_id="RUN-PERSIST-001",
        task_id="PERSIST-001",
        task_json=json.dumps(_payload("PERSIST-001")["task"]),
        provider="fixture",
        idempotency_key="persist-agent-run-001",
    )
    assert created is True
    first.close()

    second = DemoStore(db)
    try:
        restored = second.get_agent_run(run["id"])
        assert restored is not None
        assert restored["status"] == "queued"
        claimed = second.claim_next_agent_run(worker_id="persist-worker")
        assert claimed is not None and claimed["id"] == run["id"]
        lease = {"worker_id": "persist-worker", "lease_token": claimed["lease_token"]}
        assert second.finish_agent_run(
            run["id"], "verified", '{"status":"verified}', **lease
        )
        assert second.get_agent_run(run["id"])["status"] == "verified"
        assert second.finish_agent_run(run["id"], "failed", None, **lease) is False
    finally:
        second.close()


@pytest.mark.browser
def test_worker_processes_queued_read_only_agent_run(
    demo_server: str, tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store.reset()
    monkeypatch.setenv("BROWSEROPS_AGENT_ORIGIN", demo_server)
    monkeypatch.setenv("BROWSEROPS_AGENT_ARTIFACT_DIR", str(tmp_path / "runs"))
    key = f"queue-worker-{uuid4().hex}"
    queued = client.post(
        "/api/agent/runs",
        headers={"Idempotency-Key": key},
        json=_payload("QUEUE-WORKER-001"),
    )
    assert queued.status_code == 202
    run_id = queued.json()["run"]["id"]

    result = process_one_run(run_id=run_id)

    assert result is not None
    assert result["run_id"] == run_id
    assert result["status"] == "verified"
    saved = client.get(f"/api/agent/runs/{run_id}").json()["run"]
    assert saved["status"] == "verified"
    assert saved["result"]["grade"]["passed"] is True
    assert saved["result"]["answer"]["rows"][0]["id"] == "CUST-0005"
