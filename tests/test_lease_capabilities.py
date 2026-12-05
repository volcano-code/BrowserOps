"""Lease-bound read authority, migration and cross-connection serialization."""

from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path
from threading import Event
from typing import Any

import pytest

from browserops_demo.identity import AuthorizationError, IdentityStore
from browserops_demo.security import SecurityConfig
from browserops_demo.store import DemoStore
from browserops_demo.workspaces import WorkspaceContext, WorkspaceRegistry


@dataclass
class LeaseWorkspace:
    identity: IdentityStore
    registry: WorkspaceRegistry
    context: WorkspaceContext
    user: dict[str, Any]
    run: dict[str, Any]
    now: list[float]

    def issue(self, *, ttl: float = 300, run: dict[str, Any] | None = None) -> str:
        return self.identity.issue_service_token(
            self.context.id,
            self.user["id"],
            ttl_seconds=ttl,
            context=self.context,
            run=self.run if run is None else run,
        )

    def authenticate(self, token: str) -> dict[str, str] | None:
        return self.identity.authenticate_service_token(token, context=self.context)


@pytest.fixture
def leased(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[LeaseWorkspace]:
    config = SecurityConfig(data_dir=tmp_path / "server")
    identity = IdentityStore(config.identity_path)
    registry = WorkspaceRegistry(config, identity)
    context = registry.provision("alpha", "Alpha")
    user = identity.create_user("operator", "lease-capability-password-42")
    identity.set_membership(user["id"], context.id, "operator")
    now = [context.store._queue_now()]
    monkeypatch.setattr(context.store, "_queue_now", lambda: now[0])
    monkeypatch.setattr(identity, "_now", lambda: now[0])
    task = {
        "task_id": "LEASE-READ",
        "instruction": "Read the record for CUST-0005.",
        "goal": {"kind": "customer_lookup", "customer_id": "CUST-0005"},
    }
    context.store.create_agent_run(
        "RUN-LEASE-READ",
        task["task_id"],
        json.dumps(task),
        "fixture",
        "lease-read-key",
        submitted_by=user["id"],
        workspace_id=context.id,
    )
    run = context.store.claim_next_agent_run(worker_id="lease-owner", lease_seconds=30)
    assert run is not None
    try:
        yield LeaseWorkspace(identity, registry, context, user, run, now)
    finally:
        registry.close()
        identity.close()


def _rows(leased: LeaseWorkspace) -> list[dict[str, Any]]:
    with sqlite3.connect(leased.identity.path) as connection:
        connection.row_factory = sqlite3.Row
        return [dict(row) for row in connection.execute("SELECT * FROM service_tokens")]


def test_token_binds_exact_attempt_without_copying_bearer_or_fence_secret(leased) -> None:
    token = leased.issue()
    assert leased.authenticate(token) == {
        "workspace_id": leased.context.id,
        "user_id": leased.user["id"],
    }
    (row,) = _rows(leased)
    assert row["run_id"] == leased.run["id"]
    assert row["worker_id"] == leased.run["worker_id"]
    assert row["attempt_count"] == 1
    assert row["data_binding"] == leased.context.data_binding
    assert (
        row["lease_token_hash"]
        == hashlib.sha256(leased.run["lease_token"].encode("ascii")).hexdigest()
    )
    assert token not in json.dumps(row)
    assert leased.run["lease_token"] not in json.dumps(row)


def test_expiry_denies_without_reaper_or_token_row_deletion(leased) -> None:
    token = leased.issue()
    leased.now[0] = leased.run["lease_expires_at"]
    assert leased.context.store.get_agent_run(leased.run["id"])["status"] == "running"
    assert leased.identity.identify_service_token(token) is not None  # Routing only.
    assert leased.authenticate(token) is None
    assert len(_rows(leased)) == 1 and _rows(leased)[0]["expires_at"] > leased.now[0]
    with pytest.raises(AuthorizationError, match="invalid_service_credentials"):
        leased.issue()


def test_cancellation_immediately_fences_reads_before_terminal_cleanup(leased) -> None:
    token = leased.issue()
    current = leased.context.store.request_agent_run_cancel(leased.run["id"])
    assert current["status"] == "running"
    assert current["cancel_requested_at"] is not None
    assert current["lease_expires_at"] > leased.now[0]
    assert leased.authenticate(token) is None
    assert len(_rows(leased)) == 1


@pytest.mark.parametrize("status", ["verified", "completed_unverified", "failed", "cancelled"])
def test_terminal_state_fences_capability_even_when_cleanup_did_not_run(leased, status) -> None:
    token = leased.issue()
    assert leased.context.store.finish_agent_run(
        leased.run["id"],
        status,
        None,
        worker_id=leased.run["worker_id"],
        lease_token=leased.run["lease_token"],
    )
    assert leased.authenticate(token) is None
    assert len(_rows(leased)) == 1


def test_reclaimed_attempt_with_same_worker_name_does_not_revive_old_token(leased) -> None:
    old = leased.issue()
    leased.now[0] = leased.run["lease_expires_at"]
    current = leased.context.store.claim_next_agent_run(
        run_id=leased.run["id"],
        worker_id=leased.run["worker_id"],
        lease_seconds=30,
    )
    assert current["attempt_count"] == 2
    assert current["lease_token"] != leased.run["lease_token"]
    assert leased.authenticate(old) is None
    with pytest.raises(AuthorizationError):
        leased.issue(run=leased.run)
    new = leased.issue(run=current)
    assert leased.authenticate(new) is not None
    assert leased.authenticate(old) is None
    assert len(_rows(leased)) == 2


def test_live_heartbeat_extends_read_authority_without_extending_token_ttl(leased) -> None:
    token = leased.issue(ttl=60)
    expiry = _rows(leased)[0]["expires_at"]
    leased.now[0] += 20
    renewed = leased.context.store.heartbeat_agent_run(
        leased.run["id"],
        worker_id=leased.run["worker_id"],
        lease_token=leased.run["lease_token"],
        lease_seconds=120,
    )
    assert renewed is not None
    leased.now[0] += 20
    assert leased.now[0] > leased.run["lease_expires_at"]
    assert leased.authenticate(token) is not None
    assert _rows(leased)[0]["expires_at"] == expiry
    leased.now[0] = expiry
    assert leased.authenticate(token) is None


@pytest.mark.parametrize(
    "field,value",
    [
        ("run_id", "RUN-OTHER"),
        ("worker_id", "different-worker"),
        ("attempt_count", 2),
        ("lease_token_hash", "a" * 64),
        ("data_binding", "00000000-0000-0000-0000-000000000000"),
    ],
)
def test_every_stored_attempt_binding_component_is_enforced(leased, field, value) -> None:
    token = leased.issue()
    with sqlite3.connect(leased.identity.path) as connection:
        connection.execute(f"UPDATE service_tokens SET {field}=?", (value,))
    assert leased.authenticate(token) is None


def test_actual_workspace_binding_and_run_provenance_are_rechecked(leased) -> None:
    token = leased.issue()
    with sqlite3.connect(leased.context.database_path) as connection:
        connection.execute("UPDATE workspace_binding SET data_binding=?", (str(uuid.uuid4()),))
    assert leased.authenticate(token) is None
    with sqlite3.connect(leased.context.database_path) as connection:
        connection.execute(
            "UPDATE workspace_binding SET data_binding=?", (leased.context.data_binding,)
        )
        connection.execute("UPDATE agent_runs SET submitted_by='different-subject'")
    assert leased.authenticate(token) is None


def test_other_workspace_or_mismatched_context_path_cannot_authorize_token(leased) -> None:
    token = leased.issue()
    other = leased.registry.provision("beta", "Beta")
    leased.identity.set_membership(leased.user["id"], "beta", "operator")
    assert leased.identity.authenticate_service_token(token, context=other) is None
    wrong = replace(leased.context, database_path=other.database_path)
    assert leased.identity.authenticate_service_token(token, context=wrong) is None
    stale = replace(leased.context, data_binding=str(uuid.uuid4()))
    assert leased.identity.authenticate_service_token(token, context=stale) is None


@pytest.mark.parametrize("expiry", ["lease", "token"])
def test_read_result_is_discarded_if_authority_expires_inside_guard(leased, expiry) -> None:
    token = leased.issue(ttl=1 if expiry == "token" else 300)
    with pytest.raises(AuthorizationError) as error:
        with leased.identity.service_read_guard(token, context=leased.context):
            assert leased.context.store.get_customer("CUST-0005") is not None
            leased.now[0] += 1 if expiry == "token" else 30
    assert error.value.code == "invalid_service_credentials"
    assert error.value.status_code == 401


def test_nested_authority_operations_are_rejected_without_committing_outer_guard(leased) -> None:
    token = leased.issue()
    with leased.identity.service_read_guard(token, context=leased.context):
        with pytest.raises(RuntimeError, match="cannot be nested"):
            leased.authenticate(token)
        with pytest.raises(RuntimeError, match="cannot be nested"):
            leased.issue()
        assert leased.identity._connection.in_transaction
        assert leased.context.store._connection.in_transaction
        assert leased.context.store.get_customer("CUST-0005") is not None
    assert leased.authenticate(token) is not None


@pytest.mark.parametrize("target", ["queue", "identity"])
def test_guard_serializes_read_against_other_connection_cancellation_or_revocation(
    leased, target
) -> None:
    token = leased.issue()
    other_identity = IdentityStore(leased.identity.path)
    other_queue = DemoStore(leased.context.database_path)
    started, completed = Event(), Event()
    connection = other_queue._connection if target == "queue" else other_identity._connection
    connection.set_trace_callback(lambda sql: started.set() if sql == "BEGIN IMMEDIATE" else None)

    def revoke() -> None:
        if target == "queue":
            other_queue.request_agent_run_cancel(leased.run["id"])
        else:
            # Explicit BEGIN ensures this mutation blocks on the same identity lock.
            with other_identity._lock, other_identity._connection:
                other_identity._connection.execute("BEGIN IMMEDIATE")
                other_identity._connection.execute("DELETE FROM service_tokens")
        completed.set()

    try:
        with ThreadPoolExecutor(max_workers=1) as executor:
            with leased.identity.service_read_guard(token, context=leased.context):
                future = executor.submit(revoke)
                assert started.wait(2)
                assert not completed.wait(0.05)
                assert leased.context.store.get_customer("CUST-0005") is not None
            future.result(timeout=2)
        assert completed.is_set()
        assert leased.authenticate(token) is None
    finally:
        other_queue.close()
        other_identity.close()


def test_locked_queue_fails_closed_with_sanitized_unavailable_error(leased) -> None:
    token = leased.issue()
    other = sqlite3.connect(leased.context.database_path)
    leased.context.store._connection.execute("PRAGMA busy_timeout=10")
    try:
        other.execute("BEGIN IMMEDIATE")
        with pytest.raises(AuthorizationError) as error:
            leased.authenticate(token)
        assert error.value.code == "service_authority_unavailable"
        assert error.value.status_code == 503
        assert token not in str(error.value)
    finally:
        other.rollback()
        other.close()
    assert leased.authenticate(token) is not None


def test_identity_database_error_is_not_confused_with_invalid_credentials(leased) -> None:
    token = leased.issue()
    leased.identity.close()
    for operation in (
        lambda: leased.identity.identify_service_token(token),
        lambda: leased.authenticate(token),
    ):
        with pytest.raises(AuthorizationError) as error:
            operation()
        assert error.value.code == "service_authority_unavailable"
        assert error.value.status_code == 503


def test_migration_retires_unbound_tokens_but_preserves_users_memberships_and_sessions(
    leased,
) -> None:
    grant = leased.identity.login("operator", "lease-capability-password-42")
    token = "bow_" + secrets.token_urlsafe(32)
    with sqlite3.connect(leased.identity.path) as connection:
        connection.execute("DROP TABLE service_tokens")
        connection.execute("DELETE FROM identity_schema_meta WHERE name='service_capabilities'")
        connection.execute(
            "CREATE TABLE service_tokens(token_hash TEXT PRIMARY KEY, "
            "workspace_id TEXT NOT NULL REFERENCES workspaces(id), "
            "user_id TEXT NOT NULL REFERENCES users(id), expires_at REAL NOT NULL)"
        )
        connection.execute(
            "INSERT INTO service_tokens VALUES(?,?,?,?)",
            (
                hashlib.sha256(token.encode()).hexdigest(),
                "alpha",
                leased.user["id"],
                leased.now[0] + 300,
            ),
        )
    reopened = IdentityStore(leased.identity.path)
    try:
        assert reopened.identify_service_token(token) is None
        assert reopened.authenticate_service_token(token, context=leased.context) is None
        assert reopened.authenticate_session(grant.token) is not None
        assert reopened.get_user_by_id(leased.user["id"]) == leased.user
        assert reopened.membership(leased.user["id"], "alpha") == "operator"
        assert _rows(leased) == []
        # Old binaries cannot insert an unbound row into the upgraded table.
        with sqlite3.connect(leased.identity.path) as connection:
            with pytest.raises(sqlite3.IntegrityError):
                connection.execute(
                    "INSERT INTO service_tokens(token_hash,workspace_id,user_id,expires_at) "
                    "VALUES(?,?,?,?)",
                    ("b" * 64, "alpha", leased.user["id"], leased.now[0] + 300),
                )
    finally:
        reopened.close()


@pytest.mark.parametrize("damage", ["future_version", "missing_version", "partial_columns"])
def test_future_or_partial_capability_schema_is_rejected_without_destroying_records(
    leased, damage
) -> None:
    leased.issue()
    with sqlite3.connect(leased.identity.path) as connection:
        if damage == "future_version":
            connection.execute(
                "UPDATE identity_schema_meta SET version=2 WHERE name='service_capabilities'"
            )
        elif damage == "missing_version":
            connection.execute("DELETE FROM identity_schema_meta WHERE name='service_capabilities'")
        else:
            connection.execute("ALTER TABLE service_tokens RENAME COLUMN worker_id TO old_worker")
    before = _rows(leased)
    with pytest.raises(RuntimeError, match="service capability schema"):
        IdentityStore(leased.identity.path)
    assert _rows(leased) == before


def test_token_expiring_while_waiting_for_workspace_lock_never_enters_read_body(leased) -> None:
    token = leased.issue(ttl=1)
    other = sqlite3.connect(leased.context.database_path)
    waiting, read_started = Event(), Event()
    leased.context.store._connection.set_trace_callback(
        lambda sql: waiting.set() if sql == "BEGIN IMMEDIATE" else None
    )

    def read() -> None:
        with leased.identity.service_read_guard(token, context=leased.context):
            read_started.set()
            leased.context.store.get_customer("CUST-0005")

    try:
        other.execute("BEGIN IMMEDIATE")
        with ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(read)
            assert waiting.wait(2)
            leased.now[0] += 1
            other.commit()
            with pytest.raises(AuthorizationError) as error:
                future.result(timeout=2)
            assert error.value.code == "invalid_service_credentials"
        assert not read_started.is_set()
    finally:
        other.rollback()
        other.close()
        leased.context.store._connection.set_trace_callback(None)


def test_nonfinite_identity_clock_denies_without_authorizing_read(leased) -> None:
    token = leased.issue()
    leased.now[0] = float("nan")
    assert leased.identity.identify_service_token(token) is None
    assert leased.authenticate(token) is None


@pytest.mark.parametrize("expired", [False, True])
def test_read_exception_also_requires_valid_exit_authority(leased, expired) -> None:
    token = leased.issue()
    expected = AuthorizationError if expired else ValueError
    with pytest.raises(expected) as error:
        with leased.identity.service_read_guard(token, context=leased.context):
            assert leased.context.store.get_customer("missing-customer") is None
            if expired:
                leased.now[0] += 30
            raise ValueError("business record was not found")
    if expired:
        assert str(error.value) == "invalid_service_credentials"
    else:
        assert str(error.value) == "business record was not found"
