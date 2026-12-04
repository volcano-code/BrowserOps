"""Immutable approvals and a recoverable, local SQLite follow-up write ledger.

The service must acquire identity authority before entering these transactions.
Business writes and their receipts commit together in the workspace database;
verification reads persisted state independently and never repeats a business write.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import sqlite3
import uuid
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from threading import RLock
from typing import Any

_SCHEMA_VERSION = 1
_COMMITTED = frozenset({"committed", "verified", "verification_failed"})
_IDENTIFIER = re.compile(r"[A-Za-z0-9_-]{1,100}\Z")
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")


class OperationError(ValueError):
    """A stable protocol failure, without untrusted payload or exception text."""

    def __init__(self, code: str, status_code: int = 409) -> None:
        self.code = code
        self.status_code = status_code
        super().__init__(code)


def _canonical(value: Any) -> str:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )


def _sha(value: Any) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


class ApprovedOperationStore:
    """Workspace-owned methods sharing DemoStore's connection and reentrant lock."""

    _connection: sqlite3.Connection
    _lock: RLock
    db_path: str

    def _operation_now(self) -> float:
        return float(
            self._connection.execute("SELECT (julianday('now') - 2440587.5) * 86400.0").fetchone()[
                0
            ]
        )

    def _init_approved_operation_schema(self) -> None:
        statements = [
            """CREATE TABLE approval_operations (
                id TEXT PRIMARY KEY,
                approval_id TEXT NOT NULL UNIQUE REFERENCES approvals(id),
                workspace_id TEXT NOT NULL,
                data_binding TEXT NOT NULL,
                kind TEXT NOT NULL CHECK(kind='followup.create'),
                status TEXT NOT NULL CHECK(status IN (
                    'pending_approval','ready','rejected','revoked','committed',
                    'verified','verification_failed'
                )),
                payload_json TEXT NOT NULL,
                payload_sha256 TEXT NOT NULL CHECK(length(payload_sha256)=64),
                created_by TEXT NOT NULL,
                proposer_stamp_json TEXT NOT NULL,
                approved_by TEXT,
                approver_stamp_json TEXT,
                executed_by TEXT,
                executor_stamp_json TEXT,
                revoked_by TEXT,
                created_at REAL NOT NULL,
                expires_at REAL NOT NULL CHECK(expires_at>created_at),
                approved_at REAL,
                committed_at REAL,
                verified_at REAL,
                last_checked_at REAL,
                revoked_at REAL,
                result_json TEXT,
                error_code TEXT,
                CHECK(status NOT IN ('ready','revoked','committed','verified','verification_failed')
                    OR (approved_by IS NOT NULL AND approver_stamp_json IS NOT NULL
                        AND approved_at IS NOT NULL)),
                CHECK(status NOT IN ('committed','verified','verification_failed')
                    OR (result_json IS NOT NULL AND executed_by IS NOT NULL
                        AND executor_stamp_json IS NOT NULL AND committed_at IS NOT NULL))
            )""",
            """CREATE TABLE operation_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                operation_id TEXT NOT NULL REFERENCES approval_operations(id),
                kind TEXT NOT NULL,
                actor_id TEXT NOT NULL,
                created_at REAL NOT NULL,
                code TEXT
            )""",
            "CREATE INDEX idx_operation_events_operation ON operation_events(operation_id,id)",
            "CREATE INDEX idx_approval_operations_status ON approval_operations(status,created_at)",
            """CREATE TRIGGER immutable_operation_payload
                BEFORE UPDATE OF id,approval_id,workspace_id,data_binding,kind,payload_json,
                    payload_sha256,created_by,proposer_stamp_json,created_at,expires_at
                ON approval_operations
                WHEN OLD.id IS NOT NEW.id OR OLD.approval_id IS NOT NEW.approval_id
                    OR OLD.workspace_id IS NOT NEW.workspace_id
                    OR OLD.data_binding IS NOT NEW.data_binding OR OLD.kind IS NOT NEW.kind
                    OR OLD.payload_json IS NOT NEW.payload_json
                    OR OLD.payload_sha256 IS NOT NEW.payload_sha256
                    OR OLD.created_by IS NOT NEW.created_by
                    OR OLD.proposer_stamp_json IS NOT NEW.proposer_stamp_json
                    OR OLD.created_at IS NOT NEW.created_at OR OLD.expires_at IS NOT NEW.expires_at
                BEGIN SELECT RAISE(ABORT,'immutable operation payload'); END""",
            """CREATE TRIGGER immutable_bound_approval_payload
                BEFORE UPDATE OF id,customer_id,title,reason,idempotency_key,created_by ON approvals
                WHEN EXISTS(SELECT 1 FROM approval_operations WHERE approval_id=OLD.id)
                    AND (OLD.id IS NOT NEW.id OR OLD.customer_id IS NOT NEW.customer_id
                        OR OLD.title IS NOT NEW.title OR OLD.reason IS NOT NEW.reason
                        OR OLD.idempotency_key IS NOT NEW.idempotency_key
                        OR OLD.created_by IS NOT NEW.created_by)
                BEGIN SELECT RAISE(ABORT,'immutable approval payload'); END""",
            """CREATE TRIGGER immutable_operation_decision
                BEFORE UPDATE OF approved_by,approver_stamp_json,approved_at ON approval_operations
                WHEN OLD.status!='pending_approval' AND (
                    OLD.approved_by IS NOT NEW.approved_by
                    OR OLD.approver_stamp_json IS NOT NEW.approver_stamp_json
                    OR OLD.approved_at IS NOT NEW.approved_at)
                BEGIN SELECT RAISE(ABORT,'immutable operation decision'); END""",
            """CREATE TRIGGER immutable_operation_receipt
                BEFORE UPDATE OF result_json,executed_by,executor_stamp_json,committed_at
                ON approval_operations WHEN OLD.result_json IS NOT NULL AND (
                    OLD.result_json IS NOT NEW.result_json
                    OR OLD.executed_by IS NOT NEW.executed_by
                    OR OLD.executor_stamp_json IS NOT NEW.executor_stamp_json
                    OR OLD.committed_at IS NOT NEW.committed_at)
                BEGIN SELECT RAISE(ABORT,'immutable operation receipt'); END""",
            """CREATE TRIGGER approved_operation_transition
                BEFORE UPDATE OF status ON approval_operations
                WHEN NEW.status!=OLD.status AND NOT (
                    (OLD.status='pending_approval' AND NEW.status IN ('ready','rejected'))
                    OR (OLD.status='ready' AND NEW.status IN ('revoked','committed'))
                    OR (OLD.status IN ('committed','verified','verification_failed')
                        AND NEW.status IN ('verified','verification_failed')))
                BEGIN SELECT RAISE(ABORT,'invalid operation transition'); END""",
        ]
        with self._lock, self._connection:
            self._connection.execute("BEGIN IMMEDIATE")
            self._connection.execute(
                "CREATE TABLE IF NOT EXISTS browserops_schema_meta "
                "(name TEXT PRIMARY KEY,version INTEGER NOT NULL)"
            )
            version = self._connection.execute(
                "SELECT version FROM browserops_schema_meta WHERE name='approved_operations'"
            ).fetchone()
            exists = self._connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='approval_operations'"
            ).fetchone()
            if version is not None:
                if version[0] != _SCHEMA_VERSION or exists is None:
                    raise RuntimeError("approved operation schema is missing or unsupported")
                return
            if exists is not None:
                raise RuntimeError("approved operation schema metadata is missing")
            for statement in statements:
                self._connection.execute(statement)
            self._connection.execute(
                "INSERT INTO browserops_schema_meta(name,version) VALUES('approved_operations',?)",
                (_SCHEMA_VERSION,),
            )

    @staticmethod
    def _operation_dict(row: sqlite3.Row) -> dict[str, Any]:
        value = dict(row)
        try:
            for source, target in (
                ("payload_json", "payload"),
                ("proposer_stamp_json", "proposer_stamp"),
                ("approver_stamp_json", "approver_stamp"),
                ("executor_stamp_json", "executor_stamp"),
                ("result_json", "result"),
            ):
                saved = value.pop(source)
                value[target] = json.loads(saved) if saved is not None else None
            if not isinstance(value["payload"], dict):
                raise ValueError
        except (TypeError, ValueError) as exc:
            raise OperationError("operation_corrupt") from exc
        return value

    def _operation(self, operation_id: str) -> dict[str, Any] | None:
        row = self._connection.execute(
            "SELECT * FROM approval_operations WHERE id=?", (operation_id,)
        ).fetchone()
        return self._operation_dict(row) if row is not None else None

    def get_operation(self, operation_id: str) -> dict[str, Any] | None:
        with self._lock:
            return self._operation(operation_id)

    def get_operation_for_approval(self, approval_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM approval_operations WHERE approval_id=?", (approval_id,)
            ).fetchone()
            return self._operation_dict(row) if row is not None else None

    def enrich_approval(self, approval: dict[str, Any]) -> dict[str, Any]:
        return {**approval, "operation": self.get_operation_for_approval(approval["id"])}

    def list_operation_events(self, operation_id: str) -> list[dict[str, Any]]:
        with self._lock:
            return [
                dict(row)
                for row in self._connection.execute(
                    "SELECT * FROM operation_events WHERE operation_id=? ORDER BY id",
                    (operation_id,),
                ).fetchall()
            ]

    def _operation_event(
        self, operation_id: str, kind: str, actor_id: str, code: str | None = None
    ) -> None:
        self._connection.execute(
            "INSERT INTO operation_events(operation_id,kind,actor_id,created_at,code) "
            "VALUES(?,?,?,?,?)",
            (operation_id, kind, actor_id, self._operation_now(), code),
        )

    def _assert_operation_binding(self, workspace_id: str, data_binding: str) -> None:
        try:
            rows = self._connection.execute(
                "SELECT singleton,workspace_id,data_binding FROM workspace_binding LIMIT 2"
            ).fetchall()
        except sqlite3.DatabaseError as exc:
            raise OperationError("workspace_binding_mismatch") from exc
        if len(rows) != 1 or tuple(rows[0]) != (1, workspace_id, data_binding):
            raise OperationError("workspace_binding_mismatch")

    @staticmethod
    def _check_actor_stamp(actor_id: str, stamp: dict[str, Any]) -> str:
        if not isinstance(actor_id, str) or not _IDENTIFIER.fullmatch(actor_id):
            raise ValueError("actor must be a safe identity")
        if not isinstance(stamp, dict) or stamp.get("user_id") != actor_id:
            raise ValueError("authority stamp must identify the actor")
        return _canonical(stamp)

    def _checked_operation(
        self, operation_id: str, workspace_id: str, data_binding: str, payload_sha256: str
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        self._assert_operation_binding(workspace_id, data_binding)
        operation = self._operation(operation_id)
        if operation is None:
            raise KeyError(operation_id)
        if operation["workspace_id"] != workspace_id or operation["data_binding"] != data_binding:
            raise OperationError("workspace_binding_mismatch")
        stored_digest = operation["payload_sha256"]
        if not isinstance(stored_digest, str) or not _DIGEST.fullmatch(stored_digest):
            raise OperationError("operation_corrupt")
        if not isinstance(payload_sha256, str) or not _DIGEST.fullmatch(payload_sha256):
            raise OperationError("payload_mismatch")
        if not hmac.compare_digest(payload_sha256, stored_digest):
            raise OperationError("payload_mismatch")
        payload = operation["payload"]
        try:
            if _sha(payload) != operation["payload_sha256"]:
                raise OperationError("operation_corrupt")
            expected = {
                "schema_version": 1,
                "kind": "followup.create",
                "operation_id": operation["id"],
                "approval_id": operation["approval_id"],
                "workspace_id": operation["workspace_id"],
                "data_binding": operation["data_binding"],
                "created_by": operation["created_by"],
                "proposer_stamp": operation["proposer_stamp"],
                "expires_at": operation["expires_at"],
            }
            if any(payload.get(key) != value for key, value in expected.items()):
                raise OperationError("operation_corrupt")
            snapshot = payload.get("customer_snapshot")
            if not isinstance(snapshot, dict) or snapshot.get("id") != payload.get("customer_id"):
                raise OperationError("operation_corrupt")
            approval_row = self._connection.execute(
                "SELECT * FROM approvals WHERE id=?", (operation["approval_id"],)
            ).fetchone()
            if approval_row is None:
                raise OperationError("operation_corrupt")
            approval = dict(approval_row)
            if any(
                approval[key] != payload.get(key)
                for key in ("customer_id", "title", "reason", "created_by", "idempotency_key")
            ):
                raise OperationError("operation_corrupt")
            expected_status = (
                "pending"
                if operation["status"] == "pending_approval"
                else "rejected"
                if operation["status"] == "rejected"
                else "approved"
            )
            if approval["status"] != expected_status:
                raise OperationError("operation_corrupt")
            if operation["status"] not in {"pending_approval", "rejected"}:
                if approval["decided_by"] != operation["approved_by"]:
                    raise OperationError("operation_corrupt")
            return operation, approval
        except (TypeError, ValueError, KeyError) as exc:
            if isinstance(exc, OperationError):
                raise
            raise OperationError("operation_corrupt") from exc

    def _assert_proposal_current(self, operation: dict[str, Any]) -> None:
        if self._operation_now() >= operation["expires_at"]:
            raise OperationError("operation_expired")
        payload = operation["payload"]
        customer = self._connection.execute(
            "SELECT * FROM customers WHERE id=?", (payload["customer_id"],)
        ).fetchone()
        if customer is None or dict(customer) != payload["customer_snapshot"]:
            raise OperationError("source_changed")

    def create_bound_approval(
        self,
        *,
        workspace_id: str,
        data_binding: str,
        created_by: str,
        proposer_stamp: dict[str, Any],
        customer_id: str,
        title: str,
        reason: str,
        idempotency_key: str,
        ttl_seconds: int = 3600,
        validate_request: Callable[[], None] | None = None,
    ) -> tuple[dict[str, Any], bool]:
        stamp_json = self._check_actor_stamp(created_by, proposer_stamp)
        if type(ttl_seconds) is not int or not 1 <= ttl_seconds <= 86400:
            raise ValueError("approval lifetime must be an integer in 1..86400 seconds")
        for value, lower, upper in (
            (customer_id, 1, 100),
            (title, 3, 160),
            (reason, 3, 1000),
            (idempotency_key, 8, 128),
        ):
            if not isinstance(value, str) or not lower <= len(value) <= upper:
                raise ValueError("invalid approval content")
        with self._lock, self._connection:
            self._connection.execute("BEGIN IMMEDIATE")
            if validate_request is not None:
                validate_request()
            self._assert_operation_binding(workspace_id, data_binding)
            existing = self._connection.execute(
                "SELECT * FROM approvals WHERE idempotency_key=?", (idempotency_key,)
            ).fetchone()
            if existing is not None:
                approval = dict(existing)
                operation = self.get_operation_for_approval(approval["id"])
                if operation is None:
                    raise OperationError("operation_unbound")
                operation, approval = self._checked_operation(
                    operation["id"], workspace_id, data_binding, operation["payload_sha256"]
                )
                if any(
                    approval[key] != value
                    for key, value in (
                        ("customer_id", customer_id),
                        ("title", title),
                        ("reason", reason),
                        ("created_by", created_by),
                    )
                ):
                    raise OperationError("idempotency_conflict")
                # A lost creation response replays the original immutable snapshot,
                # including its lifetime and authority stamp; it never renews them.
                return {**approval, "operation": operation}, False
            customer = self._connection.execute(
                "SELECT * FROM customers WHERE id=?", (customer_id,)
            ).fetchone()
            if customer is None:
                raise KeyError(customer_id)
            approval_id = f"APR-{uuid.uuid4().hex[:12].upper()}"
            operation_id = f"OP-{uuid.uuid4().hex.upper()}"
            now = self._operation_now()
            payload = {
                "schema_version": 1,
                "kind": "followup.create",
                "operation_id": operation_id,
                "approval_id": approval_id,
                "workspace_id": workspace_id,
                "data_binding": data_binding,
                "created_by": created_by,
                "proposer_stamp": json.loads(stamp_json),
                "customer_id": customer_id,
                "title": title,
                "reason": reason,
                "customer_snapshot": dict(customer),
                "expires_at": now + ttl_seconds,
                "idempotency_key": idempotency_key,
            }
            self._connection.execute(
                "INSERT INTO approvals"
                "(id,customer_id,title,reason,status,idempotency_key,created_by) "
                "VALUES(?,?,?,?,'pending',?,?)",
                (approval_id, customer_id, title, reason, idempotency_key, created_by),
            )
            self._connection.execute(
                "INSERT INTO approval_operations(id,approval_id,workspace_id,data_binding,kind,"
                "status,payload_json,payload_sha256,created_by,proposer_stamp_json,created_at,"
                "expires_at) VALUES(?,?,?,?,'followup.create','pending_approval',?,?,?,?,?,?)",
                (
                    operation_id,
                    approval_id,
                    workspace_id,
                    data_binding,
                    _canonical(payload),
                    _sha(payload),
                    created_by,
                    stamp_json,
                    now,
                    payload["expires_at"],
                ),
            )
            self._operation_event(operation_id, "proposed", created_by)
            approval = self._connection.execute(
                "SELECT * FROM approvals WHERE id=?", (approval_id,)
            ).fetchone()
            assert approval is not None
            return {**dict(approval), "operation": self._operation(operation_id)}, True

    def decide_bound_approval(
        self,
        approval_id: str,
        *,
        workspace_id: str,
        data_binding: str,
        actor_id: str,
        payload_sha256: str,
        approve: bool,
        decider_stamp: dict[str, Any],
        validate_authority: Callable[[dict[str, Any]], None],
        validate_request: Callable[[], None] | None = None,
    ) -> tuple[dict[str, Any], bool]:
        stamp_json = self._check_actor_stamp(actor_id, decider_stamp)
        if type(approve) is not bool:
            raise ValueError("approve must be a boolean")
        with self._lock, self._connection:
            self._connection.execute("BEGIN IMMEDIATE")
            if validate_request is not None:
                validate_request()
            operation = self.get_operation_for_approval(approval_id)
            if operation is None:
                if (
                    self._connection.execute(
                        "SELECT 1 FROM approvals WHERE id=?", (approval_id,)
                    ).fetchone()
                    is None
                ):
                    raise KeyError(approval_id)
                raise OperationError("operation_unbound")
            operation, approval = self._checked_operation(
                operation["id"], workspace_id, data_binding, payload_sha256
            )
            desired = "approved" if approve else "rejected"
            if approval["status"] != "pending":
                if approval["status"] != desired or approval["decided_by"] != actor_id:
                    raise OperationError("decision_conflict")
                if approve:
                    validate_authority(operation)
                return {**approval, "operation": operation}, False
            if approve:
                self._assert_proposal_current(operation)
                validate_authority(operation)
            self._connection.execute(
                "UPDATE approvals SET status=?,decided_by=?,decided_at=CURRENT_TIMESTAMP "
                "WHERE id=?",
                (desired, actor_id, approval_id),
            )
            if approve:
                self._connection.execute(
                    "UPDATE approval_operations SET status='ready',approved_by=?,"
                    "approver_stamp_json=?,approved_at=? WHERE id=?",
                    (actor_id, stamp_json, self._operation_now(), operation["id"]),
                )
            else:
                self._connection.execute(
                    "UPDATE approval_operations SET status='rejected' WHERE id=?",
                    (operation["id"],),
                )
            self._operation_event(operation["id"], desired, actor_id)
            updated = self._connection.execute(
                "SELECT * FROM approvals WHERE id=?", (approval_id,)
            ).fetchone()
            assert updated is not None
            return {**dict(updated), "operation": self._operation(operation["id"])}, True

    def execute_operation(
        self,
        operation_id: str,
        *,
        workspace_id: str,
        data_binding: str,
        actor_id: str,
        payload_sha256: str,
        executor_stamp: dict[str, Any],
        validate_authority: Callable[[dict[str, Any]], None],
        validate_request: Callable[[], None] | None = None,
    ) -> tuple[dict[str, Any], bool]:
        stamp_json = self._check_actor_stamp(actor_id, executor_stamp)
        with self._lock, self._connection:
            self._connection.execute("BEGIN IMMEDIATE")
            if validate_request is not None:
                validate_request()
            operation, approval = self._checked_operation(
                operation_id, workspace_id, data_binding, payload_sha256
            )
            if operation["status"] in _COMMITTED:
                return operation, False
            if operation["status"] != "ready":
                raise OperationError("operation_not_ready")
            self._assert_proposal_current(operation)
            validate_authority(operation)
            if (
                approval["followup_id"] is not None
                or self._connection.execute(
                    "SELECT 1 FROM followups WHERE approval_id=?", (approval["id"],)
                ).fetchone()
                is not None
            ):
                raise OperationError("operation_corrupt")
            followup_id = f"FUP-{uuid.uuid4().hex[:12].upper()}"
            self._connection.execute(
                "INSERT INTO followups(id,customer_id,title,status,approval_id,idempotency_key) "
                "VALUES(?,?,?,'open',?,?)",
                (
                    followup_id,
                    operation["payload"]["customer_id"],
                    operation["payload"]["title"],
                    approval["id"],
                    f"operation:{operation_id}",
                ),
            )
            followup = self._connection.execute(
                "SELECT * FROM followups WHERE id=?", (followup_id,)
            ).fetchone()
            assert followup is not None
            self._connection.execute(
                "UPDATE approvals SET followup_id=? WHERE id=?", (followup_id, approval["id"])
            )
            self._connection.execute(
                "UPDATE approval_operations SET status='committed',executed_by=?,"
                "executor_stamp_json=?,committed_at=?,result_json=? WHERE id=?",
                (
                    actor_id,
                    stamp_json,
                    self._operation_now(),
                    _canonical(dict(followup)),
                    operation_id,
                ),
            )
            self._operation_event(operation_id, "committed", actor_id)
            updated = self._operation(operation_id)
            assert updated is not None
            return updated, True

    def _read_persisted_followup(self, operation: dict[str, Any]) -> dict[str, Any] | None:
        """A fresh read-only connection observes the committed business record."""
        followup_id = operation["result"]["id"]
        if self.db_path == ":memory:":
            row = self._connection.execute(
                "SELECT * FROM followups WHERE id=?", (followup_id,)
            ).fetchone()
            return dict(row) if row is not None else None
        uri = Path(self.db_path).expanduser().resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=10)) as connection:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA query_only=ON")
            connection.execute("BEGIN")
            row = connection.execute(
                "SELECT * FROM followups WHERE id=?", (followup_id,)
            ).fetchone()
            return dict(row) if row is not None else None

    def verify_operation(
        self,
        operation_id: str,
        *,
        workspace_id: str,
        data_binding: str,
        actor_id: str,
        payload_sha256: str,
        validate_request: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        with self._lock, self._connection:
            self._connection.execute("BEGIN IMMEDIATE")
            if validate_request is not None:
                validate_request()
            operation, approval = self._checked_operation(
                operation_id, workspace_id, data_binding, payload_sha256
            )
            if operation["status"] not in _COMMITTED:
                raise OperationError("operation_not_committed")
            result = operation["result"]
            if not isinstance(result, dict) or not isinstance(result.get("id"), str):
                raise OperationError("operation_corrupt")
            actual = self._read_persisted_followup(operation)
            expected = {
                "id": result["id"],
                "customer_id": operation["payload"]["customer_id"],
                "title": operation["payload"]["title"],
                "status": "open",
                "approval_id": operation["approval_id"],
                "idempotency_key": f"operation:{operation_id}",
            }
            if actual is None:
                error = "followup_missing"
            elif (
                actual != result
                or any(actual.get(key) != value for key, value in expected.items())
                or approval["followup_id"] != result["id"]
            ):
                error = "followup_mismatch"
            else:
                error = None
            status = "verification_failed" if error else "verified"
            if operation["status"] == status and operation["error_code"] == error:
                return operation
            now = self._operation_now()
            self._connection.execute(
                "UPDATE approval_operations SET status=?,error_code=?,last_checked_at=?,"
                "verified_at=? WHERE id=?",
                (status, error, now, None if error else now, operation_id),
            )
            self._operation_event(operation_id, status, actor_id, error)
            updated = self._operation(operation_id)
            assert updated is not None
            return updated

    def revoke_operation(
        self,
        operation_id: str,
        *,
        workspace_id: str,
        data_binding: str,
        actor_id: str,
        payload_sha256: str,
        validate_request: Callable[[], None] | None = None,
    ) -> tuple[dict[str, Any], bool]:
        with self._lock, self._connection:
            self._connection.execute("BEGIN IMMEDIATE")
            if validate_request is not None:
                validate_request()
            operation, _ = self._checked_operation(
                operation_id, workspace_id, data_binding, payload_sha256
            )
            if operation["status"] == "revoked" and operation["revoked_by"] == actor_id:
                return operation, False
            if operation["status"] in _COMMITTED:
                raise OperationError("operation_already_committed")
            if operation["status"] != "ready":
                raise OperationError("operation_not_ready")
            self._connection.execute(
                "UPDATE approval_operations SET status='revoked',revoked_by=?,revoked_at=? "
                "WHERE id=?",
                (actor_id, self._operation_now(), operation_id),
            )
            self._operation_event(operation_id, "revoked", actor_id)
            updated = self._operation(operation_id)
            assert updated is not None
            return updated, True
