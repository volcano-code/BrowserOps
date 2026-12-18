"""Private offline deployment snapshots and atomic restore on a Linux host.

This is a bounded directory format, not a public evidence export. It contains
password hashes and customer data and must remain private. SQLite's backup API
includes committed WAL state; the deployment-wide maintenance lease makes the
identity/workspace snapshots consistent with all participating runtimes stopped.
"""

from __future__ import annotations

import ctypes
import errno
import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import tempfile
import time
import uuid
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .maintenance import (
    INCOMPLETE_NAME,
    MaintenanceLease,
    absolute_path,
    open_directory,
)

MAX_WORKSPACES = 128
MAX_DATABASE_BYTES = 1024 * 1024 * 1024
MAX_TOTAL_BYTES = 8 * MAX_DATABASE_BYTES
MAX_MANIFEST_BYTES = 256 * 1024
DATABASE_TIMEOUT_SECONDS = 60
_CHUNK_BYTES = 1024 * 1024
_FORMAT = "browserops.deployment-backup"
_WORKSPACE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")
_MANIFEST_KEYS = {
    "format",
    "schema_version",
    "created_at",
    "consistency",
    "raw_captures_included",
    "files",
    "workspaces",
}


class BackupError(ValueError):
    """Stable host-CLI failure without private paths or raw SQLite details."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def _canonical(value: Any) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def _directory(path: Path) -> Path:
    path = absolute_path(path)
    try:
        descriptor = open_directory(path)
        os.close(descriptor)
    except OSError as exc:
        raise BackupError("backup_path_invalid") from exc
    return path


def _destination(path: Path, source: Path) -> Path:
    path = absolute_path(path)
    _directory(path.parent)
    if path.is_relative_to(source) or source.is_relative_to(path):
        raise BackupError("backup_path_invalid")
    try:
        path.lstat()
    except FileNotFoundError:
        return path
    raise BackupError("backup_destination_exists")


def _signature(info: os.stat_result) -> tuple[int, ...]:
    return (
        info.st_dev,
        info.st_ino,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
        info.st_nlink,
    )


@contextmanager
def _regular(path: Path, limit: int = MAX_DATABASE_BYTES) -> Iterator[tuple[int, os.stat_result]]:
    parent = open_directory(path.parent)
    descriptor = -1
    try:
        descriptor = os.open(
            path.name,
            os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
            dir_fd=parent,
        )
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise BackupError("backup_file_invalid")
        if info.st_size > limit:
            raise BackupError("backup_limits_exceeded")
        yield descriptor, info
        if _signature(os.fstat(descriptor)) != _signature(info):
            raise BackupError("backup_source_changed")
        current = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
        if _signature(current) != _signature(info):
            raise BackupError("backup_source_changed")
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        os.close(parent)


def _file_record(path: Path, relative: str) -> dict[str, Any]:
    digest = hashlib.sha256()
    total = 0
    with _regular(path) as (descriptor, info):
        while chunk := os.read(descriptor, _CHUNK_BYTES):
            total += len(chunk)
            if total > MAX_DATABASE_BYTES:
                raise BackupError("backup_limits_exceeded")
            digest.update(chunk)
        if total != info.st_size:
            raise BackupError("backup_source_changed")
    return {"path": relative, "size_bytes": total, "sha256": digest.hexdigest()}


@contextmanager
def _readonly(path: Path, *, snapshot: bool = True) -> Iterator[sqlite3.Connection]:
    # Validate every directory component and the leaf before SQLite opens it.
    with _regular(path) as (descriptor, _info):
        if os.read(descriptor, 16) != b"SQLite format 3\x00":
            raise BackupError("backup_database_invalid")
        suffix = "?mode=ro&immutable=1" if snapshot else "?mode=ro"
        with closing(sqlite3.connect(path.as_uri() + suffix, uri=True, timeout=1)) as database:
            database.execute("PRAGMA trusted_schema=OFF")
            deadline = time.monotonic() + DATABASE_TIMEOUT_SECONDS
            database.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
            yield database


def _integrity(database: sqlite3.Connection) -> None:
    rows = database.execute("PRAGMA integrity_check(1)").fetchmany(2)
    if rows != [("ok",)] or database.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise BackupError("backup_database_invalid")


def _identity_catalog(path: Path) -> list[str]:
    with _readonly(path) as database:
        _integrity(database)
        required = {"operation_authority": 1, "service_capabilities": 1}
        versions = dict(database.execute("SELECT name,version FROM identity_schema_meta"))
        if any(versions.get(name) != version for name, version in required.items()):
            raise BackupError("backup_schema_unsupported")
        for table in ("users", "memberships", "sessions", "service_tokens", "security_audit"):
            if (
                database.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
                ).fetchone()
                is None
            ):
                raise BackupError("backup_database_invalid")
        rows = database.execute("SELECT id FROM workspaces ORDER BY id").fetchmany(
            MAX_WORKSPACES + 1
        )
        if len(rows) > MAX_WORKSPACES:
            raise BackupError("backup_limits_exceeded")
        ids = [row[0] for row in rows]
        if any(not isinstance(value, str) or not _WORKSPACE.fullmatch(value) for value in ids):
            raise BackupError("backup_binding_invalid")
        return ids


def _workspace_details(path: Path, workspace_id: str) -> dict[str, Any]:
    with _readonly(path) as database:
        _integrity(database)
        rows = database.execute(
            "SELECT singleton,workspace_id,data_binding FROM workspace_binding LIMIT 2"
        ).fetchall()
        if len(rows) != 1 or rows[0][:2] != (1, workspace_id):
            raise BackupError("backup_binding_invalid")
        binding = rows[0][2]
        try:
            valid_binding = isinstance(binding, str) and str(uuid.UUID(binding)) == binding
        except ValueError:
            valid_binding = False
        if not valid_binding:
            raise BackupError("backup_binding_invalid")
        required = {"approved_operations": 1, "evidence_vault": 1}
        versions = dict(database.execute("SELECT name,version FROM browserops_schema_meta"))
        # Queue v3 restores migrate existing reads to the API path on first open.
        if versions.get("agent_queue") not in {3, 4}:
            raise BackupError("backup_schema_unsupported")
        if any(versions.get(name) != version for name, version in required.items()):
            raise BackupError("backup_schema_unsupported")
        if "runtime_monitoring" in versions and versions["runtime_monitoring"] != 1:
            raise BackupError("backup_schema_unsupported")
        pending = database.execute(
            "SELECT count(*) FROM agent_runs WHERE status IN ('queued','running')"
        ).fetchone()[0]
        unarchived = database.execute(
            "SELECT count(*) FROM agent_runs AS r WHERE r.attempt_count>0 "
            "AND r.status IN ('verified','completed_unverified','failed','cancelled') "
            "AND NOT EXISTS (SELECT 1 FROM evidence_archives AS e WHERE e.run_id=r.id "
            "AND e.attempt_count=r.attempt_count AND e.status IN ('ready','pruned'))"
        ).fetchone()[0]
        bad_binding = database.execute(
            "SELECT 1 FROM evidence_archives WHERE workspace_id IS NOT ? "
            "OR data_binding IS NOT ? LIMIT 1",
            (workspace_id, binding),
        ).fetchone()
        if bad_binding is not None:
            raise BackupError("backup_binding_invalid")
        return {
            "id": workspace_id,
            "data_binding": binding,
            "pending_runs": pending,
            "unarchived_terminal_attempts": unarchived,
        }


def _databases(root: Path, workspaces: list[dict[str, str]]) -> dict[str, int]:
    expected = [item["id"] for item in workspaces]
    if _identity_catalog(root / "identity.sqlite3") != expected:
        raise BackupError("backup_binding_invalid")
    totals = {"pending_runs": 0, "unarchived_terminal_attempts": 0}
    for item in workspaces:
        detail = _workspace_details(root / "workspaces" / item["id"] / "data.sqlite3", item["id"])
        if detail["data_binding"] != item["data_binding"]:
            raise BackupError("backup_binding_invalid")
        for key in totals:
            totals[key] += detail[key]
    return totals


def _source_catalog(root: Path, ids: list[str]) -> None:
    """Do not silently omit an orphan left by interrupted workspace provisioning."""
    path = root / "workspaces"
    if not path.exists() and not path.is_symlink() and not ids:
        return
    _directory(path)
    seen: set[str] = set()
    with os.scandir(path) as entries:
        for entry in entries:
            if entry.name not in ids or not entry.is_dir(follow_symlinks=False):
                raise BackupError("backup_catalog_mismatch")
            seen.add(entry.name)
            if len(seen) > MAX_WORKSPACES:
                raise BackupError("backup_limits_exceeded")
    if seen != set(ids):
        raise BackupError("backup_catalog_mismatch")


def _snapshot(source: Path, destination: Path) -> None:
    parent = open_directory(destination.parent, create=True)
    os.close(parent)
    descriptor = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC, 0o600)
    os.close(descriptor)
    with _readonly(source, snapshot=False) as origin, closing(sqlite3.connect(destination)) as copy:
        deadline = time.monotonic() + DATABASE_TIMEOUT_SECONDS
        page_size = origin.execute("PRAGMA page_size").fetchone()[0]

        def progress(_status: int, _remaining: int, total: int) -> None:
            if total * page_size > MAX_DATABASE_BYTES:
                raise BackupError("backup_limits_exceeded")
            if time.monotonic() >= deadline:
                raise BackupError("backup_database_timeout")

        origin.backup(copy, pages=256, progress=progress, sleep=0.01)
        copy.execute("PRAGMA journal_mode=DELETE")
        copy.execute("PRAGMA synchronous=FULL")
    with _regular(destination) as (descriptor, _info):
        os.fsync(descriptor)


def _json_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise BackupError("backup_manifest_invalid")
        result[key] = value
    return result


def _manifest(root: Path, expected_sha256: str | None) -> tuple[dict[str, Any], str]:
    with _regular(root / "manifest.json", MAX_MANIFEST_BYTES) as (descriptor, info):
        content = os.read(descriptor, MAX_MANIFEST_BYTES + 1)
        if len(content) != info.st_size or len(content) > MAX_MANIFEST_BYTES:
            raise BackupError("backup_manifest_invalid")
    digest = hashlib.sha256(content).hexdigest()
    if expected_sha256 is not None and (
        not _DIGEST.fullmatch(expected_sha256) or digest != expected_sha256
    ):
        raise BackupError("backup_integrity_mismatch")
    try:
        manifest = json.loads(content, object_pairs_hook=_json_pairs)
        if (
            not isinstance(manifest, dict)
            or set(manifest) != _MANIFEST_KEYS
            or content != _canonical(manifest)
            or manifest["format"] != _FORMAT
            or type(manifest["schema_version"]) is not int
            or manifest["schema_version"] != 1
            or manifest["consistency"] != "quiescent_supported_runtimes"
            or manifest["raw_captures_included"] is not False
        ):
            raise BackupError("backup_manifest_invalid")
        created = datetime.fromisoformat(manifest["created_at"])
        if created.tzinfo != UTC:
            raise BackupError("backup_manifest_invalid")
        workspaces = manifest["workspaces"]
        if not isinstance(workspaces, list) or len(workspaces) > MAX_WORKSPACES:
            raise BackupError("backup_manifest_invalid")
        ids: list[str] = []
        bindings: list[str] = []
        for item in workspaces:
            if not isinstance(item, dict) or set(item) != {"id", "data_binding"}:
                raise BackupError("backup_manifest_invalid")
            if not isinstance(item["id"], str) or not _WORKSPACE.fullmatch(item["id"]):
                raise BackupError("backup_manifest_invalid")
            if (
                not isinstance(item["data_binding"], str)
                or str(uuid.UUID(item["data_binding"])) != item["data_binding"]
            ):
                raise BackupError("backup_manifest_invalid")
            ids.append(item["id"])
            bindings.append(item["data_binding"])
        if ids != sorted(set(ids)) or len(set(bindings)) != len(bindings):
            raise BackupError("backup_manifest_invalid")
        files = manifest["files"]
        if not isinstance(files, list) or len(files) != len(ids) + 1:
            raise BackupError("backup_manifest_invalid")
        paths = ["identity.sqlite3", *[f"workspaces/{item}/data.sqlite3" for item in ids]]
        total = 0
        for entry, path in zip(files, paths, strict=True):
            if (
                not isinstance(entry, dict)
                or set(entry) != {"path", "size_bytes", "sha256"}
                or entry["path"] != path
                or type(entry["size_bytes"]) is not int
                or not 0 < entry["size_bytes"] <= MAX_DATABASE_BYTES
                or not isinstance(entry["sha256"], str)
                or not _DIGEST.fullmatch(entry["sha256"])
            ):
                raise BackupError("backup_manifest_invalid")
            total += entry["size_bytes"]
        if total > MAX_TOTAL_BYTES:
            raise BackupError("backup_limits_exceeded")
    except (ValueError, TypeError, KeyError, OverflowError) as exc:
        if isinstance(exc, BackupError):
            raise
        raise BackupError("backup_manifest_invalid") from exc
    return manifest, digest


def _inventory(root: Path, manifest: dict[str, Any]) -> None:
    expected_files = {"manifest.json", *[entry["path"] for entry in manifest["files"]]}
    expected_dirs: set[str] = set()
    for relative in expected_files:
        expected_dirs.update(str(parent) for parent in Path(relative).parents if str(parent) != ".")
    seen: set[str] = set()
    stack = [root]
    count = 0
    while stack:
        directory = stack.pop()
        with os.scandir(directory) as entries:
            for entry in entries:
                count += 1
                if count > 3 * MAX_WORKSPACES + 4:
                    raise BackupError("backup_limits_exceeded")
                relative = str(Path(entry.path).relative_to(root))
                if entry.is_dir(follow_symlinks=False):
                    if relative not in expected_dirs:
                        raise BackupError("backup_inventory_invalid")
                    _directory(Path(entry.path))
                    stack.append(Path(entry.path))
                elif entry.is_file(follow_symlinks=False) and relative in expected_files:
                    seen.add(relative)
                else:
                    raise BackupError("backup_inventory_invalid")
    if seen != expected_files:
        raise BackupError("backup_inventory_invalid")


def _summary(manifest: dict[str, Any], digest: str, recovery: dict[str, int]) -> dict[str, Any]:
    return {
        "status": "passed",
        "manifest_sha256": digest,
        "database_count": len(manifest["files"]),
        "workspace_count": len(manifest["workspaces"]),
        "total_database_bytes": sum(item["size_bytes"] for item in manifest["files"]),
        "raw_captures_included": False,
        **recovery,
    }


def verify_backup(root: Path, *, expected_sha256: str | None = None) -> dict[str, Any]:
    """Check a private snapshot's exact inventory, hashes, SQL integrity and bindings."""
    root = _directory(root)
    manifest, digest = _manifest(root, expected_sha256)
    _inventory(root, manifest)
    for entry in manifest["files"]:
        if _file_record(root / entry["path"], entry["path"]) != entry:
            raise BackupError("backup_integrity_mismatch")
    return {
        "operation": "verify",
        **_summary(manifest, digest, _databases(root, manifest["workspaces"])),
    }


def _write_private(path: Path, content: bytes) -> None:
    with os.fdopen(
        os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC, 0o600), "wb"
    ) as output:
        output.write(content)
        output.flush()
        os.fsync(output.fileno())


def _fsync_directories(root: Path) -> None:
    for directory, _subdirs, _files in os.walk(root, topdown=False, followlinks=False):
        descriptor = open_directory(Path(directory))
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


def _publish(stage: Path, destination: Path) -> None:
    """Linux no-replace rename: never overwrite even a concurrently created empty dir."""
    parent = open_directory(destination.parent)
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        rename = getattr(libc, "renameat2", None)
        if rename is None:
            raise BackupError("backup_publish_unavailable")
        rename.argtypes = [
            ctypes.c_int,
            ctypes.c_char_p,
            ctypes.c_int,
            ctypes.c_char_p,
            ctypes.c_uint,
        ]
        rename.restype = ctypes.c_int
        if rename(parent, os.fsencode(stage.name), parent, os.fsencode(destination.name), 1) != 0:
            result = ctypes.get_errno()
            if result in {errno.EEXIST, errno.ENOTEMPTY}:
                raise BackupError("backup_destination_exists")
            raise BackupError("backup_publish_unavailable")
        os.fsync(parent)
    finally:
        os.close(parent)


def create_backup(data_dir: Path, output: Path) -> dict[str, Any]:
    """Copy all cataloged SQLite databases while no supported runtime is active."""
    data_dir = _directory(data_dir)
    output = _destination(output, data_dir)
    stage: Path | None = None
    with MaintenanceLease(data_dir, exclusive=True, create=False):
        try:
            stage = Path(tempfile.mkdtemp(prefix=".browserops-backup-", dir=output.parent))
            _snapshot(data_dir / "identity.sqlite3", stage / "identity.sqlite3")
            ids = _identity_catalog(stage / "identity.sqlite3")
            _source_catalog(data_dir, ids)
            files = [_file_record(stage / "identity.sqlite3", "identity.sqlite3")]
            workspaces: list[dict[str, str]] = []
            total = files[0]["size_bytes"]
            for workspace_id in ids:
                relative = f"workspaces/{workspace_id}/data.sqlite3"
                _snapshot(data_dir / relative, stage / relative)
                detail = _workspace_details(stage / relative, workspace_id)
                workspaces.append({"id": workspace_id, "data_binding": detail["data_binding"]})
                entry = _file_record(stage / relative, relative)
                files.append(entry)
                total += entry["size_bytes"]
                if total > MAX_TOTAL_BYTES:
                    raise BackupError("backup_limits_exceeded")
            manifest = {
                "format": _FORMAT,
                "schema_version": 1,
                "created_at": datetime.now(UTC).isoformat(),
                "consistency": "quiescent_supported_runtimes",
                "raw_captures_included": False,
                "files": files,
                "workspaces": workspaces,
            }
            content = _canonical(manifest)
            if len(content) > MAX_MANIFEST_BYTES:
                raise BackupError("backup_limits_exceeded")
            _write_private(stage / "manifest.json", content)
            summary = verify_backup(stage)
            _fsync_directories(stage)
            _publish(stage, output)
            stage = None
            return {**summary, "operation": "backup"}
        finally:
            if stage is not None:
                shutil.rmtree(stage, ignore_errors=True)


def _copy_checked(source: Path, destination: Path, entry: dict[str, Any]) -> None:
    parent = open_directory(destination.parent, create=True)
    os.close(parent)
    digest = hashlib.sha256()
    total = 0
    with (
        _regular(source) as (descriptor, info),
        os.fdopen(
            os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC, 0o600), "wb"
        ) as output,
    ):
        if info.st_size != entry["size_bytes"]:
            raise BackupError("backup_integrity_mismatch")
        while chunk := os.read(descriptor, _CHUNK_BYTES):
            total += len(chunk)
            if total > entry["size_bytes"]:
                raise BackupError("backup_source_changed")
            digest.update(chunk)
            output.write(chunk)
        if total != entry["size_bytes"] or digest.hexdigest() != entry["sha256"]:
            raise BackupError("backup_integrity_mismatch")
        output.flush()
        os.fsync(output.fileno())


def _reset_authority(root: Path, workspaces: list[dict[str, str]]) -> dict[str, int]:
    result = {"revoked_sessions": 0, "revoked_service_tokens": 0, "reset_worker_registrations": 0}
    with closing(sqlite3.connect(root / "identity.sqlite3")) as database, database:
        # Clearing ephemeral authority must not invoke user-added SQL triggers.
        # This setting applies only to this private restore connection.
        database.setconfig(sqlite3.SQLITE_DBCONFIG_ENABLE_TRIGGER, False)
        database.execute("PRAGMA trusted_schema=OFF")
        database.execute("PRAGMA synchronous=FULL")
        database.execute("BEGIN IMMEDIATE")
        result["revoked_sessions"] = database.execute("DELETE FROM sessions").rowcount
        result["revoked_service_tokens"] = database.execute("DELETE FROM service_tokens").rowcount
    for item in workspaces:
        with closing(sqlite3.connect(root / "workspaces" / item["id"] / "data.sqlite3")) as db, db:
            db.setconfig(sqlite3.SQLITE_DBCONFIG_ENABLE_TRIGGER, False)
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA synchronous=FULL")
            if (
                db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='runtime_workers'"
                ).fetchone()
                is not None
            ):
                db.execute("BEGIN IMMEDIATE")
                result["reset_worker_registrations"] += db.execute(
                    "DELETE FROM runtime_workers"
                ).rowcount
    return result


def restore_backup(
    root: Path, data_dir: Path, *, expected_sha256: str | None = None
) -> dict[str, Any]:
    """Validate, stage and atomically publish a fresh deployment with no live sessions."""
    root = _directory(root)
    data_dir = _destination(data_dir, root)
    summary = verify_backup(root, expected_sha256=expected_sha256)
    manifest, digest = _manifest(root, summary["manifest_sha256"])
    stage: Path | None = Path(tempfile.mkdtemp(prefix=".browserops-restore-", dir=data_dir.parent))
    try:
        with MaintenanceLease(stage, exclusive=True, create=False):
            _write_private(stage / INCOMPLETE_NAME, b"incomplete\n")
            for entry in manifest["files"]:
                _copy_checked(root / entry["path"], stage / entry["path"], entry)
            _databases(stage, manifest["workspaces"])
            resets = _reset_authority(stage, manifest["workspaces"])
            recovery = _databases(stage, manifest["workspaces"])
            (stage / "workspaces").mkdir(mode=0o700, exist_ok=True)
            for item in manifest["workspaces"]:
                (stage / "workspaces" / item["id"] / "artifacts").mkdir(mode=0o700)
            report = {"operation": "restore", **_summary(manifest, digest, recovery), **resets}
            _write_private(stage / "restore-report.json", _canonical(report))
            for entry in manifest["files"]:
                with _regular(stage / entry["path"]) as (descriptor, _info):
                    os.fsync(descriptor)
            (stage / INCOMPLETE_NAME).unlink()
            _fsync_directories(stage)
            _publish(stage, data_dir)
            stage = None
        return report
    finally:
        if stage is not None:
            shutil.rmtree(stage, ignore_errors=True)
