"""Authentication storage and capability boundaries, independent of the HTTP layer."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from browserops_demo.identity import AuthenticationError, IdentityStore, RateLimitError
from browserops_demo.security import (
    SESSION_IDLE_SECONDS,
    SESSION_TTL_SECONDS,
    SecurityConfig,
    allows,
)
from browserops_demo.workspaces import WorkspaceContext, WorkspaceRegistry

PASSWORD = "correct-horse-battery-42"


@pytest.fixture
def identities(tmp_path: Path) -> Iterator[tuple[IdentityStore, dict, WorkspaceContext, dict]]:
    identity = IdentityStore(tmp_path / "identity.sqlite3")
    registry = WorkspaceRegistry(SecurityConfig(data_dir=tmp_path), identity)
    context = registry.provision("acme", "Acme")
    user = identity.create_user("operator", PASSWORD, "Operations User")
    identity.set_membership(user["id"], "acme", "operator")
    task = {
        "task_id": "IDENTITY-READ",
        "instruction": "Read CUST-0005.",
        "goal": {"kind": "customer_lookup", "customer_id": "CUST-0005"},
    }
    context.store.create_agent_run(
        "RUN-IDENTITY-READ",
        task["task_id"],
        json.dumps(task),
        "fixture",
        "identity-read-key",
        submitted_by=user["id"],
        workspace_id=context.id,
    )
    run = context.store.claim_next_agent_run(worker_id="identity-worker", lease_seconds=3600)
    assert run is not None
    try:
        yield identity, user, context, run
    finally:
        registry.close()
        identity.close()


def test_password_hashing_and_tokens_do_not_persist_bearer_secrets(identities) -> None:
    identity, user, context, run = identities
    identity.create_user("colleague", PASSWORD)
    grant = identity.login(" Operator ", PASSWORD)
    capability = identity.issue_service_token("acme", user["id"], context=context, run=run)
    identity.audit("agent.submitted", user_id=user["id"], workspace_id="acme", target="RUN-1")

    with sqlite3.connect(identity.path) as connection:
        hashes = [row[0] for row in connection.execute("SELECT password_hash FROM users")]
        dump = "\n".join(connection.iterdump())
    assert len(set(hashes)) == 2  # Equal passwords have independently generated salts.
    assert all(value.startswith("scrypt$32768$8$3$") for value in hashes)
    for secret in (PASSWORD, grant.token, capability):
        assert secret not in dump

    public = json.dumps(
        {
            "user": identity.get_user("operator"),
            "members": identity.list_members("acme"),
            "workspaces": identity.list_workspaces(user["id"]),
            "audit": identity.list_audit("acme"),
        }
    )
    for secret in (PASSWORD, grant.token, grant.csrf_token, capability, *hashes):
        assert secret not in public
    assert grant.user == user
    assert grant.token != grant.csrf_token
    assert identity.authenticate_session(grant.token) is not None
    assert identity.authenticate_service_token(capability, context=context) == {
        "workspace_id": "acme",
        "user_id": user["id"],
    }


def test_wrong_password_unknown_account_and_disabled_account_are_indistinguishable(
    identities,
) -> None:
    identity, user, context, run = identities
    errors = []
    for username, password in (("operator", "incorrect-password"), ("unknown", PASSWORD)):
        with pytest.raises(AuthenticationError) as error:
            identity.login(username, password)
        errors.append(str(error.value))
    identity.set_user_active(user["id"], False)
    with pytest.raises(AuthenticationError) as error:
        identity.login("operator", PASSWORD)
    errors.append(str(error.value))
    assert errors == ["invalid username or password"] * 3


@pytest.mark.parametrize("password", ["short", "x" * 257])
def test_password_limits_are_applied_before_creating_an_account(tmp_path, password) -> None:
    identity = IdentityStore(tmp_path / "identity.sqlite3")
    try:
        with pytest.raises(ValueError):
            identity.create_user("operator", password)
        assert identity.get_user("operator") is None
    finally:
        identity.close()


def test_idle_expiry_is_enforced_at_the_boundary(identities, monkeypatch) -> None:
    identity, _user, context, run = identities
    now = [1_000_000.0]
    monkeypatch.setattr(identity, "_now", lambda: now[0])
    grant = identity.login("operator", PASSWORD)
    now[0] += SESSION_IDLE_SECONDS - 1
    assert identity.authenticate_session(grant.token) is not None
    now[0] += SESSION_IDLE_SECONDS
    assert identity.authenticate_session(grant.token) is None
    now[0] -= SESSION_IDLE_SECONDS
    assert identity.authenticate_session(grant.token) is None  # Expiry deletes the session.


def test_activity_never_extends_the_absolute_session_lifetime(identities, monkeypatch) -> None:
    identity, _user, context, run = identities
    now = [1_000_000.0]
    monkeypatch.setattr(identity, "_now", lambda: now[0])
    grant = identity.login("operator", PASSWORD)
    assert grant.expires_at == now[0] + SESSION_TTL_SECONDS
    while now[0] + SESSION_IDLE_SECONDS - 1 < grant.expires_at:
        now[0] += SESSION_IDLE_SECONDS - 1
        current = identity.authenticate_session(grant.token)
        assert current is not None
        assert current.expires_at == grant.expires_at
    now[0] = grant.expires_at
    assert identity.authenticate_session(grant.token) is None


def test_logout_is_server_side_and_does_not_revoke_other_sessions(identities) -> None:
    identity, _user, context, run = identities
    first = identity.login("operator", PASSWORD)
    second = identity.login("operator", PASSWORD)
    assert first.token != second.token
    assert first.csrf_token != second.csrf_token
    identity.logout(first.token)
    identity.logout(first.token)
    assert identity.authenticate_session(first.token) is None
    assert identity.authenticate_session(second.token) is not None


def test_password_reset_revokes_sessions_and_worker_capabilities(identities) -> None:
    identity, user, context, run = identities
    grant = identity.login("operator", PASSWORD)
    capability = identity.issue_service_token("acme", user["id"], context=context, run=run)
    identity.set_password("operator", "replacement-password-93")
    assert identity.authenticate_session(grant.token) is None
    assert identity.authenticate_service_token(capability, context=context) is None
    with pytest.raises(AuthenticationError):
        identity.login("operator", PASSWORD)
    assert identity.login("operator", "replacement-password-93").user == user


def test_disabling_user_revokes_existing_credentials_across_store_instances(identities) -> None:
    identity, user, context, run = identities
    grant = identity.login("operator", PASSWORD)
    capability = identity.issue_service_token("acme", user["id"], context=context, run=run)
    administrative_connection = IdentityStore(identity.path)
    try:
        administrative_connection.set_user_active(user["id"], False)
        assert identity.authenticate_session(grant.token) is None
        assert identity.authenticate_service_token(capability, context=context) is None
        assert identity.membership(user["id"], "acme") is None
        assert identity.list_workspaces(user["id"]) == []
        administrative_connection.set_user_active(user["id"], True)
        assert identity.authenticate_session(grant.token) is None
        assert identity.authenticate_service_token(capability, context=context) is None
    finally:
        administrative_connection.close()


def test_worker_capability_checks_current_membership_and_expiry(identities, monkeypatch) -> None:
    identity, user, context, run = identities
    now = [1_000_000.0]
    monkeypatch.setattr(identity, "_now", lambda: now[0])
    token = identity.issue_service_token(
        "acme", user["id"], ttl_seconds=300, context=context, run=run
    )
    assert identity.authenticate_service_token(token, context=context) is not None
    identity.set_membership(user["id"], "acme", "viewer")
    assert identity.authenticate_service_token(token, context=context) is None
    with pytest.raises(AuthenticationError):
        identity.issue_service_token("acme", user["id"], context=context, run=run)
    identity.set_membership(user["id"], "acme", "operator")
    assert identity.authenticate_service_token(token, context=context) is None
    token = identity.issue_service_token(
        "acme", user["id"], ttl_seconds=300, context=context, run=run
    )
    now[0] += 300
    assert identity.authenticate_service_token(token, context=context) is None
    token = identity.issue_service_token("acme", user["id"], context=context, run=run)
    identity.remove_membership(user["id"], "acme")
    assert identity.authenticate_service_token(token, context=context) is None
    identity.set_membership(user["id"], "acme", "operator")
    assert identity.authenticate_service_token(token, context=context) is None
    token = identity.issue_service_token("acme", user["id"], context=context, run=run)
    identity.revoke_service_token(token)
    assert identity.authenticate_service_token(token, context=context) is None


def test_session_and_worker_token_namespaces_cannot_be_interchanged(identities) -> None:
    identity, user, context, run = identities
    grant = identity.login("operator", PASSWORD)
    worker_token = identity.issue_service_token("acme", user["id"], context=context, run=run)
    assert identity.authenticate_session(worker_token) is None
    assert identity.authenticate_service_token(grant.token, context=context) is None
    for malformed in (None, "", "bos_", "bow_", "bos_" + "a" * 44, "bow_" + "a" * 43):
        assert identity.authenticate_session(malformed) is None
        assert identity.authenticate_service_token(malformed, context=context) is None


@pytest.mark.parametrize("ttl", [0, -1, 3601, float("inf"), float("nan"), True])
def test_worker_capability_lifetime_is_bounded(identities, ttl) -> None:
    identity, user, context, run = identities
    with pytest.raises(ValueError):
        identity.issue_service_token("acme", user["id"], ttl_seconds=ttl, context=context, run=run)


def test_account_rate_limit_survives_reopening_the_database(identities, monkeypatch) -> None:
    identity, _user, context, run = identities
    now = [1_000_000.0]
    monkeypatch.setattr(identity, "_now", lambda: now[0])
    for attempt in range(10):
        with pytest.raises(AuthenticationError, match="invalid username or password"):
            identity.login("operator", "wrong-password", peer=f"peer-{attempt}")
    reopened = IdentityStore(identity.path)
    monkeypatch.setattr(reopened, "_now", lambda: now[0])
    try:
        with pytest.raises(RateLimitError):
            reopened.login("operator", PASSWORD, peer="another-peer")
        now[0] += 300
        assert (
            reopened.login("operator", PASSWORD, peer="another-peer").user["username"] == "operator"
        )
    finally:
        reopened.close()


def test_last_active_admin_cannot_be_removed_demoted_or_disabled(identities) -> None:
    identity, user, context, run = identities
    identity.set_membership(user["id"], "acme", "admin")
    for action in (
        lambda: identity.set_membership(user["id"], "acme", "viewer"),
        lambda: identity.remove_membership(user["id"], "acme"),
        lambda: identity.set_user_active(user["id"], False),
    ):
        with pytest.raises(ValueError, match="last active workspace administrator"):
            action()
    assert identity.membership(user["id"], "acme") == "admin"
    colleague = identity.create_user("colleague", PASSWORD)
    identity.set_membership(colleague["id"], "acme", "admin")
    identity.set_membership(user["id"], "acme", "viewer")
    assert identity.membership(user["id"], "acme") == "viewer"


def test_role_permissions_fail_closed_and_separate_execution_from_approval() -> None:
    assert allows("viewer", "read")
    assert not allows("viewer", "agent.submit")
    assert allows("operator", "agent.submit")
    assert allows("operator", "proposal.create")
    assert not allows("operator", "approval.decide")
    assert allows("approver", "approval.decide")
    assert not allows("approver", "agent.submit")
    assert allows("admin", "members.manage")
    for role in (None, "", "ADMIN", "superuser"):
        assert not allows(role, "read")
    assert not allows("admin", "invented.permission")


def test_audit_metadata_rejects_accidental_token_and_control_character_logging(identities) -> None:
    identity, user, context, run = identities
    grant = identity.login("operator", PASSWORD)
    capability = identity.issue_service_token("acme", user["id"], context=context, run=run)
    for unsafe in (grant.token, capability, "untrusted\nlog-line", "x" * 129):
        with pytest.raises(ValueError):
            identity.audit("request.denied", workspace_id="acme", target=unsafe)


def test_host_membership_changes_never_impersonate_the_affected_member(identities) -> None:
    identity, user, context, run = identities
    identity.set_membership(user["id"], "acme", "viewer")
    identity.remove_membership(user["id"], "acme")
    changes = [
        event
        for event in identity.list_audit("acme")
        if event["action"] in {"membership.changed", "membership.removed"}
    ]
    assert changes
    assert all(event["user_id"] is None for event in changes)
    assert changes[0]["target"] == user["id"]
    assert changes[1]["target"] == f"{user['id']}:viewer"


def test_secure_config_defaults_and_explicit_local_development_opt_in(
    monkeypatch, tmp_path
) -> None:
    for name in (
        "BROWSEROPS_AUTH_MODE",
        "BROWSEROPS_PUBLIC_ORIGIN",
        "BROWSEROPS_ALLOW_INSECURE_HTTP",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("BROWSEROPS_DATA_DIR", str(tmp_path))
    config = SecurityConfig.from_env()
    assert config.mode == "secure"
    assert config.secure_cookies
    assert config.cookie_name.startswith("__Host-")
    assert config.identity_path == tmp_path / "identity.sqlite3"
    local = SecurityConfig(
        data_dir=tmp_path,
        public_origin="http://127.0.0.1:3100",
        allow_insecure_http=True,
    )
    assert not local.secure_cookies
    assert local.cookie_name != config.cookie_name


@pytest.mark.parametrize(
    "origin,allow_http",
    [
        ("http://127.0.0.1:3100", False),
        ("http://example.com", True),
        ("https://admin:password@example.com", False),
        ("https://example.com/path", False),
        ("https://example.com?next=other", False),
        ("https://example.com#fragment", False),
        ("https://example.com\\attacker.test", False),
        ("https://example.com\n", False),
        ("https://example.com:0", False),
        ("null", False),
    ],
)
def test_unsafe_public_origins_are_rejected(origin, allow_http) -> None:
    with pytest.raises(ValueError):
        SecurityConfig(public_origin=origin, allow_insecure_http=allow_http)
