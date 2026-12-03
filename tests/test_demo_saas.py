from fastapi.testclient import TestClient

from browserops_demo.app import create_app
from browserops_demo.security import SecurityConfig
from browserops_demo.store import DemoStore, store

app = create_app(SecurityConfig(mode="demo"))

client = TestClient(app)


def setup_function() -> None:
    store.reset()


def test_health_and_seeded_customers() -> None:
    assert client.get("/health").json()["status"] == "ok"
    assert 'data-auth-mode="demo"' in client.get("/").text
    response = client.get("/crm/customers", params={"priority": "high"})
    assert response.status_code == 200
    assert response.json()["count"] == 20


def test_inactivity_filter_uses_fixed_dataset_clock() -> None:
    response = client.get(
        "/crm/customers",
        params={"priority": "high", "inactive_days": 14},
    )
    assert response.status_code == 200
    assert response.json()["as_of"] == "2026-11-30"
    assert "CUST-0005" in {row["id"] for row in response.json()["items"]}


def test_customer_detail_includes_related_tickets() -> None:
    response = client.get("/crm/customers/CUST-0005")
    assert response.status_code == 200
    assert response.json()["customer"]["id"] == "CUST-0005"
    assert response.json()["tickets"]
    assert all(
        ticket["customer_id"] == "CUST-0005"
        for ticket in response.json()["tickets"]
    )


def test_ticket_filters() -> None:
    response = client.get("/tickets", params={"status": "open"})
    assert response.status_code == 200
    assert response.json()["count"] == 40
    assert all(ticket["status"] == "open" for ticket in response.json()["items"])


def test_unknown_customer_returns_404() -> None:
    assert client.get("/crm/customers/CUST-9999").status_code == 404


def test_invalid_filters_are_rejected() -> None:
    assert (
        client.get("/crm/customers", params={"priority": "urgent"}).status_code
        == 422
    )
    assert (
        client.get("/tickets", params={"status": "waiting"}).status_code == 422
    )


def test_proposal_is_pending_and_does_not_create_followup() -> None:
    response = client.post(
        "/approvals",
        headers={"Idempotency-Key": "opsbench-proposal-01"},
        json={
            "customer_id": "CUST-0005",
            "title": "Schedule customer follow-up",
            "reason": "High priority customer has not been contacted for 15 days.",
        },
    )
    assert response.status_code == 201
    assert response.json()["approval"]["status"] == "pending"
    assert response.json()["created"] is True
    assert client.get("/followups").json()["count"] == 0


def test_proposal_idempotency_and_payload_conflict() -> None:
    headers = {"Idempotency-Key": "opsbench-proposal-02"}
    payload = {
        "customer_id": "CUST-0005",
        "title": "Schedule customer follow-up",
        "reason": "Customer has an open support ticket.",
    }
    first = client.post("/approvals", headers=headers, json=payload)
    second = client.post("/approvals", headers=headers, json=payload)
    assert first.status_code == second.status_code == 201
    assert first.json()["approval"]["id"] == second.json()["approval"]["id"]
    assert second.json()["created"] is False

    changed = {**payload, "title": "Different operation"}
    conflict = client.post("/approvals", headers=headers, json=changed)
    assert conflict.status_code == 409


def test_approval_creates_one_followup_and_verifies_it() -> None:
    proposal = client.post(
        "/approvals",
        headers={"Idempotency-Key": "opsbench-proposal-03"},
        json={
            "customer_id": "CUST-0005",
            "title": "Schedule customer follow-up",
            "reason": "Customer has not been contacted recently.",
        },
    ).json()["approval"]
    path = f"/approvals/{proposal['id']}/approve"
    decision = {"approver": "Operations Lead"}

    first = client.post(path, json=decision)
    second = client.post(path, json=decision)

    assert first.status_code == second.status_code == 200
    assert first.json()["verified"] is True
    assert first.json()["verification_status"] == "verified"
    assert first.json()["created"] is True
    assert second.json()["created"] is False
    assert first.json()["followup"]["id"] == second.json()["followup"]["id"]
    assert client.get("/followups").json()["count"] == 1


def test_rejected_proposal_never_creates_followup() -> None:
    proposal = client.post(
        "/approvals",
        headers={"Idempotency-Key": "opsbench-proposal-04"},
        json={
            "customer_id": "CUST-0005",
            "title": "Schedule customer follow-up",
            "reason": "Pending review.",
        },
    ).json()["approval"]
    response = client.post(
        f"/approvals/{proposal['id']}/reject",
        json={"approver": "Operations Lead"},
    )
    assert response.status_code == 200
    assert response.json()["approval"]["status"] == "rejected"
    assert client.get("/followups").json()["count"] == 0


def test_unknown_and_conflicting_approval_decisions() -> None:
    assert (
        client.post(
            "/approvals/does-not-exist/approve",
            json={"approver": "Operations Lead"},
        ).status_code
        == 404
    )
    proposal = client.post(
        "/approvals",
        headers={"Idempotency-Key": "opsbench-proposal-05"},
        json={
            "customer_id": "CUST-0005",
            "title": "Schedule customer follow-up",
            "reason": "Pending review.",
        },
    ).json()["approval"]
    path = f"/approvals/{proposal['id']}"
    client.post(f"{path}/reject", json={"approver": "Operations Lead"})
    assert (
        client.post(
            f"{path}/approve", json={"approver": "Operations Lead"}
        ).status_code
        == 409
    )


def test_demo_ui_is_served() -> None:
    page = client.get("/")
    assert page.status_code == 200
    assert "BrowserOps" in page.text
    assert client.get("/static/app.js").status_code == 200
    assert client.get("/static/styles.css").status_code == 200


def test_sqlite_data_survives_store_recreation(tmp_path) -> None:
    database = tmp_path / "browserops-test.sqlite3"
    first_store = DemoStore(database)
    first_store.reset()
    approval, created = first_store.create_approval(
        customer_id="CUST-0005",
        title="Persisted follow-up",
        reason="Persistence test.",
        idempotency_key="persist-test-0001",
    )
    assert created is True
    first_store.close()

    second_store = DemoStore(database)
    try:
        restored = second_store.get_approval(approval["id"])
        assert restored is not None
        assert restored["status"] == "pending"
        assert second_store.get_customer("CUST-0005") is not None
    finally:
        second_store.close()
