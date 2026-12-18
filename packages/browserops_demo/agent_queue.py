"""Transactional read-only task queue with leases, fencing and bounded recovery.

All lease decisions use the database clock while holding SQLite's write lock. The
queue is designed for multiple processes on one host sharing a local database;
SQLite files on network storage are not a distributed scheduler.
"""

from __future__ import annotations

import hashlib
import hmac
import math
import re
import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from threading import RLock
from typing import Any

from browserops_agent.contracts import AgentTask

from .identity import AuthorizationError

_QUEUE_SCHEMA_VERSION = 4
_TERMINAL_STATUSES = frozenset({"verified", "completed_unverified", "failed", "cancelled"})
_IDENTIFIER = re.compile(r"^[A-Za-z0-9_-]{1,100}$")
_WORKER_ID = re.compile(r"^[A-Za-z0-9_.:@-]{1,128}$")
_ERROR_CODE = re.compile(r"^[a-z0-9_]{1,100}$")


class AgentQueueStore:
    """Queue methods sharing the connection and lock owned by ``DemoStore``."""

    _connection: sqlite3.Connection
    _lock: RLock

    def _queue_now(self) -> float:
        """Fractional Unix timestamp; override only in deterministic tests."""
        return float(
            self._connection.execute("SELECT (julianday('now') - 2440587.5) * 86400.0").fetchone()[
                0
            ]
        )

    def _create_agent_runs_table(self) -> None:
        self._connection.execute(
            """
            CREATE TABLE agent_runs (
                id TEXT PRIMARY KEY,
                task_id TEXT NOT NULL,
                task_json TEXT NOT NULL,
                read_path TEXT NOT NULL DEFAULT 'api' CHECK(read_path IN ('api', 'pages')),
                provider TEXT NOT NULL CHECK(provider IN ('fixture', 'compatible')),
                status TEXT NOT NULL CHECK(status IN (
                    'queued', 'running', 'verified', 'completed_unverified',
                    'failed', 'cancelled'
                )),
                idempotency_key TEXT NOT NULL UNIQUE,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                started_at TEXT,
                finished_at TEXT,
                result_json TEXT,
                error_code TEXT,
                worker_id TEXT,
                lease_token TEXT,
                attempt_count INTEGER NOT NULL DEFAULT 0 CHECK(attempt_count >= 0),
                max_attempts INTEGER NOT NULL DEFAULT 3 CHECK(max_attempts BETWEEN 1 AND 10),
                last_heartbeat_at REAL,
                lease_expires_at REAL,
                cancel_requested_at REAL,
                artifact_dir TEXT,
                submitted_by TEXT,
                workspace_id TEXT,
                CHECK(status != 'running' OR (
                    worker_id IS NOT NULL AND lease_token IS NOT NULL
                    AND lease_expires_at IS NOT NULL AND last_heartbeat_at IS NOT NULL
                    AND attempt_count > 0
                ))
            )
            """
        )

    def _init_agent_queue_schema(self) -> None:
        """Create or migrate the queue atomically, retaining every legacy record.

        Round 4 has no ownership token. Its interrupted running tasks are failed
        conservatively; they are never silently adopted by a new worker. Stop all
        old workers before upgrading: fencing cannot change an old process's SQL.
        """
        with self._lock, self._connection:
            self._connection.execute("BEGIN IMMEDIATE")
            self._connection.execute(
                "CREATE TABLE IF NOT EXISTS browserops_schema_meta ("
                "name TEXT PRIMARY KEY, version INTEGER NOT NULL)"
            )
            version_row = self._connection.execute(
                "SELECT version FROM browserops_schema_meta WHERE name = 'agent_queue'"
            ).fetchone()
            version = int(version_row[0]) if version_row is not None else 1
            if version > _QUEUE_SCHEMA_VERSION:
                raise RuntimeError("agent queue schema is newer than this application")
            exists = self._connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'agent_runs'"
            ).fetchone()
            migrated = False
            if exists is None:
                self._create_agent_runs_table()
            elif version == 1:
                columns = {
                    row[1] for row in self._connection.execute("PRAGMA table_info(agent_runs)")
                }
                if "lease_token" in columns:
                    raise RuntimeError("agent queue schema metadata is missing or inconsistent")
                self._connection.execute("ALTER TABLE agent_runs RENAME TO agent_runs_legacy")
                self._create_agent_runs_table()
                self._connection.execute(
                    """
                    INSERT INTO agent_runs (
                        id, task_id, task_json, provider, status, idempotency_key,
                        created_at, started_at, finished_at, result_json, error_code,
                        attempt_count
                    )
                    SELECT id, task_id, task_json, provider,
                        CASE WHEN status = 'running' THEN 'failed' ELSE status END,
                        idempotency_key, created_at, started_at,
                        CASE WHEN status = 'running' THEN CURRENT_TIMESTAMP ELSE finished_at END,
                        CASE WHEN status = 'running' THEN NULL ELSE result_json END,
                        CASE WHEN status = 'running' THEN 'legacy_worker_interrupted'
                            ELSE error_code END,
                        CASE WHEN status = 'queued' THEN 0 ELSE 1 END
                    FROM agent_runs_legacy
                    """
                )
                self._connection.execute("DROP TABLE agent_runs_legacy")
                migrated = True
            elif version == 2:
                columns = {
                    row[1] for row in self._connection.execute("PRAGMA table_info(agent_runs)")
                }
                if "lease_token" not in columns or {"submitted_by", "workspace_id"} & columns:
                    raise RuntimeError("agent queue schema metadata is missing or inconsistent")
                # Imported legacy runs retain NULL provenance. A secure worker
                # refuses those runs rather than assigning an invented owner.
                self._connection.execute("ALTER TABLE agent_runs ADD COLUMN submitted_by TEXT")
                self._connection.execute("ALTER TABLE agent_runs ADD COLUMN workspace_id TEXT")
            if exists is not None and version in (2, 3):
                self._connection.execute(
                    "ALTER TABLE agent_runs ADD COLUMN read_path TEXT NOT NULL DEFAULT 'api' "
                    "CHECK(read_path IN ('api', 'pages'))"
                )
            self._connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_agent_runs_status_created "
                "ON agent_runs(status, created_at)"
            )
            self._connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_agent_runs_lease_expiry "
                "ON agent_runs(lease_expires_at) WHERE status = 'running'"
            )
            self._connection.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_agent_runs_lease_token "
                "ON agent_runs(lease_token) WHERE lease_token IS NOT NULL"
            )
            self._connection.execute(
                """
                CREATE TABLE IF NOT EXISTS agent_run_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id TEXT NOT NULL REFERENCES agent_runs(id),
                    kind TEXT NOT NULL,
                    attempt_count INTEGER NOT NULL,
                    created_at REAL NOT NULL,
                    code TEXT
                )
                """
            )
            self._connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_agent_run_events_run "
                "ON agent_run_events(run_id, id)"
            )
            if migrated:
                self._connection.execute(
                    """
                    INSERT INTO agent_run_events(run_id, kind, attempt_count, created_at, code)
                    SELECT id, 'migrated', attempt_count, ?,
                        CASE WHEN error_code = 'legacy_worker_interrupted'
                            THEN error_code ELSE 'legacy_record' END
                    FROM agent_runs
                    """,
                    (self._queue_now(),),
                )
            self._connection.execute(
                "INSERT INTO browserops_schema_meta(name, version) VALUES ('agent_queue', ?) "
                "ON CONFLICT(name) DO UPDATE SET version = excluded.version",
                (_QUEUE_SCHEMA_VERSION,),
            )

    @staticmethod
    def _canonical_agent_task(task_id: str, task_json: str) -> str:
        task = AgentTask.model_validate_json(task_json)
        if task.task_id != task_id:
            raise ValueError("task_id must match the submitted task")
        # Persist only the explicitly supported read-only task contract. Any future
        # write-task type needs a separate recovery policy, never an automatic opt-in.
        if task.goal.kind not in {
            "customer_lookup", "customer_segment", "ticket_lookup",
            "customer_support_overview", "customer_followup_candidates",
        }:
            raise ValueError("task is not eligible for read-only queue execution")
        return task.model_dump_json()

    @staticmethod
    def _validate_lease(worker_id: str, lease_seconds: float) -> None:
        if not isinstance(worker_id, str) or not _WORKER_ID.fullmatch(worker_id):
            raise ValueError("worker_id must be a safe identifier of 1 to 128 characters")
        if (
            isinstance(lease_seconds, bool)
            or not isinstance(lease_seconds, (float, int))
            or not math.isfinite(lease_seconds)
            or not 0 < lease_seconds <= 3600
        ):
            raise ValueError("lease_seconds must be finite, positive and at most 3600")

    def _agent_run(self, run_id: str) -> dict[str, Any] | None:
        row = self._connection.execute(
            "SELECT * FROM agent_runs WHERE id = ?", (run_id,)
        ).fetchone()
        return dict(row) if row is not None else None

    def _agent_event(
        self, record: dict[str, Any], kind: str, now: float, code: str | None = None
    ) -> None:
        self._connection.execute(
            "INSERT INTO agent_run_events(run_id, kind, attempt_count, created_at, code) "
            "VALUES (?, ?, ?, ?, ?)",
            (record["id"], kind, record["attempt_count"], now, code),
        )

    def create_agent_run(
        self,
        run_id: str,
        task_id: str,
        task_json: str,
        provider: str,
        idempotency_key: str,
        *,
        read_path: str = "api",
        max_attempts: int = 3,
        submitted_by: str | None = None,
        workspace_id: str | None = None,
    ) -> tuple[dict[str, Any], bool]:
        """Enqueue one validated read-only task or replay its immutable submission."""
        if not isinstance(run_id, str) or not _IDENTIFIER.fullmatch(run_id):
            raise ValueError("run_id must be a safe identifier of 1 to 100 characters")
        if read_path not in {"api", "pages"} or (read_path == "pages" and not workspace_id):
            raise ValueError("invalid workspace read path")
        if provider not in {"fixture", "compatible"}:
            raise ValueError("unsupported provider")
        if not isinstance(idempotency_key, str) or not 8 <= len(idempotency_key) <= 128:
            raise ValueError("idempotency_key must contain 8 to 128 characters")
        if type(max_attempts) is not int or not 1 <= max_attempts <= 10:
            raise ValueError("max_attempts must be an integer between 1 and 10")
        if (submitted_by is None) != (workspace_id is None):
            raise ValueError("submission identity and workspace must be provided together")
        for value in (submitted_by, workspace_id):
            if value is not None and (
                not isinstance(value, str) or not _IDENTIFIER.fullmatch(value)
            ):
                raise ValueError("submission identity and workspace must be safe identifiers")
        task_json = self._canonical_agent_task(task_id, task_json)
        with self._lock, self._connection:
            self._connection.execute("BEGIN IMMEDIATE")
            existing = self._connection.execute(
                "SELECT * FROM agent_runs WHERE idempotency_key = ?", (idempotency_key,)
            ).fetchone()
            if existing is not None:
                record = dict(existing)
                if (
                    self._canonical_agent_task(record["task_id"], record["task_json"]) != task_json
                    or record["read_path"] != read_path
                    or record["provider"] != provider
                    or record["max_attempts"] != max_attempts
                    or record["submitted_by"] != submitted_by
                    or record["workspace_id"] != workspace_id
                ):
                    raise ValueError("idempotency key was reused for a different task")
                return record, False
            self._connection.execute(
                """
                INSERT INTO agent_runs
                    (id, task_id, task_json, provider, status, idempotency_key, max_attempts,
                     submitted_by, workspace_id, read_path)
                VALUES (?, ?, ?, ?, 'queued', ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    task_id,
                    task_json,
                    provider,
                    idempotency_key,
                    max_attempts,
                    submitted_by,
                    workspace_id,
                    read_path,
                ),
            )
            record = self._agent_run(run_id)
            assert record is not None
            self._agent_event(record, "queued", self._queue_now())
            return record, True

    def get_agent_run(self, run_id: str) -> dict[str, Any] | None:
        with self._lock:
            return self._agent_run(run_id)

    def list_agent_runs(self, limit: int = 50) -> list[dict[str, Any]]:
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("limit must be between 1 and 100")
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM agent_runs ORDER BY created_at DESC, id DESC LIMIT ?", (limit,)
            ).fetchall()
            return [dict(row) for row in rows]

    def list_agent_run_events(self, run_id: str) -> list[dict[str, Any]]:
        with self._lock:
            return [
                dict(row)
                for row in self._connection.execute(
                    "SELECT id, run_id, kind, attempt_count, created_at, code "
                    "FROM agent_run_events WHERE run_id = ? ORDER BY id",
                    (run_id,),
                ).fetchall()
            ]

    def _recover_expired_agent_runs(self, now: float) -> int:
        rows = self._connection.execute(
            "SELECT * FROM agent_runs WHERE status = 'running' AND lease_expires_at <= ?",
            (now,),
        ).fetchall()
        for row in rows:
            record = dict(row)
            self._agent_event(record, "lease_expired", now, "lease_expired")
            status, code = "queued", None
            if record["cancel_requested_at"] is not None:
                status, code = "cancelled", "cancelled"
            elif record["attempt_count"] >= record["max_attempts"]:
                status, code = "failed", "lease_exhausted"
            else:
                try:
                    if not _IDENTIFIER.fullmatch(record["id"]):
                        raise ValueError("unsafe legacy run identifier")
                    self._canonical_agent_task(record["task_id"], record["task_json"])
                except (ValueError, TypeError):
                    status, code = "failed", "task_not_retryable"
            self._connection.execute(
                """
                UPDATE agent_runs SET status = ?, error_code = ?, result_json = NULL,
                    worker_id = NULL, lease_token = NULL, lease_expires_at = NULL,
                    finished_at = CASE WHEN ? = 'queued' THEN NULL ELSE CURRENT_TIMESTAMP END,
                    artifact_dir = CASE WHEN ? = 'queued' THEN NULL ELSE artifact_dir END
                WHERE id = ?
                """,
                (status, code, status, status, record["id"]),
            )
            self._agent_event(record, "requeued" if status == "queued" else status, now, code)
        return len(rows)

    def recover_expired_agent_runs(self) -> int:
        """Recover only expired read-only attempts, within their persisted retry budget."""
        with self._lock, self._connection:
            self._connection.execute("BEGIN IMMEDIATE")
            return self._recover_expired_agent_runs(self._queue_now())

    def claim_next_agent_run(
        self,
        run_id: str | None = None,
        *,
        worker_id: str,
        lease_seconds: float = 30.0,
    ) -> dict[str, Any] | None:
        """Atomically recover expired leases and claim one task with a new fence."""
        self._validate_lease(worker_id, lease_seconds)
        with self._lock, self._connection:
            self._connection.execute("BEGIN IMMEDIATE")
            now = self._queue_now()
            self._recover_expired_agent_runs(now)
            while True:
                row = self._connection.execute(
                    "SELECT * FROM agent_runs WHERE status = 'queued' "
                    + ("AND id = ? " if run_id is not None else "")
                    + "ORDER BY created_at, id LIMIT 1",
                    (run_id,) if run_id is not None else (),
                ).fetchone()
                if row is None:
                    return None
                record = dict(row)
                try:
                    if not _IDENTIFIER.fullmatch(record["id"]):
                        raise ValueError("unsafe legacy run identifier")
                    self._canonical_agent_task(record["task_id"], record["task_json"])
                    if record["attempt_count"] >= record["max_attempts"]:
                        raise ValueError("attempt budget exhausted")
                except (ValueError, TypeError):
                    self._connection.execute(
                        "UPDATE agent_runs SET status = 'failed', "
                        "error_code = 'invalid_queued_task', finished_at = CURRENT_TIMESTAMP "
                        "WHERE id = ?",
                        (record["id"],),
                    )
                    self._agent_event(record, "failed", now, "invalid_queued_task")
                    continue
                # Reclamation may have processed many abandoned rows. A new lease
                # begins at its own claim, not at the start of that recovery pass.
                now = self._queue_now()
                self._connection.execute(
                    """
                    UPDATE agent_runs SET status = 'running', started_at = CURRENT_TIMESTAMP,
                        finished_at = NULL, result_json = NULL, error_code = NULL,
                        worker_id = ?, lease_token = ?, attempt_count = attempt_count + 1,
                        last_heartbeat_at = ?, lease_expires_at = ?, artifact_dir = NULL
                    WHERE id = ? AND status = 'queued'
                    """,
                    (worker_id, uuid.uuid4().hex, now, now + lease_seconds, record["id"]),
                )
                claimed = self._agent_run(record["id"])
                assert claimed is not None
                self._agent_event(claimed, "claimed", now)
                return claimed

    @staticmethod
    def _owns_agent_run(
        record: dict[str, Any] | None, worker_id: str, lease_token: str, now: float
    ) -> bool:
        return bool(
            record is not None
            and record["status"] == "running"
            and record["worker_id"] == worker_id
            and record["lease_token"] == lease_token
            and record["lease_expires_at"] > now
        )

    def _assert_agent_read_authority(
        self,
        *,
        workspace_id: str,
        data_binding: str,
        subject_id: str,
        run_id: str,
        worker_id: str,
        attempt_count: int,
        lease_token_hash: str,
    ) -> None:
        """Check an attempt binding against this transaction's actual workspace."""
        if not self._connection.in_transaction:
            raise AuthorizationError("service_authority_unavailable", 503)
        if (
            not isinstance(run_id, str)
            or not _IDENTIFIER.fullmatch(run_id)
            or not isinstance(worker_id, str)
            or not _WORKER_ID.fullmatch(worker_id)
            or type(attempt_count) is not int
            or attempt_count <= 0
            or not isinstance(lease_token_hash, str)
            or re.fullmatch(r"[0-9a-f]{64}", lease_token_hash) is None
        ):
            raise AuthorizationError("invalid_service_credentials", 401)
        bindings = self._connection.execute(
            "SELECT singleton,workspace_id,data_binding FROM workspace_binding LIMIT 2"
        ).fetchall()
        record = self._agent_run(run_id)
        now = self._queue_now()
        if (
            len(bindings) != 1
            or bindings[0]["singleton"] != 1
            or bindings[0]["workspace_id"] != workspace_id
            or bindings[0]["data_binding"] != data_binding
            or record is None
            or record["status"] != "running"
            or record["workspace_id"] != workspace_id
            or record["submitted_by"] != subject_id
            or record["worker_id"] != worker_id
            or record["attempt_count"] != attempt_count
            or record["cancel_requested_at"] is not None
            or not isinstance(record["lease_token"], str)
            or re.fullmatch(r"[0-9a-f]{32}", record["lease_token"]) is None
            or type(record["lease_expires_at"]) not in (float, int)
            or not math.isfinite(record["lease_expires_at"])
            or not math.isfinite(now)
            or record["lease_expires_at"] <= now
        ):
            raise AuthorizationError("invalid_service_credentials", 401)
        actual = hashlib.sha256(record["lease_token"].encode("ascii")).hexdigest()
        if not hmac.compare_digest(actual, lease_token_hash):
            raise AuthorizationError("invalid_service_credentials", 401)

    @contextmanager
    def agent_read_guard(
        self,
        *,
        workspace_id: str,
        data_binding: str,
        subject_id: str,
        run_id: str,
        worker_id: str,
        attempt_count: int,
        lease_token_hash: str,
    ) -> Iterator[None]:
        """Serialize a short synchronous read against queue cancellation/takeover.

        The caller must hold the identity guard first. Never await, call a network
        service, enter a registry, or mutate this store inside the yielded scope.
        Time can pass while both DB locks are held, so expiry is checked on exit too.
        """
        binding: dict[str, Any] = {
            "workspace_id": workspace_id,
            "data_binding": data_binding,
            "subject_id": subject_id,
            "run_id": run_id,
            "worker_id": worker_id,
            "attempt_count": attempt_count,
            "lease_token_hash": lease_token_hash,
        }
        with self._lock:
            if self._connection.in_transaction:
                raise RuntimeError("service read transactions cannot be nested")
            with self._connection:
                self._connection.execute("BEGIN IMMEDIATE")
                self._assert_agent_read_authority(**binding)
                try:
                    yield
                finally:
                    self._assert_agent_read_authority(**binding)

    def heartbeat_agent_run(
        self,
        run_id: str,
        *,
        worker_id: str,
        lease_token: str,
        lease_seconds: float,
    ) -> dict[str, Any] | None:
        """Renew a live owned lease; expired tokens can never resurrect a task."""
        self._validate_lease(worker_id, lease_seconds)
        with self._lock, self._connection:
            self._connection.execute("BEGIN IMMEDIATE")
            now = self._queue_now()
            record = self._agent_run(run_id)
            if not self._owns_agent_run(record, worker_id, lease_token, now):
                return None
            assert record is not None
            # A cancellation request stops lease extension. Return the flagged row
            # so the owner can perform cooperative browser cleanup before expiry.
            if record["cancel_requested_at"] is not None:
                return record
            self._connection.execute(
                "UPDATE agent_runs SET last_heartbeat_at = ?, lease_expires_at = ? WHERE id = ?",
                (now, now + lease_seconds, run_id),
            )
            return self._agent_run(run_id)

    def set_agent_run_artifact_dir(
        self,
        run_id: str,
        artifact_dir: str,
        *,
        worker_id: str,
        lease_token: str,
    ) -> bool:
        """Associate an attempt directory only while its owner holds a live lease."""
        if not isinstance(artifact_dir, str) or not artifact_dir or len(artifact_dir) > 4096:
            raise ValueError("artifact_dir must be a nonempty path of at most 4096 characters")
        with self._lock, self._connection:
            self._connection.execute("BEGIN IMMEDIATE")
            record = self._agent_run(run_id)
            if not self._owns_agent_run(record, worker_id, lease_token, self._queue_now()):
                return False
            assert record is not None
            if record["cancel_requested_at"] is not None:
                return False
            if record["artifact_dir"] is not None and record["artifact_dir"] != artifact_dir:
                raise ValueError("artifact directory is immutable for this attempt")
            self._connection.execute(
                "UPDATE agent_runs SET artifact_dir = ? WHERE id = ?", (artifact_dir, run_id)
            )
            return True

    def request_agent_run_cancel(self, run_id: str) -> dict[str, Any] | None:
        """Idempotently cancel a queued task or signal its active owner to stop."""
        with self._lock, self._connection:
            self._connection.execute("BEGIN IMMEDIATE")
            record = self._agent_run(run_id)
            if record is None or record["status"] in _TERMINAL_STATUSES:
                return record
            now = self._queue_now()
            if record["cancel_requested_at"] is None:
                self._connection.execute(
                    "UPDATE agent_runs SET cancel_requested_at = ? WHERE id = ?", (now, run_id)
                )
                self._agent_event(record, "cancel_requested", now)
            if record["status"] == "queued":
                self._connection.execute(
                    "UPDATE agent_runs SET status = 'cancelled', error_code = 'cancelled', "
                    "finished_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (run_id,),
                )
                self._agent_event(record, "cancelled", now, "cancelled")
            elif record["lease_expires_at"] <= now:
                # A dead owner cannot acknowledge cancellation. Reclamation never
                # retries a cancellation request, even with attempt budget left.
                self._recover_expired_agent_runs(now)
            return self._agent_run(run_id)

    def finish_agent_run(
        self,
        run_id: str,
        status: str,
        result_json: str | None,
        error_code: str | None = None,
        *,
        worker_id: str,
        lease_token: str,
    ) -> bool:
        """Commit a terminal result only for a live owner; cancellation wins.

        A true return means a terminal transition committed. Callers must read the
        authoritative row, because a concurrent cancellation suppresses a success.
        """
        if status not in _TERMINAL_STATUSES:
            raise ValueError("invalid terminal agent-run status")
        if error_code is not None and not _ERROR_CODE.fullmatch(error_code):
            raise ValueError("error_code must be a stable lowercase identifier")
        with self._lock, self._connection:
            self._connection.execute("BEGIN IMMEDIATE")
            now = self._queue_now()
            record = self._agent_run(run_id)
            if not self._owns_agent_run(record, worker_id, lease_token, now):
                return False
            assert record is not None
            if record["cancel_requested_at"] is not None or status == "cancelled":
                status, result_json, error_code = "cancelled", None, "cancelled"
            self._connection.execute(
                """
                UPDATE agent_runs SET status = ?, result_json = ?, error_code = ?,
                    finished_at = CURRENT_TIMESTAMP, worker_id = NULL,
                    lease_token = NULL, lease_expires_at = NULL
                WHERE id = ?
                """,
                (status, result_json, error_code, run_id),
            )
            self._agent_event(record, status, now, error_code)
            return True
