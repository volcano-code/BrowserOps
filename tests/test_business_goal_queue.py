"""New business goals retain canonical queue identity and read-only authority."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from browserops_agent.contracts import AgentTask
from browserops_agent.grader import DemoReadOnlyGrader
from browserops_demo.app import create_app
from browserops_demo.identity import IdentityStore
from browserops_demo.security import SecurityConfig
from browserops_demo.store import DemoStore
from browserops_demo.workspaces import WorkspaceRegistry


@pytest.fixture(params=["customer_support_overview", "customer_followup_candidates"])
def business_task(request) -> dict:
    goal = {"kind": request.param}
    if request.param == "customer_support_overview":
        goal["customer_id"] = "CUST-0005"
    return {
        "task_id": "BUSINESS-QUEUE-001",
        "instruction": "Return the complete records matching this read-only business goal.",
        "goal": goal,
    }


@pytest.fixture
def queue(tmp_path: Path) -> Iterator[DemoStore]:
    store = DemoStore(tmp_path / "queue.sqlite3")
    try:
        yield store
    finally:
        store.close()


def _enqueue(queue: DemoStore, task: dict) -> dict:
    row, created = queue.create_agent_run(
        run_id="RUN-BUSINESS-001", task_id=task["task_id"], task_json=json.dumps(task),
        provider="fixture", idempotency_key="business-queue-001", max_attempts=2,
        submitted_by="business-operator", workspace_id="business-workspace",
    )
    assert created
    return row


def test_business_goal_defaults_and_identity_survive_reopen_and_idempotent_submission(
    queue: DemoStore, business_task: dict,
) -> None:
    before = DemoReadOnlyGrader(queue.db_path).capture()
    first = _enqueue(queue, business_task)
    canonical = AgentTask.model_validate(business_task).model_dump(mode="json")
    assert json.loads(first["task_json"]) == canonical
    reopened = DemoStore(queue.db_path)
    try:
        replayed, created = reopened.create_agent_run(
            run_id="RUN-IGNORED-REPLAY", task_id=canonical["task_id"],
            task_json=json.dumps(canonical, sort_keys=True, indent=2), provider="fixture",
            idempotency_key="business-queue-001", max_attempts=2,
            submitted_by="business-operator", workspace_id="business-workspace",
        )
        assert not created
        assert replayed == first
        assert replayed["submitted_by"] == "business-operator"
        assert replayed["workspace_id"] == "business-workspace"
        if canonical["goal"]["kind"] == "customer_followup_candidates":
            assert canonical["goal"] == {
                "kind": "customer_followup_candidates", "priority": None,
                "inactive_days": 14, "min_open_tickets": 1, "high_priority_only": False,
            }
            canonical["goal"]["min_open_tickets"] = 2
        else:
            canonical["goal"]["customer_id"] = "CUST-0010"
        with pytest.raises(ValueError, match="different task"):
            reopened.create_agent_run(
                run_id="RUN-REUSED-KEY", task_id=canonical["task_id"],
                task_json=json.dumps(canonical), provider="fixture",
                idempotency_key="business-queue-001", max_attempts=2,
                submitted_by="business-operator", workspace_id="business-workspace",
            )
        assert len(reopened.list_agent_runs()) == 1
        assert [event["kind"] for event in reopened.list_agent_run_events(first["id"])] == [
            "queued"
        ]
    finally:
        reopened.close()
    assert DemoReadOnlyGrader(queue.db_path).capture().sha256 == before.sha256


def test_business_goals_are_retryable_with_the_same_task_and_a_new_attempt_fence(
    queue: DemoStore, business_task: dict, monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = [1000.0]
    monkeypatch.setattr(queue, "_queue_now", lambda: clock[0])
    initial = _enqueue(queue, business_task)
    first = queue.claim_next_agent_run(worker_id="business-first", lease_seconds=5)
    assert first is not None
    assert queue.set_agent_run_artifact_dir(
        first["id"], "attempt-1", worker_id=first["worker_id"], lease_token=first["lease_token"],
    )
    clock[0] = first["lease_expires_at"]
    second = queue.claim_next_agent_run(worker_id="business-retry", lease_seconds=5)
    assert second is not None
    assert second["id"] == first["id"] == initial["id"]
    assert second["task_json"] == first["task_json"] == initial["task_json"]
    assert second["attempt_count"] == 2
    assert second["lease_token"] != first["lease_token"]
    assert second["artifact_dir"] is None
    assert not queue.finish_agent_run(
        first["id"], "verified", '{"status":"verified"}',
        worker_id=first["worker_id"], lease_token=first["lease_token"],
    )
    clock[0] = second["lease_expires_at"]
    assert queue.claim_next_agent_run(worker_id="business-exhausted", lease_seconds=5) is None
    saved = queue.get_agent_run(initial["id"])
    assert saved is not None
    assert saved["status"] == "failed" and saved["error_code"] == "lease_exhausted"
    assert saved["result_json"] is None
    assert [event["kind"] for event in queue.list_agent_run_events(initial["id"])] == [
        "queued", "claimed", "lease_expired", "requeued", "claimed", "lease_expired", "failed",
    ]


def test_cancelled_business_goal_does_not_requeue_after_expiry(
    queue: DemoStore, business_task: dict, monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = [2000.0]
    monkeypatch.setattr(queue, "_queue_now", lambda: clock[0])
    initial = _enqueue(queue, business_task)
    active = queue.claim_next_agent_run(worker_id="business-cancelled", lease_seconds=5)
    assert active is not None
    requested = queue.request_agent_run_cancel(active["id"])
    assert requested is not None and requested["cancel_requested_at"] == clock[0]
    clock[0] = active["lease_expires_at"]
    assert queue.claim_next_agent_run(worker_id="business-next", lease_seconds=5) is None
    saved = queue.get_agent_run(initial["id"])
    assert saved is not None and saved["status"] == "cancelled"
    assert saved["attempt_count"] == 1 and saved["result_json"] is None
    assert "requeued" not in [
        event["kind"] for event in queue.list_agent_run_events(initial["id"])
    ]


def test_business_goal_rejects_write_intent_parameters_before_enqueue(
    queue: DemoStore, business_task: dict,
) -> None:
    business_task["goal"]["create_followups"] = True
    with pytest.raises(ValueError):
        _enqueue(queue, business_task)
    assert queue.list_agent_runs() == []
    assert queue.list_followups() == []
    assert queue.list_approvals() == []


def test_new_goal_attempt_capability_reads_business_data_but_cannot_propose_or_enqueue(
    tmp_path: Path, business_task: dict,
) -> None:
    origin = "http://127.0.0.1:3100"
    config = SecurityConfig(
        mode="secure", data_dir=tmp_path / "secure", public_origin=origin,
        allow_insecure_http=True,
    )
    identity = IdentityStore(config.identity_path)
    registry = WorkspaceRegistry(config, identity)
    try:
        context = registry.provision("business-workspace", "Business goal acceptance")
        user = identity.create_user("business-operator", "business-goal-password-42")
        identity.set_membership(user["id"], context.id, "operator")
        context.store.create_agent_run(
            run_id="RUN-BUSINESS-SECURE", task_id=business_task["task_id"],
            task_json=json.dumps(business_task), provider="fixture",
            idempotency_key="business-secure-001", submitted_by=user["id"],
            workspace_id=context.id,
        )
        run = context.store.claim_next_agent_run(worker_id="business-worker", lease_seconds=30)
        assert run is not None
        token = identity.issue_service_token(context.id, user["id"], context=context, run=run)
        headers = {
            "Authorization": f"Bearer {token}", "X-Workspace-ID": context.id,
            "Origin": origin, "Idempotency-Key": "business-service-write-denied",
        }
        before = DemoReadOnlyGrader(context.database_path).capture()
        with TestClient(create_app(config, identity, registry), base_url=origin) as client:
            read = client.get("/tickets?customer_id=CUST-0005", headers=headers)
            assert read.status_code == 200
            assert read.json()["items"][0]["id"] == "TKT-0005"
            proposal = client.post(
                "/approvals", headers=headers,
                json={"customer_id": "CUST-0005", "title": "Follow-up request",
                      "reason": "A candidate was returned"},
            )
            enqueue = client.post(
                "/api/agent/runs", headers=headers,
                json={"provider": "fixture", "task": business_task},
            )
            assert proposal.status_code == enqueue.status_code == 403
            assert proposal.json() == enqueue.json() == {
                "detail": "service capability is read-only"
            }
        assert DemoReadOnlyGrader(context.database_path).capture().sha256 == before.sha256
        assert len(context.store.list_agent_runs()) == 1
    finally:
        registry.close()
        identity.close()
