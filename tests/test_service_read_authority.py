"""HTTP acceptance for service reads tied to the current queue attempt.

These tests exercise the application boundary with real identity/workspace
databases. Clock changes and interleavings are deterministic test injections;
the runtime benchmark separately observes natural lease expiry after SIGKILL.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from browserops_demo.app import create_app
from browserops_demo.identity import IdentityStore
from browserops_demo.security import SecurityConfig
from browserops_demo.workspaces import WorkspaceContext, WorkspaceRegistry

ORIGIN = "http://127.0.0.1:3100"
READ_PATHS = (
    "/api/workspace",
    "/api/summary",
    "/crm/customers",
    "/crm/customers/CUST-0005",
    "/tickets",
    "/desk/classic/customers",
    "/desk/semantic/tickets?status=open&detail=1",
    "/followups",
    "/approvals",
)
TASK = {
    "task_id": "SERVICE-READ-001",
    "instruction": "Find the complete customer record for CUST-0005.",
    "goal": {"kind": "customer_lookup", "customer_id": "CUST-0005"},
}


@dataclass
class ServiceEnvironment:
    identity: IdentityStore
    registry: WorkspaceRegistry
    context: WorkspaceContext
    user: dict[str, Any]
    run: dict[str, Any]
    token: str
    client: TestClient

    def headers(self, token: str | None = None) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {token or self.token}",
            "X-Workspace-ID": self.context.id,
        }


@pytest.fixture
def service(tmp_path: Path) -> Iterator[ServiceEnvironment]:
    config = SecurityConfig(
        mode="secure",
        data_dir=tmp_path / "secure",
        public_origin=ORIGIN,
        allow_insecure_http=True,
    )
    identity = IdentityStore(config.identity_path)
    registry = WorkspaceRegistry(config, identity)
    context = registry.provision("lease-http", "Lease HTTP acceptance")
    user = identity.create_user("lease-operator", "service-http-password-42")
    identity.set_membership(user["id"], context.id, "operator")
    context.store.create_agent_run(
        run_id="RUN-SERVICE-READ-001",
        task_id=TASK["task_id"],
        task_json=json.dumps(TASK),
        provider="fixture",
        idempotency_key="service-read-acceptance-001",
        submitted_by=user["id"],
        workspace_id=context.id,
    )
    run = context.store.claim_next_agent_run(worker_id="service-read-worker", lease_seconds=30)
    assert run is not None
    token = identity.issue_service_token(
        context.id, user["id"], context=context, run=run, ttl_seconds=300
    )
    try:
        with TestClient(create_app(config, identity, registry), base_url=ORIGIN) as client:
            yield ServiceEnvironment(identity, registry, context, user, run, token, client)
    finally:
        registry.close()
        identity.close()


def assert_denied(
    response,
    service: ServiceEnvironment,
    *,
    status: int = 401,
    detail: str | None = None,
) -> None:
    assert response.status_code == status, response.text
    if response.request.method == "HEAD":
        assert response.content == b""
    else:
        detail = detail or (
            "invalid_service_credentials" if status == 401 else "service_authority_unavailable"
        )
        assert response.json() == {"detail": detail}
    for secret in (service.token, service.run["lease_token"], "Customer 0005"):
        assert secret not in response.text


def test_live_attempt_authorizes_every_reviewed_get_and_head(service) -> None:
    for path in READ_PATHS:
        for method in ("GET", "HEAD"):
            response = service.client.request(method, path, headers=service.headers())
            assert response.status_code == 200, (method, path, response.text)
            if method == "HEAD":
                assert response.content == b""


@pytest.mark.parametrize("transition", ["cancel_requested", "terminal", "expired"])
def test_every_reviewed_read_denies_stored_token_after_authority_ends(
    service, monkeypatch, transition
) -> None:
    store, run = service.context.store, service.run
    if transition == "cancel_requested":
        cancelled = store.request_agent_run_cancel(run["id"])
        assert cancelled is not None and cancelled["status"] == "running"
    elif transition == "terminal":
        assert store.finish_agent_run(
            run["id"],
            "verified",
            '{"status":"verified"}',
            worker_id=run["worker_id"],
            lease_token=run["lease_token"],
        )
    else:
        monkeypatch.setattr(store, "_queue_now", lambda: run["lease_expires_at"] + 1)
        unchanged = store.get_agent_run(run["id"])
        assert unchanged is not None and unchanged["status"] == "running"
        assert unchanged["attempt_count"] == 1  # No recovery/reclamation was invoked.

    with sqlite3.connect(service.identity.path) as connection:
        rows = connection.execute("SELECT expires_at FROM service_tokens").fetchall()
    assert len(rows) == 1 and rows[0][0] > service.identity._now()
    # This must reject a token which still exists and has a live token TTL.
    for path in READ_PATHS:
        for method in ("GET", "HEAD"):
            assert_denied(
                service.client.request(method, path, headers=service.headers()), service
            )


@pytest.mark.parametrize("transition", ["cancel", "revoke_token", "takeover"])
def test_read_rechecks_after_dependency_resolves_workspace(
    service, monkeypatch, transition
) -> None:
    get_workspace = service.registry.get
    replacement: list[dict[str, Any]] = []
    transitioned = False

    def get_then_transition(workspace_id: str) -> WorkspaceContext:
        nonlocal transitioned
        context = get_workspace(workspace_id)
        if not transitioned:
            transitioned = True
            if transition == "cancel":
                context.store.request_agent_run_cancel(service.run["id"])
            elif transition == "revoke_token":
                service.identity.revoke_service_token(service.token)
            else:
                monkeypatch.setattr(
                    context.store, "_queue_now", lambda: service.run["lease_expires_at"] + 1
                )
                claimed = context.store.claim_next_agent_run(
                    service.run["id"], worker_id="replacement-worker", lease_seconds=30
                )
                assert claimed is not None and claimed["attempt_count"] == 2
                replacement.append(claimed)
        return context

    monkeypatch.setattr(service.registry, "get", get_then_transition)
    response = service.client.get("/crm/customers/CUST-0005", headers=service.headers())
    assert transitioned
    assert_denied(response, service)
    if replacement:
        token = service.identity.issue_service_token(
            service.context.id,
            service.user["id"],
            context=service.context,
            run=replacement[0],
        )
        recovered = service.client.get(
            "/crm/customers/CUST-0005", headers=service.headers(token)
        )
        assert recovered.status_code == 200
        assert_denied(
            service.client.get("/crm/customers/CUST-0005", headers=service.headers()), service
        )


@pytest.mark.parametrize("expires", ["lease", "token"])
def test_read_discards_materialized_result_when_authority_expires_during_query(
    service, monkeypatch, expires
) -> None:
    original = service.context.store.list_customers
    queried = False
    token_deadline = service.identity._now() + 3600

    def query_then_expire(*args, **kwargs):
        nonlocal queried
        rows = original(*args, **kwargs)
        assert rows
        queried = True
        if expires == "lease":
            monkeypatch.setattr(
                service.context.store, "_queue_now", lambda: service.run["lease_expires_at"] + 1
            )
        else:
            monkeypatch.setattr(service.identity, "_now", lambda: token_deadline)
        return rows

    monkeypatch.setattr(service.context.store, "list_customers", query_then_expire)
    response = service.client.get("/crm/customers", headers=service.headers())
    assert queried
    assert_denied(response, service)
    assert "items" not in response.json()


@pytest.mark.parametrize("database", ["identity", "queue", "business"])
def test_authority_database_errors_are_fixed_responses_without_secrets(
    service, monkeypatch, database
) -> None:
    original_get = service.registry.get
    injected = False
    marker = f"private-db-location/{service.run['lease_token']}/{service.token}"

    def fail(*args, **kwargs):
        raise sqlite3.OperationalError(marker)

    def get_then_break_database(workspace_id: str) -> WorkspaceContext:
        nonlocal injected
        context = original_get(workspace_id)
        if not injected:
            injected = True
            target, name = {
                "identity": (service.identity, "_now"),
                "queue": (context.store, "_queue_now"),
                "business": (context.store, "list_customers"),
            }[database]
            monkeypatch.setattr(target, name, fail)
        return context

    monkeypatch.setattr(service.registry, "get", get_then_break_database)
    response = service.client.get("/crm/customers", headers=service.headers())
    assert injected
    assert_denied(response, service, status=503)
    assert marker not in response.text
    assert "OperationalError" not in response.text


@pytest.mark.parametrize("stage", ["identify", "membership", "workspace"])
def test_routing_database_failure_also_denies_without_exposing_errors(
    service, monkeypatch, stage
) -> None:
    marker = f"private-routing-path/{service.token}"

    def fail(*args, **kwargs):
        raise sqlite3.OperationalError(marker)

    target, name = {
        "identify": (service.identity, "_service_record"),
        "membership": (service.identity, "membership"),
        "workspace": (service.registry, "get"),
    }[stage]
    monkeypatch.setattr(target, name, fail)
    response = service.client.get("/crm/customers", headers=service.headers())
    assert_denied(response, service, status=503)
    assert marker not in response.text


@pytest.mark.parametrize("cancelled", [False, True])
def test_audit_failure_drops_successful_payload_but_preserves_existing_denial(
    service, monkeypatch, cancelled
) -> None:
    if cancelled:
        service.context.store.request_agent_run_cancel(service.run["id"])
    marker = f"private-audit-path/{service.token}"

    def fail(*args, **kwargs):
        raise sqlite3.OperationalError(marker)

    monkeypatch.setattr(service.identity, "audit", fail)
    response = service.client.get("/crm/customers", headers=service.headers())
    assert_denied(
        response,
        service,
        status=401 if cancelled else 503,
        detail="invalid_service_credentials" if cancelled else "security_audit_unavailable",
    )
    assert marker not in response.text
    assert "items" not in response.json()
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["Referrer-Policy"] == "no-referrer"
    assert response.headers["X-Frame-Options"] == "DENY"


def test_bound_capability_still_cannot_access_control_or_write_routes(service) -> None:
    for path in ("/api/agent/runs", "/api/workspace/members", "/api/workspace/audit"):
        response = service.client.get(path, headers=service.headers())
        assert response.status_code == 403, (path, response.text)
    for path, body in (
        ("/api/agent/runs", {"provider": "fixture", "task": TASK}),
        (
            "/approvals",
            {"customer_id": "CUST-0005", "title": "Unauthorized", "reason": "Service write"},
        ),
    ):
        response = service.client.post(
            path,
            headers={**service.headers(), "Idempotency-Key": "forbidden-service-write"},
            json=body,
        )
        assert response.status_code == 403, (path, response.text)
