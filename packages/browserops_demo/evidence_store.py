"""Workspace-local immutable evidence archives and transactional access receipts.

Archive bytes, their manifest and audit receipts share one SQLite transaction.
Identity authority must be acquired before entering these methods; callbacks may
recheck that already-held authority, but must never acquire it in reverse order.
The quota measures retained BLOB bytes, not the SQLite file, WAL or raw captures.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from threading import RLock
from typing import Any

from browserops_core.evidence import (
    MAX_ARCHIVE_BYTES,
    EvidenceArchive,
    EvidenceError,
    verify_evidence_archive,
)

EVIDENCE_QUOTA_BYTES = 256 * 1024 * 1024
DEFAULT_RETENTION_DAYS = 30
MAX_RETENTION_DAYS = 365
MAX_PRUNE_BATCH = 100
MAX_AUDIT_PAGE = 1000
_SCHEMA_VERSION = 1
_MAX_MANIFEST_BYTES = 256 * 1024
_MAX_AUDIT_DETAIL_BYTES = 4096
_MAX_SQLITE_ID = (1 << 63) - 1
_TERMINAL = frozenset({"verified", "completed_unverified", "failed", "cancelled"})
_IDENTIFIER = re.compile(r"[A-Za-z0-9_-]{1,100}\Z")
_WORKSPACE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")
_ERROR_CODE = re.compile(r"[a-z][a-z0-9_]{0,99}\Z")
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")
_METADATA_COLUMNS = (
    "run_id,attempt_count,workspace_id,data_binding,status,created_at,updated_at,"
    "expires_at,retention_days,archive_sha256,"
    "CASE WHEN typeof(manifest_json)='text' "
    "AND length(CAST(manifest_json AS BLOB))<=? THEN manifest_json END AS manifest_json,"
    "size_bytes,error_code,pruned_at,typeof(archive_blob) AS archive_type,"
    "coalesce(length(archive_blob),0) AS stored_bytes"
)
_REQUIRED_TRIGGERS = frozenset({
    "immutable_evidence_key", "immutable_evidence_archive", "evidence_archive_transition",
    "retain_evidence_tombstone", "append_only_evidence_audit_update",
    "append_only_evidence_audit_delete",
})


class EvidenceStoreError(ValueError):
    """Stable failures suitable for an API, without paths or exception contents."""

    def __init__(self, code: str, status_code: int = 409) -> None:
        self.code = code
        self.status_code = status_code
        super().__init__(code)


def _canonical(value: Any) -> str:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )


def _sha_text(value: str | None) -> str | None:
    return hashlib.sha256(value.encode("utf-8")).hexdigest() if value is not None else None


def _safe_identifier(value: object) -> bool:
    return bool(
        isinstance(value, str)
        and _IDENTIFIER.fullmatch(value)
        and "bow_" not in value
        and "bos_" not in value
    )


def _validate_actor(actor_id: str) -> None:
    if not _safe_identifier(actor_id):
        raise EvidenceStoreError("evidence_actor_invalid", 422)


def _validate_request(validate_request: Callable[[], None] | None) -> None:
    if validate_request is not None:
        validate_request()


def _finite_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


class EvidenceStore:
    """Evidence methods sharing the connection and lock owned by DemoStore."""

    _connection: sqlite3.Connection
    _lock: RLock

    def _evidence_now(self) -> float:
        """All retention decisions use the database clock, including after restart."""
        return float(
            self._connection.execute("SELECT (julianday('now')-2440587.5)*86400.0").fetchone()[
                0
            ]
        )

    @contextmanager
    def _evidence_transaction(self, *, write: bool = True) -> Iterator[None]:
        with self._lock:
            if self._connection.in_transaction:
                raise RuntimeError("evidence transactions cannot be nested")
            with self._connection:
                self._connection.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield

    def _init_evidence_schema(self) -> None:
        statements = [
            """CREATE TABLE evidence_archives (
                run_id TEXT NOT NULL REFERENCES agent_runs(id),
                attempt_count INTEGER NOT NULL CHECK(
                    typeof(attempt_count)='integer' AND attempt_count BETWEEN 1 AND 10),
                workspace_id TEXT NOT NULL,
                data_binding TEXT NOT NULL,
                status TEXT NOT NULL CHECK(status IN ('ready','failed','pruned')),
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL,
                expires_at REAL,
                retention_days INTEGER CHECK(retention_days IS NULL OR (
                    typeof(retention_days)='integer' AND retention_days BETWEEN 1 AND 365)),
                archive_sha256 TEXT CHECK(length(archive_sha256)=64),
                manifest_json TEXT,
                size_bytes INTEGER NOT NULL CHECK(typeof(size_bytes)='integer' AND size_bytes>=0),
                archive_blob BLOB,
                error_code TEXT,
                pruned_at REAL,
                PRIMARY KEY(run_id,attempt_count),
                CHECK(
                    (status='failed' AND archive_blob IS NULL AND manifest_json IS NULL
                        AND archive_sha256 IS NULL AND size_bytes=0 AND expires_at IS NULL
                        AND retention_days IS NULL AND error_code IS NOT NULL
                        AND pruned_at IS NULL)
                    OR (status IN ('ready','pruned') AND manifest_json IS NOT NULL
                        AND archive_sha256 IS NOT NULL AND size_bytes>0
                        AND expires_at IS NOT NULL AND expires_at>created_at
                        AND retention_days IS NOT NULL
                        AND error_code IS NULL AND (
                            (status='ready' AND typeof(archive_blob)='blob'
                                AND length(archive_blob)=size_bytes AND pruned_at IS NULL)
                            OR (status='pruned' AND archive_blob IS NULL
                                AND pruned_at IS NOT NULL)))
                )
            )""",
            "CREATE INDEX idx_evidence_expiry ON evidence_archives(status,expires_at)",
            """CREATE TABLE evidence_policy (
                singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                retention_days INTEGER NOT NULL CHECK(
                    typeof(retention_days)='integer' AND retention_days BETWEEN 1 AND 365),
                updated_at REAL NOT NULL,
                updated_by TEXT NOT NULL
            )""",
            """CREATE TABLE evidence_audit (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                workspace_id TEXT NOT NULL,
                data_binding TEXT NOT NULL,
                created_at REAL NOT NULL,
                action TEXT NOT NULL,
                actor_id TEXT NOT NULL,
                run_id TEXT,
                attempt_count INTEGER,
                archive_sha256 TEXT,
                outcome TEXT NOT NULL CHECK(outcome IN ('allowed','denied','error')),
                code TEXT,
                details_json TEXT NOT NULL
            )""",
            "CREATE INDEX idx_evidence_audit_scope ON evidence_audit(workspace_id,data_binding,id)",
            """CREATE TRIGGER immutable_evidence_key
                BEFORE UPDATE OF run_id,attempt_count,workspace_id,data_binding
                ON evidence_archives WHEN OLD.run_id IS NOT NEW.run_id
                    OR OLD.attempt_count IS NOT NEW.attempt_count
                    OR OLD.workspace_id IS NOT NEW.workspace_id
                    OR OLD.data_binding IS NOT NEW.data_binding
                BEGIN SELECT RAISE(ABORT,'immutable evidence binding'); END""",
            """CREATE TRIGGER immutable_evidence_archive BEFORE UPDATE ON evidence_archives
                WHEN OLD.status IN ('ready','pruned') AND NOT (
                    OLD.status='ready' AND NEW.status='pruned'
                    AND NEW.archive_blob IS NULL AND NEW.pruned_at IS NOT NULL
                    AND NEW.created_at IS OLD.created_at
                    AND NEW.expires_at IS OLD.expires_at
                    AND NEW.retention_days IS OLD.retention_days
                    AND NEW.archive_sha256 IS OLD.archive_sha256
                    AND NEW.manifest_json IS OLD.manifest_json
                    AND NEW.size_bytes IS OLD.size_bytes
                    AND NEW.error_code IS OLD.error_code)
                BEGIN SELECT RAISE(ABORT,'immutable evidence archive'); END""",
            """CREATE TRIGGER evidence_archive_transition BEFORE UPDATE OF status
                ON evidence_archives WHEN OLD.status='failed'
                    AND NEW.status NOT IN ('failed','ready')
                BEGIN SELECT RAISE(ABORT,'invalid evidence transition'); END""",
            """CREATE TRIGGER retain_evidence_tombstone BEFORE DELETE ON evidence_archives
                BEGIN SELECT RAISE(ABORT,'evidence records must be retained'); END""",
            """CREATE TRIGGER append_only_evidence_audit_update BEFORE UPDATE ON evidence_audit
                BEGIN SELECT RAISE(ABORT,'evidence audit is append-only'); END""",
            """CREATE TRIGGER append_only_evidence_audit_delete BEFORE DELETE ON evidence_audit
                BEGIN SELECT RAISE(ABORT,'evidence audit is append-only'); END""",
        ]
        with self._evidence_transaction():
            self._connection.execute(
                "CREATE TABLE IF NOT EXISTS browserops_schema_meta "
                "(name TEXT PRIMARY KEY,version INTEGER NOT NULL)"
            )
            version = self._connection.execute(
                "SELECT version FROM browserops_schema_meta WHERE name='evidence_vault'"
            ).fetchone()
            names = {
                row[0]
                for row in self._connection.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' "
                    "AND name IN ('evidence_archives','evidence_policy','evidence_audit')"
                )
            }
            if version is not None:
                triggers = {
                    row[0] for row in self._connection.execute(
                        "SELECT name FROM sqlite_master WHERE type='trigger'"
                    )
                }
                if version[0] != _SCHEMA_VERSION or names != {
                    "evidence_archives", "evidence_policy", "evidence_audit"
                } or not _REQUIRED_TRIGGERS.issubset(triggers):
                    raise RuntimeError("evidence schema is missing or unsupported")
                return
            if names:
                raise RuntimeError("evidence schema metadata is missing")
            for statement in statements:
                self._connection.execute(statement)
            self._connection.execute(
                "INSERT INTO evidence_policy VALUES(1,?,?,?)",
                (DEFAULT_RETENTION_DAYS, self._evidence_now(), "system"),
            )
            self._connection.execute(
                "INSERT INTO browserops_schema_meta(name,version) VALUES('evidence_vault',?)",
                (_SCHEMA_VERSION,),
            )

    def _evidence_scope(self, workspace_id: str, data_binding: str) -> None:
        try:
            valid_binding = (
                isinstance(data_binding, str) and str(uuid.UUID(data_binding)) == data_binding
            )
        except ValueError:
            valid_binding = False
        if (
            not isinstance(workspace_id, str)
            or not _WORKSPACE.fullmatch(workspace_id)
            or "bow_" in workspace_id
            or "bos_" in workspace_id
            or not valid_binding
        ):
            raise EvidenceStoreError("evidence_binding_mismatch", 503)
        try:
            rows = self._connection.execute(
                "SELECT singleton,workspace_id,data_binding FROM workspace_binding LIMIT 2"
            ).fetchall()
        except sqlite3.DatabaseError as exc:
            raise EvidenceStoreError("evidence_binding_mismatch", 503) from exc
        if (
            len(rows) != 1
            or rows[0]["singleton"] != 1
            or rows[0]["workspace_id"] != workspace_id
            or rows[0]["data_binding"] != data_binding
        ):
            raise EvidenceStoreError("evidence_binding_mismatch", 503)

    def _evidence_run(self, run_id: str, workspace_id: str) -> dict[str, Any]:
        if not _safe_identifier(run_id):
            raise EvidenceStoreError("evidence_run_not_found", 404)
        row = self._connection.execute(
            "SELECT * FROM agent_runs WHERE id=? AND workspace_id=?", (run_id, workspace_id)
        ).fetchone()
        if row is None:
            raise EvidenceStoreError("evidence_run_not_found", 404)
        return dict(row)

    @staticmethod
    def _evidence_terminal(run: dict[str, Any], attempt_count: int) -> None:
        if type(attempt_count) is not int or not 1 <= attempt_count <= 10:
            raise EvidenceStoreError("evidence_attempt_invalid", 422)
        if run["attempt_count"] != attempt_count:
            raise EvidenceStoreError("evidence_stale_attempt")
        if run["status"] not in _TERMINAL:
            raise EvidenceStoreError("evidence_run_not_terminal")

    @staticmethod
    def _evidence_manifest_binding(
        manifest: dict[str, Any], run: dict[str, Any], workspace_id: str, data_binding: str
    ) -> None:
        expected = {
            "schema_version": 1,
            "format": "browserops.evidence",
            "workspace_id": workspace_id,
            "data_binding": data_binding,
            "run_id": run["id"],
            "task_id": run["task_id"],
            "attempt_count": run["attempt_count"],
            "terminal_status": run["status"],
            "task_sha256": _sha_text(run["task_json"]),
            "result_sha256": _sha_text(run["result_json"]),
        }
        if (
            any(manifest.get(key) != value for key, value in expected.items())
            or type(manifest.get("attempt_count")) is not int
            or type(manifest.get("schema_version")) is not int
        ):
            raise EvidenceStoreError("evidence_snapshot_mismatch")

    def _evidence_row(self, run_id: str, attempt_count: int) -> dict[str, Any] | None:
        row = self._connection.execute(
            f"SELECT {_METADATA_COLUMNS} FROM evidence_archives "
            "WHERE run_id=? AND attempt_count=?", (_MAX_MANIFEST_BYTES, run_id, attempt_count)
        ).fetchone()
        return dict(row) if row is not None else None

    def _evidence_status(
        self, run: dict[str, Any], row: dict[str, Any] | None,
        workspace_id: str, data_binding: str, now: float,
    ) -> dict[str, Any]:
        result: dict[str, Any] = {
            "run_id": run["id"], "attempt_count": run["attempt_count"],
            "status": "pending" if run["status"] not in _TERMINAL else (
                "not_available" if run["attempt_count"] == 0 else "not_captured"
            ),
            "archive_sha256": None, "size_bytes": 0, "stored_bytes": 0,
            "created_at": None, "expires_at": None, "retention_days": None,
            "error_code": None, "evidence_kind": None, "journal_integrity": None,
            "pruned_at": None,
        }
        if row is None:
            return result
        if row["workspace_id"] != workspace_id or row["data_binding"] != data_binding:
            raise EvidenceStoreError("evidence_binding_mismatch", 503)
        if run["status"] not in _TERMINAL or row["attempt_count"] != run["attempt_count"]:
            raise EvidenceStoreError("evidence_snapshot_mismatch")
        if (
            row["status"] not in {"ready", "pruned", "failed"}
            or not _finite_number(row["created_at"])
            or not _finite_number(row["updated_at"])
        ):
            raise EvidenceStoreError("evidence_corrupt", 503)
        manifest = None
        if row["status"] in {"ready", "pruned"}:
            try:
                encoded = row["manifest_json"]
                if not isinstance(encoded, str) or len(encoded.encode()) > _MAX_MANIFEST_BYTES:
                    raise ValueError
                manifest = json.loads(encoded)
                if not isinstance(manifest, dict) or _canonical(manifest) != encoded:
                    raise ValueError
                self._evidence_manifest_binding(manifest, run, workspace_id, data_binding)
                if not isinstance(row["archive_sha256"], str) or not _DIGEST.fullmatch(
                    row["archive_sha256"]
                ):
                    raise ValueError
                if (
                    type(row["size_bytes"]) is not int
                    or not 1 <= row["size_bytes"] <= MAX_ARCHIVE_BYTES
                    or type(row["stored_bytes"]) is not int
                    or not _finite_number(row["expires_at"])
                    or row["expires_at"] <= row["created_at"]
                    or type(row["retention_days"]) is not int
                    or not 1 <= row["retention_days"] <= MAX_RETENTION_DAYS
                    or row["expires_at"] != row["created_at"] + row["retention_days"] * 86400
                    or manifest.get("evidence_kind") not in {"completed", "diagnostic"}
                    or manifest.get("journal_integrity") not in {"complete", "partial", "absent"}
                    or (row["status"] == "ready" and (
                        row["stored_bytes"] != row["size_bytes"] or row["archive_type"] != "blob"
                    ))
                    or (row["status"] == "pruned" and (
                        row["stored_bytes"] != 0 or row["archive_type"] != "null"
                        or not _finite_number(row["pruned_at"])
                        or row["pruned_at"] < row["expires_at"]
                    ))
                ):
                    raise ValueError
            except (ValueError, TypeError, RecursionError) as exc:
                raise EvidenceStoreError("evidence_corrupt", 503) from exc
        status = row["status"]
        if status == "ready" and row["expires_at"] <= now:
            status = "expired"
        for key in (
            "archive_sha256", "size_bytes", "stored_bytes", "created_at", "expires_at",
            "retention_days", "error_code", "pruned_at",
        ):
            result[key] = row[key]
        result["status"] = status
        if manifest is not None:
            result["evidence_kind"] = manifest.get("evidence_kind")
            result["journal_integrity"] = manifest.get("journal_integrity")
        return result

    def _evidence_audit(
        self, *, workspace_id: str, data_binding: str, action: str, actor_id: str,
        now: float, run_id: str | None = None, attempt_count: int | None = None,
        archive_sha256: str | None = None, outcome: str = "allowed", code: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        # Only fixed action/detail keys and validated identifiers reach this helper.
        # Original task, model, browser, path and exception text never enter this table.
        _validate_actor(actor_id)
        self._connection.execute(
            "INSERT INTO evidence_audit(workspace_id,data_binding,created_at,action,actor_id,"
            "run_id,attempt_count,archive_sha256,outcome,code,details_json) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (workspace_id, data_binding, now, action, actor_id, run_id, attempt_count,
             archive_sha256, outcome, code, _canonical(details or {})),
        )

    def _evidence_failure(
        self, run: dict[str, Any], *, workspace_id: str, data_binding: str,
        code: str, now: float,
    ) -> dict[str, Any]:
        existing = self._evidence_row(run["id"], run["attempt_count"])
        if existing is not None:
            status = self._evidence_status(run, existing, workspace_id, data_binding, now)
            if existing["status"] != "failed" or existing["error_code"] == code:
                return status
        self._connection.execute(
            "INSERT INTO evidence_archives(run_id,attempt_count,workspace_id,data_binding,"
            "status,created_at,updated_at,size_bytes,error_code) VALUES(?,?,?,?, 'failed',?,?,0,?) "
            "ON CONFLICT(run_id,attempt_count) DO UPDATE SET error_code=excluded.error_code,"
            "updated_at=excluded.updated_at WHERE evidence_archives.status='failed'",
            (run["id"], run["attempt_count"], workspace_id, data_binding, now, now, code),
        )
        self._evidence_audit(
            workspace_id=workspace_id, data_binding=data_binding, action="evidence.capture_failed",
            actor_id="system", now=now, run_id=run["id"], attempt_count=run["attempt_count"],
            outcome="error", code=code,
        )
        return self._evidence_status(
            run, self._evidence_row(run["id"], run["attempt_count"]),
            workspace_id, data_binding, now,
        )

    def put_evidence_archive(
        self, *, run_id: str, attempt_count: int, artifact_dir: str | Path,
        workspace_id: str, data_binding: str, archive: EvidenceArchive,
    ) -> dict[str, Any]:
        """Seal one current terminal attempt; an existing seal is never replaced."""
        try:
            if not isinstance(archive.content, bytes) or len(archive.content) > MAX_ARCHIVE_BYTES:
                raise EvidenceStoreError("evidence_archive_too_large", 413)
            manifest = verify_evidence_archive(archive.content, expected_sha256=archive.sha256)
            if manifest != archive.manifest:
                raise EvidenceStoreError("evidence_manifest_mismatch")
            manifest_json = _canonical(manifest)
            if len(manifest_json.encode()) > _MAX_MANIFEST_BYTES:
                raise EvidenceStoreError("evidence_manifest_too_large", 413)
        except EvidenceError as exc:
            raise EvidenceStoreError(exc.code) from exc
        failure = None
        with self._evidence_transaction():
            self._evidence_scope(workspace_id, data_binding)
            run = self._evidence_run(run_id, workspace_id)
            self._evidence_terminal(run, attempt_count)
            if not isinstance(run["artifact_dir"], str) or run["artifact_dir"] != str(artifact_dir):
                raise EvidenceStoreError("evidence_source_changed")
            self._evidence_manifest_binding(manifest, run, workspace_id, data_binding)
            now = self._evidence_now()
            previous = self._evidence_row(run_id, attempt_count)
            if previous is not None:
                status = self._evidence_status(run, previous, workspace_id, data_binding, now)
                if previous["status"] in {"ready", "pruned"}:
                    if previous["archive_sha256"] != archive.sha256:
                        raise EvidenceStoreError("evidence_already_sealed")
                    return status
            used = self._connection.execute(
                "SELECT coalesce(sum(length(archive_blob)),0) FROM evidence_archives"
            ).fetchone()[0]
            if used + len(archive.content) > EVIDENCE_QUOTA_BYTES:
                failure = EvidenceStoreError("evidence_quota_exceeded", 507)
                status = self._evidence_failure(
                    run, workspace_id=workspace_id, data_binding=data_binding,
                    code=failure.code, now=now,
                )
            else:
                days = self._connection.execute(
                    "SELECT retention_days FROM evidence_policy WHERE singleton=1"
                ).fetchone()[0]
                self._connection.execute(
                    "INSERT INTO evidence_archives(run_id,attempt_count,workspace_id,data_binding,"
                    "status,created_at,updated_at,expires_at,retention_days,archive_sha256,"
                    "manifest_json,size_bytes,archive_blob) "
                    "VALUES(?,?,?,?, 'ready',?,?,?,?,?,?,?,?) "
                    "ON CONFLICT(run_id,attempt_count) DO UPDATE SET status='ready',"
                    "created_at=excluded.created_at,updated_at=excluded.updated_at,"
                    "expires_at=excluded.expires_at,retention_days=excluded.retention_days,"
                    "archive_sha256=excluded.archive_sha256,manifest_json=excluded.manifest_json,"
                    "size_bytes=excluded.size_bytes,archive_blob=excluded.archive_blob,"
                    "error_code=NULL WHERE evidence_archives.status='failed'",
                    (run_id, attempt_count, workspace_id, data_binding, now, now,
                     now + days * 86400, days, archive.sha256, manifest_json,
                     len(archive.content), archive.content),
                )
                self._evidence_audit(
                    workspace_id=workspace_id, data_binding=data_binding, action="evidence.sealed",
                    actor_id="system", now=now, run_id=run_id, attempt_count=attempt_count,
                    archive_sha256=archive.sha256,
                    details={"size_bytes": len(archive.content), "retention_days": days},
                )
                status = self._evidence_status(
                    run, self._evidence_row(run_id, attempt_count), workspace_id, data_binding, now,
                )
        if failure is not None:
            raise failure
        return status

    def record_evidence_failure(
        self, *, run_id: str, attempt_count: int, workspace_id: str,
        data_binding: str, code: str,
    ) -> dict[str, Any]:
        if (
            not isinstance(code, str) or not _ERROR_CODE.fullmatch(code)
            or "bos_" in code or "bow_" in code
        ):
            raise EvidenceStoreError("evidence_error_code_invalid", 422)
        with self._evidence_transaction():
            self._evidence_scope(workspace_id, data_binding)
            run = self._evidence_run(run_id, workspace_id)
            self._evidence_terminal(run, attempt_count)
            return self._evidence_failure(
                run, workspace_id=workspace_id, data_binding=data_binding,
                code=code, now=self._evidence_now(),
            )

    def get_evidence_status(
        self, run_id: str, *, workspace_id: str, data_binding: str,
        validate_request: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        with self._evidence_transaction(write=False):
            _validate_request(validate_request)
            self._evidence_scope(workspace_id, data_binding)
            run = self._evidence_run(run_id, workspace_id)
            status = self._evidence_status(
                run, self._evidence_row(run_id, run["attempt_count"]),
                workspace_id, data_binding, self._evidence_now(),
            )
            _validate_request(validate_request)
            return status

    def download_evidence(
        self, run_id: str, *, workspace_id: str, data_binding: str, actor_id: str,
        validate_request: Callable[[], None] | None = None,
    ) -> tuple[dict[str, Any], bytes]:
        """Materialize validated bytes only after a durable download receipt commits.

        Expected unavailable/corrupt outcomes also commit a denied receipt. An
        audit write or final authorization failure rolls back the whole attempt
        and no payload is returned to the caller.
        """
        _validate_actor(actor_id)
        failure: EvidenceStoreError | None = None
        content = b""
        metadata: dict[str, Any] = {}
        with self._evidence_transaction():
            _validate_request(validate_request)
            self._evidence_scope(workspace_id, data_binding)
            run = self._evidence_run(run_id, workspace_id)
            row = self._evidence_row(run_id, run["attempt_count"])
            now = self._evidence_now()
            try:
                metadata = self._evidence_status(run, row, workspace_id, data_binding, now)
                status = metadata["status"]
                if status in {"expired", "pruned"}:
                    raise EvidenceStoreError(f"evidence_{status}", 410)
                if status != "ready":
                    raise EvidenceStoreError("evidence_not_available", 409)
                # Keep a second SQL budget gate at the actual materialization
                # boundary even though metadata was checked in this transaction.
                blob_row = self._connection.execute(
                    "SELECT archive_blob FROM evidence_archives WHERE run_id=? AND attempt_count=? "
                    "AND typeof(archive_blob)='blob' AND length(archive_blob) BETWEEN 1 AND ? "
                    "AND length(archive_blob)=?",
                    (run_id, run["attempt_count"], MAX_ARCHIVE_BYTES, metadata["size_bytes"]),
                ).fetchone()
                if blob_row is None:
                    raise EvidenceStoreError("evidence_corrupt", 503)
                raw = blob_row[0]
                if not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_ARCHIVE_BYTES:
                    raise EvidenceStoreError("evidence_corrupt", 503)
                manifest = verify_evidence_archive(raw, expected_sha256=metadata["archive_sha256"])
                assert row is not None
                if _canonical(manifest) != row["manifest_json"] or len(raw) != row["size_bytes"]:
                    raise EvidenceStoreError("evidence_corrupt", 503)
                self._evidence_manifest_binding(manifest, run, workspace_id, data_binding)
                # A full integrity check is bounded but may cross the expiry instant.
                now = self._evidence_now()
                if row["expires_at"] <= now:
                    raise EvidenceStoreError("evidence_expired", 410)
                content = raw
            except EvidenceError:
                failure = EvidenceStoreError("evidence_corrupt", 503)
            except EvidenceStoreError as exc:
                failure = exc
            self._evidence_audit(
                workspace_id=workspace_id, data_binding=data_binding, action="evidence.download",
                actor_id=actor_id, now=now, run_id=run_id, attempt_count=run["attempt_count"],
                archive_sha256=metadata.get("archive_sha256"),
                outcome="denied" if failure is not None else "allowed",
                code=failure.code if failure is not None else None,
            )
            _validate_request(validate_request)
        if failure is not None:
            raise failure
        return metadata, content

    def _evidence_policy(self, workspace_id: str, data_binding: str) -> dict[str, Any]:
        row = self._connection.execute(
            "SELECT retention_days,updated_at,updated_by FROM evidence_policy WHERE singleton=1"
        ).fetchone()
        if row is None:
            raise EvidenceStoreError("evidence_policy_unavailable", 503)
        totals = self._connection.execute(
            "SELECT count(*) AS archive_count,"
            "coalesce(sum(archive_blob IS NOT NULL),0) AS retained_archive_count,"
            "coalesce(sum(length(archive_blob)),0) AS stored_bytes FROM evidence_archives"
        ).fetchone()
        return {
            "workspace_id": workspace_id, "data_binding": data_binding,
            **dict(row), **dict(totals), "quota_bytes": EVIDENCE_QUOTA_BYTES,
            "max_archive_bytes": MAX_ARCHIVE_BYTES, "retention_applies_to": "future_archives",
        }

    def evidence_policy(
        self, *, workspace_id: str, data_binding: str,
        validate_request: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        with self._evidence_transaction(write=False):
            _validate_request(validate_request)
            self._evidence_scope(workspace_id, data_binding)
            result = self._evidence_policy(workspace_id, data_binding)
            _validate_request(validate_request)
            return result

    def set_evidence_policy(
        self, *, workspace_id: str, data_binding: str, retention_days: int,
        actor_id: str, validate_request: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        _validate_actor(actor_id)
        if type(retention_days) is not int or not 1 <= retention_days <= MAX_RETENTION_DAYS:
            raise EvidenceStoreError("evidence_retention_invalid", 422)
        with self._evidence_transaction():
            _validate_request(validate_request)
            self._evidence_scope(workspace_id, data_binding)
            previous = self._evidence_policy(workspace_id, data_binding)
            now = self._evidence_now()
            self._connection.execute(
                "UPDATE evidence_policy SET retention_days=?,updated_at=?,updated_by=? "
                "WHERE singleton=1", (retention_days, now, actor_id),
            )
            self._evidence_audit(
                workspace_id=workspace_id, data_binding=data_binding, action="evidence.policy",
                actor_id=actor_id, now=now,
                details={
                    "previous_days": previous["retention_days"], "retention_days": retention_days,
                },
            )
            result = self._evidence_policy(workspace_id, data_binding)
            _validate_request(validate_request)
            return result

    def prune_evidence(
        self, *, workspace_id: str, data_binding: str, actor_id: str,
        dry_run: bool = True, limit: int = MAX_PRUNE_BATCH,
        validate_request: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        _validate_actor(actor_id)
        if type(dry_run) is not bool or type(limit) is not int or not 1 <= limit <= MAX_PRUNE_BATCH:
            raise EvidenceStoreError("evidence_prune_request_invalid", 422)
        with self._evidence_transaction():
            _validate_request(validate_request)
            self._evidence_scope(workspace_id, data_binding)
            now = self._evidence_now()
            rows = self._connection.execute(
                f"SELECT {_METADATA_COLUMNS} FROM evidence_archives "
                "WHERE workspace_id=? AND data_binding=? AND status='ready' AND expires_at<=? "
                "ORDER BY expires_at,run_id,attempt_count LIMIT ?",
                (_MAX_MANIFEST_BYTES, workspace_id, data_binding, now, limit + 1),
            ).fetchall()
            candidates = [
                self._evidence_status(
                    self._evidence_run(row["run_id"], workspace_id), dict(row),
                    workspace_id, data_binding, now,
                ) for row in rows[:limit]
            ]
            size = sum(item["stored_bytes"] for item in candidates)
            if not dry_run:
                for item in candidates:
                    self._connection.execute(
                        "UPDATE evidence_archives SET status='pruned',archive_blob=NULL,"
                        "pruned_at=?,updated_at=? WHERE run_id=? AND attempt_count=? "
                        "AND status='ready' AND expires_at<=?",
                        (now, now, item["run_id"], item["attempt_count"], now),
                    )
                    self._evidence_audit(
                        workspace_id=workspace_id, data_binding=data_binding,
                        action="evidence.pruned", actor_id=actor_id, now=now,
                        run_id=item["run_id"], attempt_count=item["attempt_count"],
                        archive_sha256=item["archive_sha256"],
                        details={"freed_bytes": item["stored_bytes"]},
                    )
            result = {
                "dry_run": dry_run, "candidates": candidates, "count": len(candidates),
                "bytes_to_free": size, "freed_bytes": 0 if dry_run else size,
                "has_more": len(rows) > limit,
            }
            self._evidence_audit(
                workspace_id=workspace_id, data_binding=data_binding,
                action="evidence.prune_preview" if dry_run else "evidence.prune",
                actor_id=actor_id, now=now,
                details={key: value for key, value in result.items() if key != "candidates"},
            )
            _validate_request(validate_request)
            return result

    def export_evidence_audit(
        self, *, workspace_id: str, data_binding: str, actor_id: str,
        after_id: int = 0, through_id: int | None = None, limit: int = MAX_AUDIT_PAGE,
        validate_request: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        _validate_actor(actor_id)
        if (
            type(after_id) is not int or not 0 <= after_id <= _MAX_SQLITE_ID
            or type(limit) is not int or not 1 <= limit <= MAX_AUDIT_PAGE
            or (through_id is not None and (
                type(through_id) is not int or not after_id <= through_id <= _MAX_SQLITE_ID
            ))
        ):
            raise EvidenceStoreError("evidence_audit_cursor_invalid", 422)
        with self._evidence_transaction():
            _validate_request(validate_request)
            self._evidence_scope(workspace_id, data_binding)
            highest = self._connection.execute(
                "SELECT coalesce(max(id),0) FROM evidence_audit "
                "WHERE workspace_id=? AND data_binding=?", (workspace_id, data_binding),
            ).fetchone()[0]
            ceiling = highest if through_id is None else min(through_id, highest)
            rows = self._connection.execute(
                "SELECT id,workspace_id,data_binding,created_at,action,actor_id,run_id,"
                "attempt_count,archive_sha256,outcome,code,"
                "CASE WHEN typeof(details_json)='text' "
                "AND length(CAST(details_json AS BLOB))<=? THEN details_json END AS details_json "
                "FROM evidence_audit WHERE workspace_id=? AND data_binding=? "
                "AND id>? AND id<=? ORDER BY id LIMIT ?",
                (_MAX_AUDIT_DETAIL_BYTES, workspace_id, data_binding, after_id, ceiling, limit + 1),
            ).fetchall()
            items = []
            for row in rows[:limit]:
                item = dict(row)
                try:
                    details = item.pop("details_json")
                    if (
                        not isinstance(details, str)
                        or len(details.encode()) > _MAX_AUDIT_DETAIL_BYTES
                    ):
                        raise ValueError
                    item["details"] = json.loads(details)
                    if (
                        not isinstance(item["details"], dict)
                        or _canonical(item["details"]) != details
                    ):
                        raise ValueError
                except (ValueError, TypeError, RecursionError) as exc:
                    raise EvidenceStoreError("evidence_audit_corrupt", 503) from exc
                items.append(item)
            now = self._evidence_now()
            result = {
                "format": "browserops.evidence-audit", "schema_version": 1,
                "workspace_id": workspace_id, "data_binding": data_binding,
                "generated_at": now, "after_id": after_id, "through_id": ceiling,
                "next_after_id": items[-1]["id"] if items else after_id,
                "has_more": len(rows) > limit, "items": items, "count": len(items),
            }
            self._evidence_audit(
                workspace_id=workspace_id, data_binding=data_binding,
                action="evidence.audit_export",
                actor_id=actor_id, now=now,
                details={"after_id": after_id, "through_id": ceiling, "count": len(items)},
            )
            _validate_request(validate_request)
            return result
