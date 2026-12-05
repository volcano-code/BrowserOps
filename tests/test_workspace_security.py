"""Adversarial HTTP and data-isolation acceptance cases for secure workspaces."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from browserops_demo.app import create_app
from browserops_demo.identity import IdentityStore
from browserops_demo.security import SecurityConfig
from browserops_demo.store import DemoStore
from browserops_demo.workspaces import WorkspaceContext, WorkspaceRegistry

PASSWORD = "workspace-acceptance-password-42"
ORIGIN = "http://127.0.0.1:3100"


def task_payload(marker: str = "SECURITY-001") -> dict:
    return {
        "provider": "fixture",
        "task": {
            "task_id": marker,
            "instruction": "Find the complete customer record for CUST-0005.",
            "goal": {"kind": "customer_lookup", "customer_id": "CUST-0005"},
        },
    }


def proposal_payload(**changes) -> dict:
    return {
        "customer_id": "CUST-0005",
        "title": "Schedule customer follow-up",
        "reason": "Customer has an open support ticket.",
        **changes,
    }


@dataclass
class SecureEnvironment:
    config: SecurityConfig
    identity: IdentityStore
    registry: WorkspaceRegistry
    acme: WorkspaceContext
    beta: WorkspaceContext
    user: dict
    client: TestClient
    csrf: str

    def read_headers(self, workspace: str = "acme") -> dict[str, str]:
        return {"X-Workspace-ID": workspace}

    def write_headers(self, workspace: str = "acme", key: str | None = None) -> dict[str, str]:
        return {
            **self.read_headers(workspace),
            "Origin": self.config.public_origin,
            "X-CSRF-Token": self.csrf,
            "Idempotency-Key": key or uuid4().hex,
        }


@pytest.fixture
def secured(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[SecureEnvironment]:
    monkeypatch.delenv("BROWSEROPS_AGENT_ALLOW_COMPATIBLE", raising=False)
    config = SecurityConfig(
        mode="secure",
        data_dir=tmp_path / "secure",
        public_origin=ORIGIN,
        allow_insecure_http=True,
    )
    identity = IdentityStore(config.identity_path)
    registry = WorkspaceRegistry(config, identity)
    acme = registry.provision("acme", "Acme")
    beta = registry.provision("beta", "Beta")
    user = identity.create_user("operator", PASSWORD, "Operations User")
    for workspace in (acme, beta):
        identity.set_membership(user["id"], workspace.id, "operator")
    try:
        with TestClient(create_app(config, identity, registry), base_url=ORIGIN) as client:
            login = client.post(
                "/api/auth/login",
                headers={"Origin": ORIGIN},
                json={"username": "operator", "password": PASSWORD},
            )
            assert login.status_code == 200, login.text
            yield SecureEnvironment(
                config,
                identity,
                registry,
                acme,
                beta,
                user,
                client,
                login.json()["csrf_token"],
            )
    finally:
        registry.close()
        identity.close()


def seed_run(environment: SecureEnvironment, workspace: WorkspaceContext, run_id: str) -> dict:
    task = task_payload(f"{workspace.id.upper()}-SECURITY-001")["task"]
    record, created = workspace.store.create_agent_run(
        run_id=run_id,
        task_id=task["task_id"],
        task_json=json.dumps(task),
        provider="fixture",
        idempotency_key=f"{workspace.id}-{run_id}",
        submitted_by=environment.user["id"],
        workspace_id=workspace.id,
    )
    assert created
    return record


def seed_approval(workspace: WorkspaceContext, marker: str = "security-proposal") -> dict:
    approval, created = workspace.store.create_approval(
        **proposal_payload(),
        idempotency_key=marker,
        created_by="fixture-owner",
    )
    assert created
    return approval


def issue_capability(environment: SecureEnvironment) -> str:
    """Exercise the real worker contract instead of a workspace-wide bearer."""
    context = environment.acme
    run_id = "RUN-CAPABILITY-" + uuid4().hex
    seed_run(environment, context, run_id)
    run = context.store.claim_next_agent_run(
        run_id, worker_id="security-test-worker", lease_seconds=60
    )
    assert run is not None
    return environment.identity.issue_service_token(
        context.id, environment.user["id"], context=context, run=run
    )


def test_default_import_is_secure_even_when_regression_suite_uses_demo_mode(tmp_path) -> None:
    environment = os.environ.copy()
    for name in ("BROWSEROPS_AUTH_MODE", "BROWSEROPS_ALLOW_INSECURE_HTTP"):
        environment.pop(name, None)
    environment["BROWSEROPS_DATA_DIR"] = str(tmp_path / "default-secure")
    environment["BROWSEROPS_PUBLIC_ORIGIN"] = "https://localhost:3100"
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "\n".join(
                [
                    "from fastapi.testclient import TestClient",
                    "from browserops_demo.app import app",
                    "assert app.state.security_config.mode == 'secure'",
                    "with TestClient(app, base_url='https://localhost:3100') as client:",
                    "    assert client.get('/health').status_code == 200",
                    "    page = client.get('/?mode=demo', headers={'X-Auth-Mode': 'demo'})",
                    "    assert 'data-auth-mode=\"secure\"' in page.text",
                    "    assert client.get('/crm/customers').status_code == 401",
                    "    assert client.get('/api/agent/runs').status_code == 401",
                    "    assert client.get('/api/auth/session').status_code == 401",
                ]
            ),
        ],
        env=environment,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_anonymous_requests_cannot_reach_any_business_or_administration_route(secured) -> None:
    client = secured.client
    client.cookies.clear()
    reads = (
        "/api/auth/session",
        "/api/workspace",
        "/api/workspace/members",
        "/api/workspace/audit",
        "/api/summary",
        "/crm/customers",
        "/crm/customers/CUST-0005",
        "/tickets",
        "/followups",
        "/approvals",
        "/api/agent/runs",
        "/api/agent/runs/RUN-MISSING",
        "/api/agent/runs/RUN-MISSING/events",
    )
    for path in reads:
        response = client.get(path, headers=secured.read_headers())
        assert response.status_code == 401, (path, response.text)
    mutations = (
        ("POST", "/api/auth/logout", {}),
        ("POST", "/api/agent/runs", task_payload()),
        ("POST", "/api/agent/runs/RUN-MISSING/cancel", {}),
        ("POST", "/approvals", proposal_payload()),
        ("POST", "/approvals/APR-MISSING/approve", {}),
        ("POST", "/approvals/APR-MISSING/reject", {}),
        ("PUT", f"/api/workspace/members/{secured.user['id']}", {"role": "admin"}),
        ("DELETE", f"/api/workspace/members/{secured.user['id']}", None),
    )
    for method, path, body in mutations:
        response = client.request(method, path, headers=secured.write_headers(), json=body)
        assert response.status_code == 401, (method, path, response.text)
    assert client.get("/health").status_code == 200
    assert client.get("/").status_code == 200
    assert client.get("/static/app.js").status_code == 200


def test_login_session_cookie_and_logout_are_server_enforced(secured) -> None:
    client = secured.client
    token = client.cookies[secured.config.cookie_name]
    session = client.get("/api/auth/session")
    assert session.status_code == 200
    assert session.json()["mode"] == "secure"
    assert session.json()["user"]["id"] == secured.user["id"]
    assert {row["id"] for row in session.json()["workspaces"]} == {"acme", "beta"}
    assert session.json()["csrf_token"] == secured.csrf
    assert token not in session.text
    assert PASSWORD not in session.text
    assert session.headers["cache-control"] == "no-store"
    assert client.post("/api/auth/logout").status_code == 403
    assert client.get("/api/auth/session").status_code == 200
    assert client.post("/api/auth/logout", headers=secured.write_headers()).status_code == 200
    assert client.get("/api/auth/session").status_code == 401
    # Restoring the browser cookie cannot revive a logged-out server session.
    client.cookies.set(secured.config.cookie_name, token)
    assert client.get("/api/summary", headers=secured.read_headers()).status_code == 401


def test_https_login_sets_host_only_secure_httponly_cookie(secured) -> None:
    origin = "https://localhost:3100"
    config = SecurityConfig(data_dir=secured.config.data_dir, public_origin=origin)
    registry = WorkspaceRegistry(config, secured.identity)
    try:
        with TestClient(create_app(config, secured.identity, registry), base_url=origin) as client:
            response = client.post(
                "/api/auth/login",
                headers={"Origin": origin},
                json={"username": "operator", "password": PASSWORD},
            )
            assert response.status_code == 200
            cookie = response.headers["set-cookie"]
            assert cookie.startswith("__Host-browserops-session=")
            for attribute in ("HttpOnly", "Secure", "SameSite=strict", "Path=/"):
                assert attribute in cookie
            assert "Domain=" not in cookie
            assert client.cookies[config.cookie_name] not in response.text
            assert response.headers["strict-transport-security"] == "max-age=31536000"
    finally:
        registry.close()


def test_login_rejects_missing_cross_origin_duplicate_origin_and_bad_credentials(secured) -> None:
    client = secured.client
    body = {"username": "operator", "password": PASSWORD}
    for headers in (
        {},
        {"Origin": "https://attacker.example"},
        {"Origin": "null"},
        {"Origin": ORIGIN + "/"},
        [("Origin", ORIGIN), ("Origin", ORIGIN)],
    ):
        response = client.post("/api/auth/login", headers=headers, json=body)
        assert response.status_code == 403, response.text
    wrong = client.post(
        "/api/auth/login",
        headers={"Origin": ORIGIN},
        json={**body, "password": "invalid-password"},
    )
    unknown = client.post(
        "/api/auth/login",
        headers={"Origin": ORIGIN},
        json={"username": "unknown-user", "password": PASSWORD},
    )
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json() == unknown.json()
    too_long = client.post(
        "/api/auth/login",
        headers={"Origin": ORIGIN},
        json={**body, "password": "private-password-" * 30},
    )
    assert too_long.status_code == 422
    assert "private-password" not in too_long.text


def test_mutations_require_exact_origin_and_session_bound_csrf(secured) -> None:
    client = secured.client
    valid = secured.write_headers()
    attempts = [
        {key: value for key, value in valid.items() if key != "Origin"},
        {**valid, "Origin": "https://attacker.example"},
        {key: value for key, value in valid.items() if key != "X-CSRF-Token"},
        {**valid, "X-CSRF-Token": "incorrect-token"},
        [*valid.items(), ("X-CSRF-Token", secured.csrf)],
    ]
    other = secured.identity.login("operator", PASSWORD)
    attempts.append({**valid, "X-CSRF-Token": other.csrf_token})
    for headers in attempts:
        response = client.post("/approvals", headers=headers, json=proposal_payload())
        assert response.status_code == 403, response.text
    assert secured.acme.store.list_approvals() == []
    assert client.post("/approvals", headers=valid, json=proposal_payload()).status_code == 201


@pytest.mark.parametrize(
    "role,can_execute,can_approve",
    [
        ("viewer", False, False),
        ("operator", True, False),
        ("approver", False, True),
        ("admin", True, True),
    ],
)
def test_role_matrix_is_enforced_on_reads_submission_cancellation_and_decisions(
    secured,
    role,
    can_execute,
    can_approve,
) -> None:
    secured.identity.set_membership(secured.user["id"], "acme", role)
    client = secured.client
    run = seed_run(secured, secured.acme, "RUN-ROLE-EXISTING")
    proposer = secured.identity.create_user("proposal-owner", PASSWORD)
    secured.identity.set_membership(proposer["id"], "acme", "operator")
    with TestClient(client.app, base_url=ORIGIN) as proposer_client:
        login = proposer_client.post(
            "/api/auth/login",
            headers={"Origin": ORIGIN},
            json={"username": "proposal-owner", "password": PASSWORD},
        )
        assert login.status_code == 200
        records = []
        for marker in ("security-proposal", "security-rejected"):
            proposal = proposer_client.post(
                "/approvals",
                headers={
                    **secured.write_headers(key=marker),
                    "X-CSRF-Token": login.json()["csrf_token"],
                },
                json=proposal_payload(),
            )
            assert proposal.status_code == 201, proposal.text
            records.append(proposal.json()["approval"])
    approval, rejected = records
    assert client.get("/crm/customers", headers=secured.read_headers()).status_code == 200
    assert client.get("/api/agent/runs", headers=secured.read_headers()).status_code == 200
    submissions = (
        ("/api/agent/runs", task_payload(), 202),
        (f"/api/agent/runs/{run['id']}/cancel", {}, 200),
        ("/approvals", proposal_payload(), 201),
    )
    for path, body, allowed_status in submissions:
        response = client.post(path, headers=secured.write_headers(), json=body)
        assert response.status_code == (allowed_status if can_execute else 403), response.text
    for record, decision in ((approval, "approve"), (rejected, "reject")):
        response = client.post(
            f"/approvals/{record['id']}/{decision}",
            headers=secured.write_headers(),
            json={"payload_sha256": record["operation"]["payload_sha256"]},
        )
        assert response.status_code == (200 if can_approve else 403), response.text
    for path in ("/api/workspace/members", "/api/workspace/audit"):
        assert client.get(path, headers=secured.read_headers()).status_code == (
            200 if role == "admin" else 403
        )


def test_same_object_ids_resolve_to_selected_workspace_without_stale_cache(secured) -> None:
    for workspace in (secured.acme, secured.beta):
        with sqlite3.connect(workspace.database_path) as connection:
            connection.execute(
                "UPDATE customers SET name=? WHERE id='CUST-0005'",
                (f"{workspace.name} Private",),
            )
            connection.execute(
                "UPDATE tickets SET title=? WHERE customer_id='CUST-0005'",
                (f"{workspace.name} Ticket",),
            )
        seed_run(secured, workspace, "RUN-SAME-ID")
    approval = seed_approval(secured.acme)
    secured.acme.store.approve_approval(approval["id"], "fixture-approver")
    for workspace in (secured.acme, secured.beta, secured.acme, secured.beta):
        headers = secured.read_headers(workspace.id)
        detail = secured.client.get("/crm/customers/CUST-0005", headers=headers)
        assert detail.status_code == 200
        assert detail.json()["customer"]["name"] == f"{workspace.name} Private"
        assert {row["title"] for row in detail.json()["tickets"]} == {f"{workspace.name} Ticket"}
        run = secured.client.get("/api/agent/runs/RUN-SAME-ID", headers=headers)
        assert run.json()["run"]["task_id"] == f"{workspace.id.upper()}-SECURITY-001"
        assert run.json()["run"]["workspace_id"] == workspace.id
        expected_count = int(workspace.id == "acme")
        summary = secured.client.get("/api/summary", headers=headers).json()
        assert summary["followups"] == expected_count
        assert secured.client.get("/followups", headers=headers).json()["count"] == expected_count
        assert secured.client.get("/approvals", headers=headers).json()["count"] == expected_count
        metadata = secured.client.get("/api/workspace", headers=headers).json()
        assert metadata == {
            "id": workspace.id,
            "name": workspace.name,
            "data_binding": workspace.data_binding,
        }
        assert detail.headers["cache-control"] == run.headers["cache-control"] == "no-store"
    assert secured.acme.database_path != secured.beta.database_path
    assert secured.acme.artifact_root != secured.beta.artifact_root
    assert secured.acme.data_binding != secured.beta.data_binding


def test_cross_workspace_run_and_approval_ids_cannot_read_or_mutate_the_source(secured) -> None:
    run = seed_run(secured, secured.acme, "RUN-ACME-ONLY")
    approval = seed_approval(secured.acme)
    secured.identity.set_membership(secured.user["id"], "beta", "admin")
    for suffix in ("", "/events"):
        assert (
            secured.client.get(
                f"/api/agent/runs/{run['id']}{suffix}",
                headers=secured.read_headers("beta"),
            ).status_code
            == 404
        )
    assert (
        secured.client.post(
            f"/api/agent/runs/{run['id']}/cancel",
            headers=secured.write_headers("beta"),
        ).status_code
        == 404
    )
    for decision in ("approve", "reject"):
        assert (
            secured.client.post(
                f"/approvals/{approval['id']}/{decision}",
                headers=secured.write_headers("beta"),
                json={"payload_sha256": "0" * 64},
            ).status_code
            == 404
        )
    assert secured.acme.store.get_agent_run(run["id"])["status"] == "queued"
    assert secured.acme.store.get_approval(approval["id"])["status"] == "pending"
    assert secured.beta.store.list_followups() == []


def test_workspace_membership_and_role_changes_take_effect_on_current_session(secured) -> None:
    headers = secured.write_headers("beta")
    assert (
        secured.client.post("/api/agent/runs", headers=headers, json=task_payload()).status_code
        == 202
    )
    secured.identity.set_membership(secured.user["id"], "beta", "viewer")
    assert (
        secured.client.post(
            "/api/agent/runs",
            headers=secured.write_headers("beta"),
            json=task_payload(),
        ).status_code
        == 403
    )
    assert (
        secured.client.get("/crm/customers", headers=secured.read_headers("beta")).status_code
        == 200
    )
    secured.identity.remove_membership(secured.user["id"], "beta")
    for path in ("/api/workspace", "/crm/customers", "/api/agent/runs", "/api/summary"):
        assert secured.client.get(path, headers=secured.read_headers("beta")).status_code == 404
    assert (
        secured.client.post(
            "/approvals",
            headers=secured.write_headers("beta"),
            json=proposal_payload(),
        ).status_code
        == 404
    )
    assert secured.client.get("/crm/customers", headers=secured.read_headers()).status_code == 200
    session = secured.client.get("/api/auth/session").json()
    assert [workspace["id"] for workspace in session["workspaces"]] == ["acme"]


def test_idempotency_keys_are_scoped_to_workspace_and_server_actor(secured) -> None:
    runs = []
    for workspace in ("acme", "beta"):
        headers = secured.write_headers(workspace, key="same-public-idempotency-key")
        first = secured.client.post("/api/agent/runs", headers=headers, json=task_payload())
        replay = secured.client.post("/api/agent/runs", headers=headers, json=task_payload())
        assert first.status_code == replay.status_code == 202
        assert first.json()["created"] is True
        assert replay.json()["created"] is False
        assert first.json()["run"]["id"] == replay.json()["run"]["id"]
        run = first.json()["run"]
        assert run["workspace_id"] == workspace
        assert run["submitted_by"] == secured.user["id"]
        runs.append(run)
    assert runs[0]["id"] != runs[1]["id"]
    forged = secured.client.post(
        "/api/agent/runs",
        headers=secured.write_headers(),
        json={**task_payload(), "submitted_by": "administrator", "workspace_id": "beta"},
    )
    assert forged.status_code == 422
    assert secured.acme.store.list_agent_runs(100)[0]["submitted_by"] == secured.user["id"]


def test_proposal_and_decision_actor_labels_cannot_impersonate_another_user(secured) -> None:
    secured.identity.set_membership(secured.user["id"], "acme", "admin")
    response = secured.client.post(
        "/approvals",
        headers=secured.write_headers(),
        json=proposal_payload(created_by="forged-administrator"),
    )
    assert response.status_code == 201
    approval = response.json()["approval"]
    assert approval["created_by"] == secured.user["id"]
    decision = secured.client.post(
        f"/approvals/{approval['id']}/approve",
        headers=secured.write_headers(),
        json={
            "approver": "forged-administrator",
            "payload_sha256": approval["operation"]["payload_sha256"],
        },
    )
    assert decision.status_code == 200
    assert decision.json()["approval"]["decided_by"] == secured.user["id"]
    operation = decision.json()["approval"]["operation"]
    assert operation["status"] == "ready"
    assert secured.acme.store.list_followups() == []
    executed = secured.client.post(
        f"/api/operations/{operation['id']}/execute",
        headers=secured.write_headers(),
        json={"payload_sha256": operation["payload_sha256"]},
    )
    assert executed.status_code == 200, executed.text
    assert executed.json()["operation"]["executed_by"] == secured.user["id"]
    assert executed.json()["verified"] is True


def test_ambiguous_headers_and_invalid_credentials_never_fall_back_to_session(secured) -> None:
    client = secured.client
    assert client.get("/crm/customers").status_code == 400
    assert (
        client.get(
            "/crm/customers",
            headers=[("X-Workspace-ID", "acme"), ("X-Workspace-ID", "beta")],
        ).status_code
        == 400
    )
    for workspace in ("../acme", "/tmp", "acme,beta", "does-not-exist"):
        assert (
            client.get("/crm/customers", headers=secured.read_headers(workspace)).status_code == 404
        )
    for authorization in ("Bearer invalid", "Basic invalid", "Bearer  malformed"):
        assert (
            client.get(
                "/crm/customers",
                headers={**secured.read_headers(), "Authorization": authorization},
            ).status_code
            == 401
        )
    token = client.cookies[secured.config.cookie_name]
    assert (
        client.get(
            "/crm/customers",
            headers={
                **secured.read_headers(),
                "Cookie": f"{secured.config.cookie_name}={token}; "
                f"{secured.config.cookie_name}={token}",
            },
        ).status_code
        == 401
    )
    capability = issue_capability(secured)
    for cookie_header in (
        f"{secured.config.cookie_name}={token}; {secured.config.cookie_name} = {token}",
        f"{secured.config.cookie_name} = {token}; {secured.config.cookie_name}={token}",
    ):
        assert (
            client.get(
                "/crm/customers",
                headers={**secured.read_headers(), "Cookie": cookie_header},
            ).status_code
            == 401
        )
    assert (
        client.get(
            "/crm/customers",
            headers={
                **secured.read_headers(),
                "Cookie": f"{secured.config.cookie_name} = {token}",
                "Authorization": f"Bearer {capability}",
            },
        ).status_code
        == 401
    )
    client.cookies.clear()
    assert (
        client.get(
            "/crm/customers",
            headers=[
                ("X-Workspace-ID", "acme"),
                ("Authorization", f"Bearer {capability}"),
                ("Authorization", f"Bearer {capability}"),
            ],
        ).status_code
        == 401
    )


def test_worker_capability_is_bound_to_one_workspace_and_business_reads_only(secured) -> None:
    token = issue_capability(secured)
    client = secured.client
    client.cookies.clear()
    headers = {"Authorization": f"Bearer {token}", "X-Workspace-ID": "acme"}
    for path in (
        "/api/workspace",
        "/api/summary",
        "/crm/customers",
        "/crm/customers/CUST-0005",
        "/tickets",
        "/followups",
        "/approvals",
    ):
        assert client.get(path, headers=headers).status_code == 200, path
        assert client.head(path, headers=headers).status_code == 200, path
    assert client.get("/api/auth/session", headers=headers).status_code == 401
    for path in ("/api/agent/runs", "/api/workspace/members", "/api/workspace/audit"):
        assert client.get(path, headers=headers).status_code == 403
    for path, body in (("/api/agent/runs", task_payload()), ("/approvals", proposal_payload())):
        response = client.post(
            path,
            headers={**headers, "Idempotency-Key": uuid4().hex},
            json=body,
        )
        assert response.status_code == 403
    assert (
        client.get(
            "/crm/customers",
            headers={**headers, "X-Workspace-ID": "beta"},
        ).status_code
        == 404
    )
    secured.identity.set_membership(secured.user["id"], "acme", "viewer")
    assert client.get("/crm/customers", headers=headers).status_code == 401


def test_only_admin_can_manage_members_and_audit_omits_sensitive_request_content(secured) -> None:
    client = secured.client
    colleague = secured.identity.create_user("colleague", PASSWORD)
    path = f"/api/workspace/members/{colleague['id']}"
    assert (
        client.put(path, headers=secured.write_headers(), json={"role": "admin"}).status_code == 403
    )
    assert secured.identity.membership(colleague["id"], "acme") is None
    secured.identity.set_membership(secured.user["id"], "acme", "admin")
    response = client.put(path, headers=secured.write_headers(), json={"role": "viewer"})
    assert response.status_code == 200
    assert response.json() == {"member": {"user_id": colleague["id"], "role": "viewer"}}
    assert secured.identity.membership(colleague["id"], "beta") is None
    assert (
        client.put(path, headers=secured.write_headers(), json={"role": "superuser"}).status_code
        == 422
    )
    assert (
        client.put(
            path,
            headers=secured.write_headers(),
            json={"role": "admin", "workspace_id": "beta"},
        ).status_code
        == 422
    )
    assert (
        client.delete(
            f"/api/workspace/members/{secured.user['id']}",
            headers=secured.write_headers(),
        ).status_code
        == 409
    )
    assert client.delete(path, headers=secured.write_headers()).json()["removed"] is True
    assert secured.identity.membership(colleague["id"], "acme") is None

    private_task = task_payload("PRIVATE-TASK-TEXT-DO-NOT-LOG")
    assert (
        client.post(
            "/api/agent/runs",
            headers=secured.write_headers(key="PRIVATE-IDEMPOTENCY-KEY"),
            json=private_task,
        ).status_code
        == 202
    )
    audit = client.get("/api/workspace/audit", headers=secured.read_headers())
    assert audit.status_code == 200
    assert any(row["action"] == "http.mutation" for row in audit.json()["items"])
    assert all(row["workspace_id"] == "acme" for row in audit.json()["items"])
    member_events = [
        row
        for row in audit.json()["items"]
        if row["action"] in {"membership.changed", "membership.removed"}
        and row["target"].startswith(colleague["id"])
    ]
    assert [row["action"] for row in member_events] == [
        "membership.removed",
        "membership.changed",
    ]
    assert all(row["user_id"] == secured.user["id"] for row in member_events)
    assert [row["target"] for row in member_events] == [
        colleague["id"],
        f"{colleague['id']}:viewer",
    ]
    for secret in (
        PASSWORD,
        secured.csrf,
        client.cookies[secured.config.cookie_name],
        "PRIVATE-TASK-TEXT-DO-NOT-LOG",
        "PRIVATE-IDEMPOTENCY-KEY",
        str(secured.acme.database_path),
    ):
        assert secret not in audit.text
    assert secured.user["id"] in audit.text


def test_registry_and_app_reject_a_control_database_from_another_deployment(
    secured,
    tmp_path,
) -> None:
    foreign_identity = IdentityStore(tmp_path / "another-deployment" / "identity.sqlite3")
    try:
        with pytest.raises(ValueError, match="configured identity database"):
            WorkspaceRegistry(secured.config, foreign_identity)
        with pytest.raises(ValueError, match="configured identity database"):
            create_app(secured.config, foreign_identity)
        with pytest.raises(ValueError, match="same identity store"):
            create_app(secured.config, foreign_identity, secured.registry)
        different_config = SecurityConfig(
            data_dir=tmp_path / "different-data",
            public_origin=ORIGIN,
            allow_insecure_http=True,
        )
        with pytest.raises(ValueError, match="security configurations must match"):
            create_app(different_config, secured.identity, secured.registry)
    finally:
        foreign_identity.close()


def test_registry_rejects_traversal_and_symlink_escape(secured, tmp_path) -> None:
    for workspace_id in ("../outside", "/absolute", "a/b", "a\\b", ".", "", "x" * 65):
        with pytest.raises(ValueError):
            secured.registry.provision(workspace_id, "Unsafe")
    outside = tmp_path / "outside"
    outside.mkdir()
    (secured.registry.root / "linked").symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError):
        secured.registry.provision("linked", "Linked")
    assert list(outside.iterdir()) == []
    secured.acme.artifact_root.rmdir()
    secured.acme.artifact_root.symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError):
        secured.registry.get("acme")
    # Even a previously cached context is revalidated before HTTP access.
    assert secured.client.get("/api/workspace", headers=secured.read_headers()).status_code == 404


def test_registry_rejects_foreign_binding_before_opening_or_returning_cached_store(secured) -> None:
    with sqlite3.connect(secured.acme.database_path) as connection:
        connection.execute("UPDATE workspace_binding SET workspace_id='beta'")
    with pytest.raises(ValueError, match="different workspace"):
        secured.registry.get("acme")
    assert secured.client.get("/crm/customers", headers=secured.read_headers()).status_code == 404
    assert (
        secured.client.get(
            "/crm/customers",
            headers=secured.read_headers("beta"),
        ).status_code
        == 200
    )
    with sqlite3.connect(secured.acme.database_path) as connection:
        connection.execute(
            "UPDATE workspace_binding SET workspace_id='acme',data_binding=?",
            (str(uuid4()),),
        )
    with pytest.raises(ValueError, match="binding changed"):
        secured.registry.get("acme")


def test_registry_does_not_silently_bind_an_unprovisioned_legacy_database(secured) -> None:
    secured.identity.create_workspace("unbound", "Unbound")
    root = secured.registry.root / "unbound"
    (root / "artifacts").mkdir(parents=True)
    database = root / "data.sqlite3"
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE unrelated(value TEXT)")
        connection.execute("INSERT INTO unrelated VALUES('preserve-original')")
    with pytest.raises(ValueError, match="no trusted binding"):
        secured.registry.get("unbound")
    with sqlite3.connect(database) as connection:
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master")}
        assert tables == {"unrelated"}
        assert (
            connection.execute("SELECT value FROM unrelated").fetchone()[0] == "preserve-original"
        )


def test_explicit_legacy_import_copies_live_wal_data_and_leaves_source_independent(
    secured, tmp_path
) -> None:
    source = DemoStore(tmp_path / "legacy.sqlite3")
    try:
        approval, _created = source.create_approval(
            **proposal_payload(),
            idempotency_key="legacy-pending-approval",
            created_by="legacy-user",
        )
        imported = secured.registry.provision(
            "imported",
            "Imported",
            import_database=Path(source.db_path),
        )
        restored = imported.store.get_approval(approval["id"])
        assert restored is not None and restored["status"] == "pending"
        imported.store.approve_approval(approval["id"], "new-workspace-approver")
        assert source.get_approval(approval["id"])["status"] == "pending"
        assert source.list_followups() == []
        assert len(imported.store.list_followups()) == 1
        with sqlite3.connect(source.db_path) as connection:
            assert (
                connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE name='workspace_binding'",
                ).fetchone()
                is None
            )
        with pytest.raises(ValueError, match="different workspace"):
            secured.registry.provision(
                "wrongcopy", "Wrong Copy", import_database=imported.database_path
            )
        assert secured.identity.get_workspace("wrongcopy") is None
    finally:
        source.close()
