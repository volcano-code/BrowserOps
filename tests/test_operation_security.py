"""HTTP acceptance tests for immutable approvals and the explicit local write boundary."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from browserops_demo.app import create_app
from browserops_demo.identity import IdentityStore, SessionGrant
from browserops_demo.security import SecurityConfig
from browserops_demo.workspaces import WorkspaceContext, WorkspaceRegistry

PASSWORD = "operation-acceptance-password-42"
ORIGIN = "http://127.0.0.1:3100"


def proposal(**changes: Any) -> dict[str, Any]:
    return {
        "customer_id": "CUST-0005",
        "title": "Call the customer about their open support ticket",
        "reason": "Confirm the proposed appointment with the customer.",
        **changes,
    }


@dataclass
class OperationEnvironment:
    config: SecurityConfig
    identity: IdentityStore
    registry: WorkspaceRegistry
    alpha: WorkspaceContext
    beta: WorkspaceContext
    users: dict[str, dict[str, Any]]
    client: TestClient
    sessions: dict[str, SessionGrant] = field(default_factory=dict)

    def session(self, actor: str) -> SessionGrant:
        if actor not in self.sessions:
            self.sessions[actor] = self.identity.login(actor, PASSWORD)
        return self.sessions[actor]

    def headers(
        self, actor: str, workspace: str = "alpha", *, write: bool = False, key: str | None = None
    ) -> dict[str, str]:
        grant = self.session(actor)
        headers = {
            "X-Workspace-ID": workspace,
            "Cookie": f"{self.config.cookie_name}={grant.token}",
        }
        if write:
            headers.update(
                {
                    "Origin": ORIGIN,
                    "X-CSRF-Token": grant.csrf_token,
                    "Idempotency-Key": key or uuid4().hex,
                }
            )
        return headers

    def create(
        self,
        actor: str = "creator",
        workspace: str = "alpha",
        *,
        key: str | None = None,
        **changes: Any,
    ) -> dict[str, Any]:
        response = self.client.post(
            "/approvals",
            headers=self.headers(actor, workspace, write=True, key=key),
            json=proposal(**changes),
        )
        assert response.status_code == 201, response.text
        return response.json()["approval"]

    def approve(
        self, approval: dict[str, Any], actor: str = "decider", workspace: str = "alpha"
    ) -> dict[str, Any]:
        response = self.client.post(
            f"/approvals/{approval['id']}/approve",
            headers=self.headers(actor, workspace, write=True),
            json={"payload_sha256": approval["operation"]["payload_sha256"]},
        )
        assert response.status_code == 200, response.text
        return response.json()["operation"]

    def operation(self, operation_id: str, actor: str = "creator", workspace: str = "alpha"):
        response = self.client.get(
            f"/api/operations/{operation_id}", headers=self.headers(actor, workspace)
        )
        assert response.status_code == 200, response.text
        return response.json()["operation"]

    def action(
        self,
        operation: dict[str, Any],
        action: str = "execute",
        actor: str = "creator",
        workspace: str = "alpha",
        **changes: Any,
    ):
        return self.client.post(
            f"/api/operations/{operation['id']}/{action}",
            headers=self.headers(actor, workspace, write=True),
            json={"payload_sha256": operation["payload_sha256"], **changes},
        )


@pytest.fixture
def operations(tmp_path: Path) -> Iterator[OperationEnvironment]:
    config = SecurityConfig(
        mode="secure",
        data_dir=tmp_path / "control",
        public_origin=ORIGIN,
        allow_insecure_http=True,
    )
    identity = IdentityStore(config.identity_path)
    registry = WorkspaceRegistry(config, identity)
    alpha = registry.provision("alpha", "Alpha")
    beta = registry.provision("beta", "Beta")
    users = {}
    for username, role in (
        ("creator", "operator"),
        ("decider", "approver"),
        ("viewer", "viewer"),
        ("administrator", "admin"),
    ):
        users[username] = identity.create_user(username, PASSWORD)
        for workspace in (alpha, beta):
            identity.set_membership(users[username]["id"], workspace.id, role)
    with sqlite3.connect(alpha.database_path) as database:
        database.execute("UPDATE customers SET name='Alpha customer' WHERE id='CUST-0005'")
    with sqlite3.connect(beta.database_path) as database:
        database.execute("UPDATE customers SET name='Beta customer' WHERE id='CUST-0005'")
    try:
        with TestClient(create_app(config, identity, registry), base_url=ORIGIN) as client:
            yield OperationEnvironment(config, identity, registry, alpha, beta, users, client)
    finally:
        registry.close()
        identity.close()


def test_approval_records_only_decision_and_explicit_execution_commits_one_followup(operations):
    approval = operations.create(created_by="forged-person")
    assert approval["created_by"] == operations.users["creator"]["id"]
    operation = approval["operation"]
    assert operation["status"] == "pending_approval"
    # The reviewed HTTP payload remains complete enough for an independent
    # client to confirm the digest, including the frozen authority metadata.
    reviewed_payload = json.dumps(
        operation["payload"], ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    assert hashlib.sha256(reviewed_payload).hexdigest() == operation["payload_sha256"]
    assert operations.alpha.store.list_followups() == []
    approved = operations.client.post(
        f"/approvals/{approval['id']}/approve",
        headers=operations.headers("decider", write=True),
        json={"payload_sha256": operation["payload_sha256"], "approver": "forged-admin"},
    )
    assert approved.status_code == 200, approved.text
    assert approved.json()["approval"]["decided_by"] == operations.users["decider"]["id"]
    operation = approved.json()["operation"]
    assert operation["status"] == "ready"
    assert operations.alpha.store.list_followups() == []
    first = operations.action(operation)
    assert first.status_code == 200, first.text
    assert first.json()["verified"] is True
    assert first.json()["operation"]["status"] == "verified"
    assert first.json()["created"] is True
    saved = first.json()["followup"]
    assert saved["approval_id"] == approval["id"]
    assert saved["customer_id"] == "CUST-0005"
    assert saved["title"] == proposal()["title"]
    repeated = operations.action(operation)
    assert repeated.status_code == 200, repeated.text
    assert repeated.json()["created"] is False
    assert repeated.json()["followup"] == saved
    assert len(operations.alpha.store.list_followups()) == 1
    events = operations.client.get(
        f"/api/operations/{operation['id']}/events", headers=operations.headers("viewer")
    )
    assert events.status_code == 200
    assert events.json()["count"] >= 3


@pytest.mark.parametrize(
    "actor,allowed",
    [
        ("viewer", False),
        ("decider", False),
        ("creator", True),
        ("administrator", True),
    ],
)
def test_explicit_execution_and_verification_follow_the_role_policy(operations, actor, allowed):
    operation = operations.approve(operations.create())
    response = operations.action(operation, actor=actor)
    assert response.status_code == (200 if allowed else 403), response.text
    assert len(operations.alpha.store.list_followups()) == int(allowed)
    checked = operations.action(operation, "verify", actor)
    assert checked.status_code == (200 if allowed else 403), checked.text
    for suffix in ("", "/events"):
        assert (
            operations.client.get(
                f"/api/operations/{operation['id']}{suffix}", headers=operations.headers(actor)
            ).status_code
            == 200
        )


def test_pending_rejected_and_revoked_operations_cannot_execute(operations):
    pending = operations.create()
    assert operations.action(pending["operation"]).status_code == 409
    rejected = operations.create(key="rejected-operation-key")
    response = operations.client.post(
        f"/approvals/{rejected['id']}/reject",
        headers=operations.headers("decider", write=True),
        json={"payload_sha256": rejected["operation"]["payload_sha256"]},
    )
    assert response.status_code == 200, response.text
    assert response.json()["operation"]["status"] == "rejected"
    assert operations.action(rejected["operation"]).status_code == 409
    ready = operations.approve(operations.create(key="revoked-operation-key"))
    denied = operations.action(ready, "revoke", "creator")
    assert denied.status_code == 403
    revoked = operations.action(ready, "revoke", "decider")
    assert revoked.status_code == 200, revoked.text
    assert revoked.json()["operation"]["status"] == "revoked"
    assert operations.action(ready).status_code == 409
    assert operations.alpha.store.list_followups() == []


def test_hash_confirmation_is_required_and_replacement_business_parameters_are_rejected(operations):
    approval = operations.create()
    path = f"/approvals/{approval['id']}/approve"
    headers = operations.headers("decider", write=True)
    assert operations.client.post(path, headers=headers, json={}).status_code == 422
    mismatch = operations.client.post(path, headers=headers, json={"payload_sha256": "0" * 64})
    assert mismatch.status_code == 409, mismatch.text
    assert operations.operation(approval["operation"]["id"])["status"] == "pending_approval"
    operation = operations.approve(approval)
    assert operations.action(operation, payload_sha256="f" * 64).status_code == 409
    for extra in (
        {"title": "A substituted title"},
        {"customer_id": "CUST-0042"},
        {"workspace_id": "beta"},
        {"created_by": "forged-user"},
    ):
        assert operations.action(operation, **extra).status_code == 422
    assert operations.alpha.store.list_followups() == []
    assert operations.operation(operation["id"])["status"] == "ready"


def test_submission_idempotency_binds_the_authenticated_creator(operations):
    first = operations.create(key="identical-proposal-idempotency")
    replay = operations.create(key="identical-proposal-idempotency", created_by="ignored-person")
    assert replay["id"] == first["id"]
    assert replay["operation"]["id"] == first["operation"]["id"]
    alternate_actor = operations.client.post(
        "/approvals",
        headers=operations.headers(
            "administrator", write=True, key="identical-proposal-idempotency"
        ),
        json=proposal(),
    )
    assert alternate_actor.status_code == 409, alternate_actor.text
    changed = operations.client.post(
        "/approvals",
        headers=operations.headers("creator", write=True, key="identical-proposal-idempotency"),
        json=proposal(reason="A materially different justification."),
    )
    assert changed.status_code == 409
    assert len(operations.alpha.store.list_approvals()) == 1


def test_workspace_switch_cannot_authorize_or_execute_another_workspaces_operation(operations):
    alpha_approval = operations.create(key="workspace-shared-proposal-key")
    beta_approval = operations.create(workspace="beta", key="workspace-shared-proposal-key")
    alpha = operations.approve(alpha_approval)
    beta = operations.approve(beta_approval, workspace="beta")
    assert alpha["id"] != beta["id"]
    assert alpha["payload_sha256"] != beta["payload_sha256"]
    assert alpha["payload"]["customer_snapshot"]["name"] == "Alpha customer"
    assert beta["payload"]["customer_snapshot"]["name"] == "Beta customer"
    for path in (f"/api/operations/{alpha['id']}", f"/api/operations/{alpha['id']}/events"):
        assert (
            operations.client.get(path, headers=operations.headers("creator", "beta")).status_code
            == 404
        )
    for action in ("execute", "verify", "revoke"):
        actor = "decider" if action == "revoke" else "creator"
        assert operations.action(alpha, action, actor, "beta").status_code == 404
    alpha_on_beta = operations.action(
        beta, workspace="beta", payload_sha256=alpha["payload_sha256"]
    )
    assert alpha_on_beta.status_code == 409
    assert operations.alpha.store.list_followups() == operations.beta.store.list_followups() == []
    executed = operations.action(beta, workspace="beta")
    assert executed.status_code == 200, executed.text
    assert operations.alpha.store.list_followups() == []
    assert len(operations.beta.store.list_followups()) == 1


def test_legacy_unbound_approvals_cannot_bypass_secure_operation_execution(operations):
    legacy, _ = operations.alpha.store.create_approval(
        **proposal(),
        created_by=operations.users["creator"]["id"],
        idempotency_key="legacy-without-bound-operation",
    )
    for decision in ("approve", "reject"):
        response = operations.client.post(
            f"/approvals/{legacy['id']}/{decision}",
            headers=operations.headers("decider", write=True),
            json={"payload_sha256": "0" * 64},
        )
        assert response.status_code == 409, response.text
    assert operations.alpha.store.get_approval(legacy["id"])["status"] == "pending"
    assert operations.alpha.store.list_followups() == []


@pytest.mark.parametrize(
    "subject,change",
    [
        ("creator", "demote_regrant"),
        ("creator", "remove_regrant"),
        ("creator", "password_reset"),
        ("creator", "disable_reenable"),
        ("decider", "demote_regrant"),
        ("decider", "remove_regrant"),
        ("decider", "password_reset"),
        ("decider", "disable_reenable"),
    ],
)
def test_changed_authority_cannot_revive_an_old_approved_operation(operations, subject, change):
    operation = operations.approve(operations.create())
    identity = operations.identity
    user = operations.users[subject]
    role = "operator" if subject == "creator" else "approver"
    if change == "demote_regrant":
        identity.set_membership(user["id"], "alpha", "viewer")
        identity.set_membership(user["id"], "alpha", role)
    elif change == "remove_regrant":
        identity.remove_membership(user["id"], "alpha")
        identity.set_membership(user["id"], "alpha", role)
    elif change == "password_reset":
        identity.set_password(subject, PASSWORD)
    else:
        identity.set_user_active(user["id"], False)
        identity.set_user_active(user["id"], True)
    assert identity.membership(user["id"], "alpha") == role
    # A separate still-authorized executor proves this is stale stored approval
    # authority, rather than an expired HTTP session of the subject we changed.
    response = operations.action(operation, actor="administrator")
    assert response.status_code == 403, response.text
    assert operations.alpha.store.list_followups() == []
    assert operations.operation(operation["id"], "administrator")["status"] == "ready"


@pytest.mark.parametrize("mutation", ["logout", "demote"])
def test_final_operation_guard_rechecks_identity_after_http_dependency_authorized(
    operations,
    monkeypatch,
    mutation,
):
    operation = operations.approve(operations.create())
    grant = operations.session("creator")
    original_guard = operations.identity.operation_guard
    intercepted = []

    @contextmanager
    def revoke_before_guard(*args, **kwargs):
        intercepted.append(True)
        if mutation == "logout":
            operations.identity.logout(grant.token)
        else:
            operations.identity.set_membership(operations.users["creator"]["id"], "alpha", "viewer")
        with original_guard(*args, **kwargs) as guarded:
            yield guarded

    monkeypatch.setattr(operations.identity, "operation_guard", revoke_before_guard)
    response = operations.action(operation)
    assert intercepted, "request never reached the final authorization boundary"
    assert response.status_code in {401, 403}, response.text
    assert operations.alpha.store.list_followups() == []
    assert operations.operation(operation["id"], "administrator")["status"] == "ready"


@pytest.mark.parametrize("stage", ["proposal_creation", "committed_replay", "verification"])
def test_session_expiring_during_workspace_lock_wait_cannot_write_metadata_or_replay(
    operations, monkeypatch, stage
):
    store = operations.alpha.store
    operation = None
    if stage != "proposal_creation":
        operation = operations.approve(operations.create())
        committed = operations.action(operation)
        assert committed.status_code == 200, committed.text
        assert committed.json()["verified"] is True
    grant = operations.session("creator")
    initial_approvals = store.list_approvals()
    initial_followups = store.list_followups()
    initial_operation = store.get_operation(operation["id"]) if operation else None
    initial_events = store.list_operation_events(operation["id"]) if operation else []
    method_name = {
        "proposal_creation": "create_bound_approval",
        "committed_replay": "execute_operation",
        "verification": "verify_operation",
    }[stage]
    original_method = getattr(store, method_name)
    intercepted = []

    def simulate_wait_for_workspace(*args, **kwargs):
        validate_request = kwargs.get("validate_request")
        assert callable(validate_request), "service omitted its final session validator"

        def expire_when_workspace_locked():
            # This seam runs immediately after workspace BEGIN IMMEDIATE. It
            # models time spent waiting for that lock without a flaky long sleep.
            assert operations.identity._connection.in_transaction
            assert store._connection.in_transaction
            intercepted.append(True)
            monkeypatch.setattr(operations.identity, "_now", lambda: grant.expires_at)
            validate_request()

        return original_method(
            *args, **{**kwargs, "validate_request": expire_when_workspace_locked}
        )

    monkeypatch.setattr(store, method_name, simulate_wait_for_workspace)
    if operation:
        response = operations.action(operation, "verify" if stage == "verification" else "execute")
    else:
        response = operations.client.post(
            "/approvals",
            headers=operations.headers("creator", write=True),
            json=proposal(),
        )
    assert intercepted, "request never reached the workspace transaction boundary"
    assert response.status_code == 401, response.text
    assert response.json()["detail"] == "session_invalid"
    assert store.list_approvals() == initial_approvals
    assert store.list_followups() == initial_followups
    if operation:
        assert store.get_operation(operation["id"]) == initial_operation
        assert store.list_operation_events(operation["id"]) == initial_events
        assert len(initial_followups) == 1
    assert not operations.identity._connection.in_transaction
    assert not store._connection.in_transaction


def test_service_capability_cannot_read_or_write_the_human_operation_protocol(operations):
    approval = operations.create()
    operation = operations.approve(approval)
    context = operations.alpha
    task = {
        "task_id": "SERVICE-READ-001",
        "instruction": "Read customer CUST-0005.",
        "goal": {"kind": "customer_lookup", "customer_id": "CUST-0005"},
    }
    context.store.create_agent_run(
        run_id="RUN-SERVICE-READ-001",
        task_id=task["task_id"],
        task_json=json.dumps(task),
        provider="fixture",
        idempotency_key="service-read-operation-boundary",
        submitted_by=operations.users["creator"]["id"],
        workspace_id=context.id,
    )
    run = context.store.claim_next_agent_run(
        "RUN-SERVICE-READ-001", worker_id="operation-boundary-test", lease_seconds=60
    )
    assert run is not None
    token = operations.identity.issue_service_token(
        context.id, operations.users["creator"]["id"], context=context, run=run
    )
    headers = {"Authorization": "Bearer " + token, "X-Workspace-ID": "alpha"}
    assert operations.client.get("/crm/customers", headers=headers).status_code == 200
    for suffix in ("", "/events"):
        assert (
            operations.client.get(
                f"/api/operations/{operation['id']}{suffix}", headers=headers
            ).status_code
            == 403
        )
    for action in ("execute", "verify", "revoke"):
        response = operations.client.post(
            f"/api/operations/{operation['id']}/{action}",
            headers=headers,
            json={"payload_sha256": operation["payload_sha256"]},
        )
        assert response.status_code == 403, response.text
    for action in ("approve", "reject"):
        assert (
            operations.client.post(
                f"/approvals/{approval['id']}/{action}",
                headers=headers,
                json={"payload_sha256": operation["payload_sha256"]},
            ).status_code
            == 403
        )
    assert operations.alpha.store.list_followups() == []


def test_operation_mutations_require_valid_origin_and_csrf(operations):
    operation = operations.approve(operations.create())
    valid = operations.headers("creator", write=True)
    for changes in ({"Origin": "https://attacker.invalid"}, {"X-CSRF-Token": "wrong"}):
        response = operations.client.post(
            f"/api/operations/{operation['id']}/execute",
            headers={**valid, **changes},
            json={"payload_sha256": operation["payload_sha256"]},
        )
        assert response.status_code == 403
    assert operations.alpha.store.list_followups() == []


@pytest.mark.parametrize("stage", ["pending_approval", "ready"])
def test_expired_approval_cannot_authorize_a_first_write(operations, monkeypatch, stage):
    approval = operations.create()
    operation = approval["operation"]
    if stage == "ready":
        operation = operations.approve(approval)
    monkeypatch.setattr(
        operations.alpha.store, "_operation_now", lambda: operation["payload"]["expires_at"]
    )
    if stage == "pending_approval":
        response = operations.client.post(
            f"/approvals/{approval['id']}/approve",
            headers=operations.headers("decider", write=True),
            json={"payload_sha256": operation["payload_sha256"]},
        )
    else:
        response = operations.action(operation)
    assert response.status_code == 409, response.text
    assert operations.alpha.store.list_followups() == []


def test_verified_operation_can_be_reconciled_after_old_approval_authority_is_revoked(
    operations,
    monkeypatch,
):
    operation = operations.approve(operations.create())
    completed = operations.action(operation)
    assert completed.status_code == 200, completed.text
    original = completed.json()["followup"]
    operations.identity.remove_membership(operations.users["decider"]["id"], "alpha")
    monkeypatch.setattr(
        operations.alpha.store, "_operation_now", lambda: operation["payload"]["expires_at"] + 1
    )
    response = operations.action(operation, "verify", "administrator")
    assert response.status_code == 200, response.text
    assert response.json()["verified"] is True
    assert response.json()["followup"] == original
    replay = operations.action(operation, actor="administrator")
    assert replay.status_code == 200, replay.text
    assert replay.json()["created"] is False
    assert len(operations.alpha.store.list_followups()) == 1


def test_verification_detects_tampered_business_row_and_never_repeats_the_write(operations):
    operation = operations.approve(operations.create())
    completed = operations.action(operation)
    assert completed.status_code == 200, completed.text
    followup = completed.json()["followup"]
    with sqlite3.connect(operations.alpha.database_path) as database:
        database.execute(
            "UPDATE followups SET title=? WHERE id=?", ("Tampered after commit", followup["id"])
        )
    response = operations.action(operation, "verify")
    assert response.status_code == 200, response.text
    assert response.json()["verified"] is False
    assert response.json()["operation"]["status"] == "verification_failed"
    retried = operations.action(operation)
    assert retried.status_code in {200, 409}, retried.text
    if retried.status_code == 200:
        assert retried.json()["verified"] is False
        assert retried.json()["created"] is False
    rows = operations.alpha.store.list_followups()
    assert len(rows) == 1
    assert rows[0]["title"] == "Tampered after commit"


def test_committed_receipt_survives_unavailable_verification_and_is_recoverable(
    operations, monkeypatch
):
    operation = operations.approve(operations.create())
    original_verify = operations.alpha.store.verify_operation

    def unavailable_readback(*args, **kwargs):
        raise OSError("simulated readback unavailable after the business commit")

    monkeypatch.setattr(operations.alpha.store, "verify_operation", unavailable_readback)
    committed = operations.action(operation)
    assert committed.status_code == 200, committed.text
    receipt = committed.json()
    assert receipt["created"] is True
    assert receipt["verified"] is False
    assert receipt["verification_status"] == "pending"
    assert receipt["error_code"] == "verification_unavailable"
    assert receipt["operation"]["status"] == "committed"
    assert operations.operation(operation["id"])["status"] == "committed"
    assert operations.alpha.store.list_followups() == [receipt["followup"]]

    # The same operation is the recovery handle. A lost confirmation does not
    # make the caller invent a new proposal or authorize another business write.
    monkeypatch.setattr(operations.alpha.store, "verify_operation", original_verify)
    recovered = operations.action(operation, "verify")
    assert recovered.status_code == 200, recovered.text
    assert recovered.json()["created"] is False
    assert recovered.json()["verified"] is True
    assert recovered.json()["followup"] == receipt["followup"]
    replay = operations.action(operation)
    assert replay.status_code == 200, replay.text
    assert replay.json()["created"] is False
    assert replay.json()["verified"] is True
    assert operations.alpha.store.list_followups() == [receipt["followup"]]
