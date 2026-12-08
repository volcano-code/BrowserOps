"""Bounded supervisor presence and workspace operational snapshots.

Presence is a statement about the host supervisor's heartbeat, not a queue lease,
browser preflight or grant of authority. Every timestamp uses the workspace DB
clock. Operational probes are real UPDATE statements rolled back before return.
"""

from __future__ import annotations

import math
import re
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from threading import RLock
from typing import Any

from .evidence_store import EVIDENCE_QUOTA_BYTES

MAX_WORKER_REGISTRATIONS = 1024
QUEUE_STATES = (
    "queued", "running", "verified", "completed_unverified", "failed", "cancelled",
)
EVIDENCE_STATES = ("ready", "expired", "failed", "pruned", "not_captured", "not_available")
_INSTANCE = re.compile(r"[0-9a-f]{32}\Z")
_WORKER = re.compile(r"[A-Za-z0-9_.:@-]{1,128}\Z")
_VERSION = 1


class OperationalError(ValueError):
    """Stable operational failures; raw SQLite errors and paths stay private."""

    def __init__(self, code: str, status_code: int = 503) -> None:
        self.code = code
        self.status_code = status_code
        super().__init__(code)


def _number(value: object) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
        and 0 <= value < 1e15
    )


def _instance(value: str) -> None:
    if not isinstance(value, str) or not _INSTANCE.fullmatch(value):
        raise OperationalError("worker_presence_invalid", 422)


class OperationalStore:
    _connection: sqlite3.Connection
    _lock: RLock

    @contextmanager
    def _operational_transaction(self) -> Iterator[None]:
        try:
            with self._lock:
                if self._connection.in_transaction:
                    raise OperationalError("operations_transaction_unavailable")
                with self._connection:
                    self._connection.execute("BEGIN IMMEDIATE")
                    yield
        except sqlite3.Error:
            raise OperationalError("operations_storage_unavailable") from None

    def _operations_now(self) -> float:
        value = self._connection.execute(
            "SELECT (julianday('now')-2440587.5)*86400.0"
        ).fetchone()[0]
        if not _number(value):
            raise OperationalError("operations_clock_invalid")
        return float(value)

    def _init_operational_schema(self) -> None:
        with self._operational_transaction():
            version = self._connection.execute(
                "SELECT version FROM browserops_schema_meta WHERE name='runtime_monitoring'"
            ).fetchone()
            tables = {
                row[0]
                for row in self._connection.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' "
                    "AND name IN ('runtime_workers','runtime_probe')"
                )
            }
            if version is not None:
                if version[0] != _VERSION or tables != {"runtime_workers", "runtime_probe"}:
                    raise OperationalError("operations_schema_invalid")
                return
            if tables:
                raise OperationalError("operations_schema_invalid")
            self._connection.execute(
                """CREATE TABLE runtime_workers (
                    instance_id TEXT PRIMARY KEY,
                    worker_id TEXT NOT NULL,
                    workspace_id TEXT NOT NULL,
                    data_binding TEXT NOT NULL,
                    started_at REAL NOT NULL,
                    heartbeat_at REAL NOT NULL,
                    expires_at REAL NOT NULL,
                    ttl_seconds REAL NOT NULL CHECK(ttl_seconds BETWEEN 0.3 AND 180),
                    stopped_at REAL,
                    CHECK(heartbeat_at>=started_at AND expires_at>heartbeat_at),
                    CHECK(stopped_at IS NULL OR stopped_at>=started_at)
                )"""
            )
            self._connection.execute(
                "CREATE INDEX idx_runtime_workers_expiry ON runtime_workers(expires_at)"
            )
            self._connection.execute(
                "CREATE TABLE runtime_probe (singleton INTEGER PRIMARY KEY CHECK(singleton=1),"
                "value INTEGER NOT NULL CHECK(value IN (0,1)))"
            )
            self._connection.execute("INSERT INTO runtime_probe VALUES(1,0)")
            self._connection.execute(
                "INSERT INTO browserops_schema_meta(name,version) VALUES('runtime_monitoring',?)",
                (_VERSION,),
            )

    def _operations_scope(self, workspace_id: str, data_binding: str) -> None:
        rows = self._connection.execute(
            "SELECT singleton,workspace_id,data_binding FROM workspace_binding LIMIT 2"
        ).fetchall()
        if (
            len(rows) != 1
            or rows[0]["singleton"] != 1
            or rows[0]["workspace_id"] != workspace_id
            or rows[0]["data_binding"] != data_binding
        ):
            raise OperationalError("operations_binding_mismatch")

    def register_worker_presence(
        self, *, instance_id: str, worker_id: str, workspace_id: str,
        data_binding: str, ttl_seconds: float,
    ) -> None:
        _instance(instance_id)
        if (
            not isinstance(worker_id, str)
            or not _WORKER.fullmatch(worker_id)
            or not _number(ttl_seconds)
            or not 0.3 <= ttl_seconds <= 180
        ):
            raise OperationalError("worker_presence_invalid", 422)
        with self._operational_transaction():
            self._operations_scope(workspace_id, data_binding)
            now = self._operations_now()
            if self._connection.execute(
                "SELECT 1 FROM runtime_workers WHERE instance_id=?", (instance_id,)
            ).fetchone():
                raise OperationalError("worker_presence_already_registered", 409)
            # This is a bounded current-presence inventory, not an audit log.
            # Evict only stopped/expired entries when capacity is required.
            count = self._connection.execute("SELECT count(*) FROM runtime_workers").fetchone()[0]
            if count >= MAX_WORKER_REGISTRATIONS:
                self._connection.execute(
                    "DELETE FROM runtime_workers WHERE instance_id IN ("
                    "SELECT instance_id FROM runtime_workers WHERE stopped_at IS NOT NULL "
                    "OR expires_at<=? ORDER BY heartbeat_at,instance_id LIMIT ?)",
                    (now, count - MAX_WORKER_REGISTRATIONS + 1),
                )
                count = self._connection.execute(
                    "SELECT count(*) FROM runtime_workers"
                ).fetchone()[0]
                if count >= MAX_WORKER_REGISTRATIONS:
                    raise OperationalError("worker_presence_capacity_exceeded")
            self._connection.execute(
                "INSERT INTO runtime_workers(instance_id,worker_id,workspace_id,data_binding,"
                "started_at,heartbeat_at,expires_at,ttl_seconds) VALUES(?,?,?,?,?,?,?,?)",
                (instance_id, worker_id, workspace_id, data_binding,
                 now, now, now + ttl_seconds, ttl_seconds),
            )

    def heartbeat_worker_presence(
        self, *, instance_id: str, workspace_id: str, data_binding: str,
    ) -> bool:
        _instance(instance_id)
        with self._operational_transaction():
            self._operations_scope(workspace_id, data_binding)
            now = self._operations_now()
            changed = self._connection.execute(
                "UPDATE runtime_workers SET heartbeat_at=?,expires_at=?+ttl_seconds "
                "WHERE instance_id=? AND workspace_id=? AND data_binding=? "
                "AND stopped_at IS NULL AND heartbeat_at<=?",
                (now, now, instance_id, workspace_id, data_binding, now),
            ).rowcount
            return changed == 1

    def stop_worker_presence(
        self, *, instance_id: str, workspace_id: str, data_binding: str,
    ) -> bool:
        _instance(instance_id)
        with self._operational_transaction():
            self._operations_scope(workspace_id, data_binding)
            now = self._operations_now()
            return self._connection.execute(
                "UPDATE runtime_workers SET stopped_at=? WHERE instance_id=? "
                "AND workspace_id=? AND data_binding=? AND stopped_at IS NULL AND started_at<=?",
                (now, instance_id, workspace_id, data_binding, now),
            ).rowcount == 1

    def _probe_workspace_write(self) -> None:
        before = self._connection.execute(
            "SELECT value FROM runtime_probe WHERE singleton=1"
        ).fetchone()
        if before is None or type(before[0]) is not int or before[0] not in {0, 1}:
            raise OperationalError("operations_probe_invalid")
        self._connection.execute("SAVEPOINT operations_write_probe")
        try:
            if self._connection.execute(
                "UPDATE runtime_probe SET value=1-value WHERE singleton=1"
            ).rowcount != 1:
                raise OperationalError("operations_probe_invalid")
            changed = self._connection.execute(
                "SELECT value FROM runtime_probe WHERE singleton=1"
            ).fetchone()[0]
            if changed != 1 - before[0]:
                raise OperationalError("operations_probe_invalid")
        finally:
            self._connection.execute("ROLLBACK TO operations_write_probe")
            self._connection.execute("RELEASE operations_write_probe")

    def operational_snapshot(
        self, *, workspace_id: str, data_binding: str,
        validate_request: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        with self._operational_transaction():
            if validate_request is not None:
                validate_request()
            self._operations_scope(workspace_id, data_binding)
            self._probe_workspace_write()
            now = self._operations_now()
            workers = {"fresh": 0, "stale": 0, "stopped": 0}
            rows = self._connection.execute(
                "SELECT workspace_id,data_binding,started_at,heartbeat_at,expires_at,"
                "ttl_seconds,stopped_at FROM runtime_workers LIMIT ?",
                (MAX_WORKER_REGISTRATIONS + 1,),
            ).fetchall()
            if len(rows) > MAX_WORKER_REGISTRATIONS:
                raise OperationalError("operations_snapshot_invalid")
            last_heartbeat = None
            for row in rows:
                if (
                    row["workspace_id"] != workspace_id
                    or row["data_binding"] != data_binding
                    or not all(_number(row[key]) for key in (
                        "started_at", "heartbeat_at", "expires_at", "ttl_seconds",
                    ))
                    or not 0.3 <= row["ttl_seconds"] <= 180
                    or not row["started_at"] <= row["heartbeat_at"] < row["expires_at"]
                    or (row["stopped_at"] is not None and not _number(row["stopped_at"]))
                ):
                    raise OperationalError("operations_snapshot_invalid")
                state = (
                    "stopped" if row["stopped_at"] is not None
                    else "fresh" if row["heartbeat_at"] <= now < row["expires_at"]
                    else "stale"
                )
                workers[state] += 1
                if row["heartbeat_at"] <= now:
                    last_heartbeat = max(last_heartbeat or 0, row["heartbeat_at"])
            counts = dict.fromkeys(QUEUE_STATES, 0)
            for row in self._connection.execute(
                "SELECT status,count(*) AS count FROM agent_runs "
                "WHERE workspace_id=? GROUP BY status", (workspace_id,),
            ):
                if row["status"] not in counts:
                    raise OperationalError("operations_snapshot_invalid")
                counts[row["status"]] = row["count"]
            oldest = self._connection.execute(
                "SELECT min((julianday(created_at)-2440587.5)*86400.0) FROM agent_runs "
                "WHERE workspace_id=? AND status='queued'", (workspace_id,),
            ).fetchone()[0]
            if counts["queued"] and not _number(oldest):
                raise OperationalError("operations_snapshot_invalid")
            expired = self._connection.execute(
                "SELECT count(*) FROM agent_runs WHERE workspace_id=? AND status='running' "
                "AND lease_expires_at<=?", (workspace_id, now),
            ).fetchone()[0]
            unbound = self._connection.execute(
                "SELECT count(*) FROM agent_runs WHERE workspace_id IS NULL"
            ).fetchone()[0]
            evidence = dict.fromkeys(EVIDENCE_STATES, 0)
            for row in self._connection.execute(
                "SELECT CASE WHEN e.status='ready' AND e.expires_at<=? THEN 'expired' "
                "WHEN e.status IS NOT NULL THEN e.status "
                "WHEN r.attempt_count=0 OR r.artifact_dir IS NULL THEN 'not_available' "
                "ELSE 'not_captured' END AS state,count(*) AS count FROM agent_runs r "
                "LEFT JOIN evidence_archives e ON e.run_id=r.id "
                "AND e.attempt_count=r.attempt_count "
                "WHERE r.workspace_id=? AND r.status NOT IN ('queued','running') GROUP BY state",
                (now, workspace_id),
            ):
                if row["state"] not in evidence:
                    raise OperationalError("operations_snapshot_invalid")
                evidence[row["state"]] = row["count"]
            retained_bytes = self._connection.execute(
                "SELECT coalesce(sum(length(archive_blob)),0) FROM evidence_archives "
                "WHERE workspace_id=? AND data_binding=?", (workspace_id, data_binding),
            ).fetchone()[0]
            retention = self._connection.execute(
                "SELECT retention_days FROM evidence_policy WHERE singleton=1"
            ).fetchone()
            if retention is None or type(retention[0]) is not int or not 1 <= retention[0] <= 365:
                raise OperationalError("operations_snapshot_invalid")
            ready = workers["fresh"] > 0
            presence = (
                "fresh" if ready else "stale" if workers["stale"]
                else "stopped" if workers["stopped"] else "missing"
            )
            warnings = []
            for condition, code in (
                (expired, "queue_expired_leases"),
                (unbound, "queue_unbound_runs"),
                (evidence["failed"], "evidence_capture_failed"),
                (evidence["not_captured"], "evidence_not_captured"),
                (retained_bytes >= EVIDENCE_QUOTA_BYTES, "evidence_quota_exhausted"),
            ):
                if condition:
                    warnings.append(code)
            result = {
                "schema_version": 1,
                "status": "ready" if ready else "degraded",
                "ready": ready,
                "reasons": [] if ready else ["worker_" + presence],
                "warnings": warnings,
                "observed_at": now,
                "checks": {
                    "configuration": "not_probed",
                    "identity_database": "not_probed", "workspace_database": "read_write",
                    "worker_presence": presence, "browser_capability": "not_probed",
                },
                "workers": {
                    **workers, "latest_heartbeat_age_seconds": (
                        None if last_heartbeat is None else now - last_heartbeat
                    ), "scope": "supervisor_process",
                },
                "queue": {
                    "counts": counts,
                    "oldest_queued_age_seconds": max(0.0, now - oldest) if oldest else 0.0,
                    "expired_leases": expired, "unbound_runs": unbound,
                },
                "evidence": {
                    "counts": evidence, "retained_bytes": retained_bytes,
                    "quota_bytes": EVIDENCE_QUOTA_BYTES, "retention_days": retention[0],
                },
            }
            if validate_request is not None:
                validate_request()
            return result
