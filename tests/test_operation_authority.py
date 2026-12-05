"""Persistent authority versions and identity-to-workspace transaction boundaries."""

from __future__ import annotations

import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from browserops_demo.identity import AuthorizationError, IdentityStore

PASSWORD = "operation-authority-test-password"


@pytest.fixture
def authority(tmp_path):
    identity = IdentityStore(tmp_path / "identity.sqlite3")
    identity.create_workspace("alpha", "Alpha")
    identity.create_workspace("beta", "Beta")
    user = identity.create_user("operator", PASSWORD)
    identity.set_membership(user["id"], "alpha", "operator")
    identity.set_membership(user["id"], "beta", "operator")
    session = identity.login("operator", PASSWORD)
    try:
        yield identity, user["id"], session
    finally:
        identity.close()


@pytest.mark.parametrize("change", ["demote", "remove", "disable", "password", "same_role"])
def test_old_authority_cannot_revive_after_regrant_or_reenable(authority, change) -> None:
    identity, user_id, _ = authority
    stamp = identity.authority_stamp(user_id, "alpha", "proposal.create")
    if change == "demote":
        identity.set_membership(user_id, "alpha", "viewer")
        identity.set_membership(user_id, "alpha", "operator")
    elif change == "remove":
        identity.remove_membership(user_id, "alpha")
        identity.set_membership(user_id, "alpha", "operator")
    elif change == "disable":
        identity.set_user_active(user_id, False)
        identity.set_user_active(user_id, True)
    elif change == "password":
        identity.set_password("operator", "new-operation-authority-password")
    else:
        identity.set_membership(user_id, "alpha", "operator")
    assert identity.membership(user_id, "alpha") == "operator"
    with pytest.raises(AuthorizationError, match="authorization_revoked"):
        identity.assert_authority_stamp(stamp, "alpha", "proposal.create")
    other = IdentityStore(identity.path)
    try:
        with pytest.raises(AuthorizationError):
            other.assert_authority_stamp(stamp, "alpha", "proposal.create")
        other.assert_authority_stamp(
            identity.authority_stamp(user_id, "alpha", "proposal.create"),
            "alpha",
            "proposal.create",
        )
    finally:
        other.close()


def test_workspace_membership_change_does_not_revoke_another_workspace(authority) -> None:
    identity, user_id, _ = authority
    alpha = identity.authority_stamp(user_id, "alpha", "operation.execute")
    identity.remove_membership(user_id, "beta")
    identity.set_membership(user_id, "beta", "operator")
    identity.assert_authority_stamp(alpha, "alpha", "operation.execute")
    with pytest.raises(AuthorizationError):
        identity.assert_authority_stamp(alpha, "beta", "operation.execute")


@pytest.mark.parametrize("credential", [None, "invalid", "other_user", "logged_out"])
def test_operation_guard_requires_the_same_active_session_actor(authority, credential) -> None:
    identity, user_id, session = authority
    token = credential
    if credential == "other_user":
        other = identity.create_user("second", PASSWORD)
        identity.set_membership(other["id"], "alpha", "operator")
        token = identity.login("second", PASSWORD).token
    elif credential == "logged_out":
        token = session.token
        identity.logout(token)
    with pytest.raises(AuthorizationError) as error:
        with identity.operation_guard(
            workspace_id="alpha",
            actor_id=user_id,
            session_token=token,
            permission="operation.execute",
        ):
            pytest.fail("invalid session reached the operation")
    assert error.value.code == "session_invalid"
    assert error.value.status_code == 401
    assert not identity._connection.in_transaction


def test_guard_serializes_other_connection_revocation_and_releases_after_failure(authority) -> None:
    identity, user_id, session = authority
    other = IdentityStore(identity.path)
    entered = threading.Event()

    def revoke():
        entered.set()
        other.set_membership(user_id, "alpha", "viewer")

    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            with pytest.raises(RuntimeError, match="simulated rollback"):
                with identity.operation_guard(
                    workspace_id="alpha",
                    actor_id=user_id,
                    session_token=session.token,
                    permission="operation.execute",
                ):
                    future = pool.submit(revoke)
                    assert entered.wait(timeout=2)
                    with pytest.raises(TimeoutError):
                        future.result(timeout=0.05)
                    identity.assert_operation_actor(
                        workspace_id="alpha",
                        actor_id=user_id,
                        session_token=session.token,
                        permission="operation.execute",
                    )
                    raise RuntimeError("simulated rollback")
            future.result(timeout=3)
        assert not identity._connection.in_transaction
        assert identity.membership(user_id, "alpha") == "viewer"
        with pytest.raises(AuthorizationError):
            with identity.operation_guard(
                workspace_id="alpha",
                actor_id=user_id,
                session_token=session.token,
                permission="operation.execute",
            ):
                pytest.fail("revoked actor reached the operation")
    finally:
        other.close()


def test_session_clock_is_rechecked_after_waiting_for_workspace_lock(
    authority, monkeypatch
) -> None:
    identity, user_id, _ = authority
    clock = [1000.0]
    monkeypatch.setattr(identity, "_now", lambda: clock[0])
    session = identity.login("operator", PASSWORD)
    with identity.operation_guard(
        workspace_id="alpha",
        actor_id=user_id,
        session_token=session.token,
        permission="operation.execute",
    ):
        clock[0] += 1800
        with pytest.raises(AuthorizationError, match="session_invalid"):
            identity.assert_operation_actor(
                workspace_id="alpha",
                actor_id=user_id,
                session_token=session.token,
                permission="operation.execute",
            )


def test_nested_guard_cannot_release_outer_transaction(authority) -> None:
    identity, user_id, session = authority
    args = {
        "workspace_id": "alpha",
        "actor_id": user_id,
        "session_token": session.token,
        "permission": "operation.execute",
    }
    with identity.operation_guard(**args):
        with pytest.raises(RuntimeError, match="cannot be nested"):
            with identity.operation_guard(**args):
                pytest.fail("nested operation guard started")
        assert identity._connection.in_transaction


def test_round6_identity_upgrade_preserves_accounts_sessions_and_memberships(authority) -> None:
    identity, user_id, session = authority
    # Materialize the Round 6 schema exactly, retaining its real users and session.
    with sqlite3.connect(identity.path) as db:
        db.execute("DROP TABLE membership_authority")
        db.execute("DROP TABLE identity_schema_meta")
        db.execute("ALTER TABLE users DROP COLUMN authority_version")
        # Round 6 also predates attempt-bound service credentials. Keeping the
        # new columns while deleting their schema version is corruption, not a
        # legacy installation, and the production migration must reject it.
        db.execute("DROP TABLE service_tokens")
        db.execute(
            "CREATE TABLE service_tokens (token_hash TEXT PRIMARY KEY, "
            "workspace_id TEXT NOT NULL REFERENCES workspaces(id), "
            "user_id TEXT NOT NULL REFERENCES users(id), expires_at REAL NOT NULL)"
        )
    barrier = threading.Barrier(2)

    def reopen():
        barrier.wait(timeout=3)
        migrated = IdentityStore(identity.path)
        try:
            assert migrated.authenticate_session(session.token) is not None
            return migrated.authority_stamp(user_id, "alpha", "operation.execute")
        finally:
            migrated.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.submit(reopen), pool.submit(reopen)
        left, right = first.result(timeout=10), second.result(timeout=10)
    assert left == right
    assert left["user_version"] == left["membership_version"] == 1
    assert identity.get_user("operator")["id"] == user_id
