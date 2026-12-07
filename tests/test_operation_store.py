"""Immutable approvals, cross-connection writes, crash recovery and independent reads."""

from __future__ import annotations

import json
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from browserops_demo.operations import OperationError
from browserops_demo.store import DemoStore

WORKSPACE = "alpha"
BINDING = "598ba87f-4525-4746-b1b0-03a953005de5"


def stamp(user_id: str) -> dict[str, Any]:
    return {"user_id": user_id, "user_version": 1, "membership_version": 1}


@pytest.fixture
def bound_store(tmp_path: Path):
    store = DemoStore(tmp_path / "workspace.sqlite3")
    with sqlite3.connect(store.db_path) as database:
        database.execute(
            "CREATE TABLE workspace_binding(singleton INTEGER PRIMARY KEY,"
            "workspace_id TEXT NOT NULL,data_binding TEXT NOT NULL)"
        )
        database.execute("INSERT INTO workspace_binding VALUES(1,?,?)", (WORKSPACE, BINDING))
    try:
        yield store
    finally:
        store.close()


def create(store: DemoStore, **changes: Any) -> dict[str, Any]:
    arguments = {
        "workspace_id": WORKSPACE,
        "data_binding": BINDING,
        "created_by": "USR-proposer",
        "proposer_stamp": stamp("USR-proposer"),
        "customer_id": "CUST-0005",
        "title": "Arrange the requested follow-up",
        "reason": "The customer asked for an update.",
        "idempotency_key": "operation-store-key",
    }
    approval, _ = store.create_bound_approval(**{**arguments, **changes})
    return approval


def decide(store: DemoStore, approval: dict[str, Any], *, approve: bool = True, **changes: Any):
    return store.decide_bound_approval(
        approval["id"],
        **{
            "workspace_id": WORKSPACE,
            "data_binding": BINDING,
            "actor_id": "USR-approver",
            "payload_sha256": approval["operation"]["payload_sha256"],
            "approve": approve,
            "decider_stamp": stamp("USR-approver"),
            "validate_authority": lambda _op: None,
            **changes,
        },
    )


def execute(store: DemoStore, approval: dict[str, Any], **changes: Any):
    return store.execute_operation(
        approval["operation"]["id"],
        **{
            "workspace_id": WORKSPACE,
            "data_binding": BINDING,
            "actor_id": "USR-executor",
            "payload_sha256": approval["operation"]["payload_sha256"],
            "executor_stamp": stamp("USR-executor"),
            "validate_authority": lambda _op: None,
            **changes,
        },
    )


def verify(store: DemoStore, approval: dict[str, Any], **changes: Any):
    return store.verify_operation(
        approval["operation"]["id"],
        **{
            "workspace_id": WORKSPACE,
            "data_binding": BINDING,
            "actor_id": "USR-executor",
            "payload_sha256": approval["operation"]["payload_sha256"],
            **changes,
        },
    )


def test_approve_has_no_business_effect_and_execute_verifies_committed_receipt(bound_store):
    approval = create(bound_store)
    assert approval["operation"]["status"] == "pending_approval"
    assert approval["operation"]["payload"]["customer_snapshot"] == bound_store.get_customer(
        "CUST-0005"
    )
    approved, changed = decide(bound_store, approval)
    assert changed and approved["operation"]["status"] == "ready"
    assert approved["followup_id"] is None
    assert bound_store.list_followups() == []
    operation, created = execute(bound_store, approved)
    assert created and operation["status"] == "committed"
    assert operation["executed_by"] == "USR-executor"
    assert operation["result"] == bound_store.list_followups()[0]
    checked = verify(bound_store, approved)
    assert checked["status"] == "verified" and checked["error_code"] is None
    assert checked["payload_sha256"] == approval["operation"]["payload_sha256"]
    assert [event["kind"] for event in bound_store.list_operation_events(operation["id"])] == [
        "proposed",
        "approved",
        "committed",
        "verified",
    ]


@pytest.mark.parametrize(
    "changes",
    [
        {"title": "A different follow-up"},
        {"reason": "A different decision reason."},
        {"customer_id": "CUST-0010"},
        {"created_by": "USR-other", "proposer_stamp": stamp("USR-other")},
    ],
)
def test_creation_key_cannot_be_reused_for_other_content_or_actor(bound_store, changes):
    original = create(bound_store)
    with pytest.raises(OperationError, match="idempotency_conflict"):
        create(bound_store, **changes)
    assert len(bound_store.list_approvals()) == 1
    assert create(bound_store) == original


def test_creation_retry_does_not_renew_lifetime_or_authority(bound_store, monkeypatch):
    monkeypatch.setattr(bound_store, "_operation_now", lambda: 1000.0)
    first = create(bound_store, ttl_seconds=10)
    monkeypatch.setattr(bound_store, "_operation_now", lambda: 2000.0)
    repeated = create(
        bound_store,
        ttl_seconds=3600,
        proposer_stamp={**stamp("USR-proposer"), "membership_version": 2},
    )
    assert repeated == first
    with pytest.raises(OperationError, match="operation_expired"):
        decide(bound_store, repeated)


@pytest.mark.parametrize("phase", ["approve", "execute"])
def test_digest_binding_and_source_preconditions_prevent_changed_writes(bound_store, phase):
    approval = create(bound_store)
    if phase == "execute":
        decide(bound_store, approval)
    action = decide if phase == "approve" else execute
    with pytest.raises(OperationError, match="payload_mismatch"):
        action(bound_store, approval, payload_sha256="0" * 64)
    with pytest.raises(OperationError, match="workspace_binding_mismatch"):
        action(bound_store, approval, data_binding="wrong-binding")
    with sqlite3.connect(bound_store.db_path) as database:
        database.execute("UPDATE customers SET name='Changed after review' WHERE id='CUST-0005'")
    with pytest.raises(OperationError, match="source_changed"):
        action(bound_store, approval)
    assert bound_store.list_followups() == []


@pytest.mark.parametrize("phase", ["approve", "execute"])
def test_approval_deadline_is_exclusive_at_exact_boundary(bound_store, monkeypatch, phase):
    monkeypatch.setattr(bound_store, "_operation_now", lambda: 1000.0)
    approval = create(bound_store, ttl_seconds=10)
    if phase == "execute":
        decide(bound_store, approval)
    monkeypatch.setattr(bound_store, "_operation_now", lambda: 1010.0)
    action = decide if phase == "approve" else execute
    with pytest.raises(OperationError, match="operation_expired"):
        action(bound_store, approval)
    assert bound_store.list_followups() == []


def test_decision_replay_never_replaces_approver_or_changes_rejection(bound_store):
    proposal = create(bound_store)
    rejected, changed = decide(bound_store, proposal, approve=False)
    assert changed
    replay, changed = decide(bound_store, proposal, approve=False)
    assert not changed and replay == rejected
    with pytest.raises(OperationError, match="decision_conflict"):
        decide(
            bound_store,
            proposal,
            approve=False,
            actor_id="USR-other",
            decider_stamp=stamp("USR-other"),
        )
    with pytest.raises(OperationError, match="decision_conflict"):
        decide(bound_store, proposal)
    with pytest.raises(OperationError, match="operation_not_ready"):
        execute(bound_store, proposal)
    assert bound_store.list_followups() == []


def test_revocation_is_terminal_and_cannot_undo_a_committed_write(bound_store):
    first = create(bound_store)
    decide(bound_store, first)
    arguments = {
        "workspace_id": WORKSPACE,
        "data_binding": BINDING,
        "actor_id": "USR-approver",
        "payload_sha256": first["operation"]["payload_sha256"],
    }
    revoked, changed = bound_store.revoke_operation(first["operation"]["id"], **arguments)
    assert changed and revoked["status"] == "revoked"
    assert bound_store.revoke_operation(first["operation"]["id"], **arguments) == (revoked, False)
    with pytest.raises(OperationError, match="operation_not_ready"):
        execute(bound_store, first)
    second = create(bound_store, idempotency_key="second-operation-key")
    decide(bound_store, second)
    execute(bound_store, second)
    with pytest.raises(OperationError, match="operation_already_committed"):
        bound_store.revoke_operation(
            second["operation"]["id"],
            **{**arguments, "payload_sha256": second["operation"]["payload_sha256"]},
        )
    assert len(bound_store.list_followups()) == 1


@pytest.mark.parametrize(
    "column,value",
    [
        ("payload_json", "{}"),
        ("payload_sha256", "0" * 64),
        ("created_by", "USR-other"),
        ("workspace_id", "beta"),
        ("data_binding", "other"),
        ("expires_at", 9999999999.0),
    ],
)
def test_immutable_payload_columns_cannot_be_updated(bound_store, column, value):
    approval = create(bound_store)
    with sqlite3.connect(bound_store.db_path) as database:
        with pytest.raises(sqlite3.IntegrityError, match="immutable operation payload"):
            database.execute(f"UPDATE approval_operations SET {column}=?", (value,))
    assert bound_store.get_operation(approval["operation"]["id"]) == approval["operation"]


def test_business_fields_and_execution_receipt_are_immutable(bound_store):
    approval = create(bound_store)
    with sqlite3.connect(bound_store.db_path) as database:
        with pytest.raises(sqlite3.IntegrityError, match="immutable approval payload"):
            database.execute("UPDATE approvals SET title='Replaced' WHERE id=?", (approval["id"],))
    decide(bound_store, approval)
    execute(bound_store, approval)
    with sqlite3.connect(bound_store.db_path) as database:
        with pytest.raises(sqlite3.IntegrityError, match="immutable operation receipt"):
            database.execute("UPDATE approval_operations SET result_json='{}'")
        with pytest.raises(sqlite3.IntegrityError, match="immutable operation decision"):
            database.execute("UPDATE approval_operations SET approved_by='USR-other'")
        with pytest.raises(sqlite3.IntegrityError, match="invalid operation transition"):
            database.execute("UPDATE approval_operations SET status='ready'")


def test_storage_digest_check_does_not_rely_only_on_update_triggers(bound_store):
    approval = create(bound_store)
    with sqlite3.connect(bound_store.db_path) as database:
        # Fault injection represents corruption/host maintenance, not an HTTP API.
        database.execute("DROP TRIGGER immutable_operation_payload")
        data = {**approval["operation"]["payload"], "reason": "Stored corruption"}
        database.execute("UPDATE approval_operations SET payload_json=?", (json.dumps(data),))
    with pytest.raises(OperationError, match="operation_corrupt"):
        decide(bound_store, approval)
    assert bound_store.list_followups() == []


def test_malformed_stored_digest_has_a_stable_corruption_error(bound_store):
    approval = create(bound_store)
    with sqlite3.connect(bound_store.db_path) as database:
        database.execute("DROP TRIGGER immutable_operation_payload")
        database.execute("UPDATE approval_operations SET payload_sha256=?", (b"0" * 64,))
    with pytest.raises(OperationError, match="operation_corrupt"):
        decide(bound_store, approval)
    assert bound_store.list_followups() == []


def test_concurrent_create_replays_one_actor_bound_record(bound_store):
    other = DemoStore(bound_store.db_path)
    barrier = threading.Barrier(2)

    def submit(store):
        barrier.wait(timeout=5)
        return create(store)

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(submit, store) for store in (bound_store, other)]
            first, second = [future.result(timeout=10) for future in futures]
        assert first == second
        assert len(bound_store.list_approvals()) == 1
        assert len(bound_store.list_operation_events(first["operation"]["id"])) == 1
    finally:
        other.close()


def test_concurrent_approve_reject_has_one_terminal_decision(bound_store):
    approval = create(bound_store)
    other = DemoStore(bound_store.db_path)
    barrier = threading.Barrier(2)

    def change(store, approve):
        barrier.wait(timeout=5)
        try:
            return decide(store, approval, approve=approve)
        except OperationError as error:
            return error.code

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(change, bound_store, True), pool.submit(change, other, False)]
            results = [future.result(timeout=10) for future in futures]
        assert results.count("decision_conflict") == 1
        assert len(bound_store.list_operation_events(approval["operation"]["id"])) == 2
        assert bound_store.list_followups() == []
    finally:
        other.close()


def test_concurrent_execute_commits_one_followup_and_one_receipt(bound_store):
    approval = create(bound_store)
    decide(bound_store, approval)
    other = DemoStore(bound_store.db_path)
    barrier = threading.Barrier(2)

    def run(store):
        barrier.wait(timeout=5)
        return execute(store, approval)

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(run, store) for store in (bound_store, other)]
            results = [future.result(timeout=10) for future in futures]
        assert sum(created for _, created in results) == 1
        assert results[0][0] == results[1][0]
        assert len(bound_store.list_followups()) == 1
        assert [
            event["kind"]
            for event in bound_store.list_operation_events(approval["operation"]["id"])
        ].count("committed") == 1
    finally:
        other.close()


def test_authority_callback_failure_rolls_back_all_business_changes(bound_store):
    approval = create(bound_store)
    decide(bound_store, approval)

    def revoked(_operation):
        raise PermissionError("revoked test authority")

    with pytest.raises(PermissionError):
        execute(bound_store, approval, validate_authority=revoked)
    assert bound_store.list_followups() == []
    assert bound_store.get_operation(approval["operation"]["id"])["status"] == "ready"
    assert len(bound_store.list_operation_events(approval["operation"]["id"])) == 2


@pytest.mark.parametrize(
    "action,state",
    [
        ("create", "new"),
        ("create", "pending"),
        ("approve", "pending"),
        ("approve", "ready"),
        ("reject", "pending"),
        ("reject", "rejected"),
        ("execute", "ready"),
        ("execute", "committed"),
        ("verify", "committed"),
        ("verify", "verified"),
        ("revoke", "ready"),
        ("revoke", "revoked"),
    ],
)
def test_request_authority_is_checked_after_lock_before_reads_even_on_replay(
    bound_store, action, state
):
    approval = create(bound_store)

    def revoke(**changes):
        return bound_store.revoke_operation(
            approval["operation"]["id"],
            workspace_id=WORKSPACE,
            data_binding=BINDING,
            actor_id="USR-approver",
            payload_sha256=approval["operation"]["payload_sha256"],
            **changes,
        )

    if state == "rejected":
        decide(bound_store, approval, approve=False)
    elif state in {"ready", "committed", "verified", "revoked"}:
        decide(bound_store, approval)
        if state in {"committed", "verified"}:
            execute(bound_store, approval)
        if state == "verified":
            verify(bound_store, approval)
        if state == "revoked":
            revoke()

    def expired_request():
        assert bound_store._connection.in_transaction
        raise PermissionError("current request expired while awaiting workspace lock")

    guard = {"validate_request": expired_request}
    create_options = {"idempotency_key": "new-operation-key"} if state == "new" else {}
    actions = {
        "create": lambda: create(bound_store, **create_options, **guard),
        "approve": lambda: decide(bound_store, approval, **guard),
        "reject": lambda: decide(bound_store, approval, approve=False, **guard),
        "execute": lambda: execute(bound_store, approval, **guard),
        "verify": lambda: verify(bound_store, approval, **guard),
        "revoke": lambda: revoke(**guard),
    }
    statements = []
    bound_store._connection.set_trace_callback(statements.append)
    try:
        with pytest.raises(PermissionError, match="current request expired"):
            actions[action]()
    finally:
        bound_store._connection.set_trace_callback(None)
    assert statements == ["BEGIN IMMEDIATE", "ROLLBACK"]


def test_failure_after_business_insert_cannot_commit_without_ledger(bound_store, monkeypatch):
    approval = create(bound_store)
    decide(bound_store, approval)
    original = bound_store._operation_event

    def fail_commit(operation_id, kind, actor_id, code=None):
        if kind == "committed":
            raise RuntimeError("injected transaction failure")
        original(operation_id, kind, actor_id, code)

    monkeypatch.setattr(bound_store, "_operation_event", fail_commit)
    with pytest.raises(RuntimeError):
        execute(bound_store, approval)
    assert bound_store.list_followups() == []
    assert bound_store.get_approval(approval["id"])["followup_id"] is None
    assert bound_store.get_operation(approval["operation"]["id"])["status"] == "ready"
    monkeypatch.setattr(bound_store, "_operation_event", original)
    assert execute(bound_store, approval)[1] is True


def test_lost_response_recovery_after_reopen_does_not_reexecute_or_require_old_authority(
    bound_store,
    monkeypatch,
):
    monkeypatch.setattr(bound_store, "_operation_now", lambda: 1000.0)
    approval = create(bound_store, ttl_seconds=10)
    decide(bound_store, approval)
    committed, created = execute(bound_store, approval)
    assert created
    recovered = DemoStore(bound_store.db_path)

    def must_not_authorize_a_new_write(_operation):
        pytest.fail("committed receipt triggered fresh write authorization")

    try:
        replay, created = execute(
            recovered, approval, validate_authority=must_not_authorize_a_new_write
        )
        assert not created and replay == committed
        assert verify(recovered, approval)["status"] == "verified"
        assert len(recovered.list_followups()) == 1
    finally:
        recovered.close()


@pytest.mark.parametrize("damage", ["delete", "title", "customer_id", "status", "idempotency_key"])
def test_verification_detects_persisted_mismatch_and_retry_never_rewrites(bound_store, damage):
    approval = create(bound_store)
    decide(bound_store, approval)
    committed, _ = execute(bound_store, approval)
    assert verify(bound_store, approval)["status"] == "verified"
    with sqlite3.connect(bound_store.db_path) as database:
        if damage == "delete":
            database.execute("DELETE FROM followups")
        else:
            value = {
                "title": "Replaced persisted result",
                "customer_id": "CUST-0010",
                "status": "completed",
                "idempotency_key": "different-operation",
            }[damage]
            database.execute(f"UPDATE followups SET {damage}=?", (value,))
    checked = verify(bound_store, approval)
    assert checked["status"] == "verification_failed"
    assert checked["error_code"] == (
        "followup_missing" if damage == "delete" else "followup_mismatch"
    )
    assert checked["result"] == committed["result"]
    replay, created = execute(bound_store, approval)
    assert not created and replay == checked
    assert len(bound_store.list_followups()) == (0 if damage == "delete" else 1)


def test_legacy_methods_cannot_bypass_bound_approval_protocol(bound_store):
    approval = create(bound_store)
    with pytest.raises(OperationError, match="bound_operation_requires_secure_protocol"):
        bound_store.approve_approval(approval["id"], "untrusted-demo-name")
    with pytest.raises(OperationError, match="bound_operation_requires_secure_protocol"):
        bound_store.reject_approval(approval["id"], "untrusted-demo-name")
    assert bound_store.list_followups() == []


def test_migration_preserves_legacy_business_and_does_not_invent_approval_provenance(tmp_path):
    path = tmp_path / "round6.sqlite3"
    old = DemoStore(path)
    pending, _ = old.create_approval(
        "CUST-0005", "Legacy pending proposal", "Legacy reason", "legacy-pending-key"
    )
    approved, _ = old.create_approval(
        "CUST-0010", "Legacy approved proposal", "Legacy reason", "legacy-approved-key"
    )
    old.approve_approval(approved["id"], "Historical approver")
    before = old.list_approvals(), old.list_followups()
    old.close()
    with sqlite3.connect(path) as database:
        # Reconstruct the legacy approval protocol only. Other independent
        # schema versions must retain their own integrity/audit triggers.
        for row in database.execute(
            "SELECT name FROM sqlite_master WHERE type='trigger' "
            "AND tbl_name IN ('approval_operations','operation_events','approvals','followups')"
        ).fetchall():
            database.execute(f'DROP TRIGGER "{row[0]}"')
        database.execute("DROP TABLE operation_events")
        database.execute("DROP TABLE approval_operations")
        database.execute("DELETE FROM browserops_schema_meta WHERE name='approved_operations'")
    migrated = DemoStore(path)
    try:
        assert (migrated.list_approvals(), migrated.list_followups()) == before
        assert migrated.get_operation_for_approval(pending["id"]) is None
        assert migrated.get_operation_for_approval(approved["id"]) is None
        with pytest.raises(OperationError, match="operation_unbound"):
            migrated.decide_bound_approval(
                pending["id"],
                workspace_id=WORKSPACE,
                data_binding=BINDING,
                actor_id="USR-approver",
                payload_sha256="0" * 64,
                approve=True,
                decider_stamp=stamp("USR-approver"),
                validate_authority=lambda _op: None,
            )
    finally:
        migrated.close()
