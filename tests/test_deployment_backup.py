"""Offline whole-deployment restore, private output, corruption and publish races."""

from __future__ import annotations

import hashlib
import json
import os
import select
import shutil
import sqlite3
import stat
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from browserops_core.evidence import verify_evidence_archive
from browserops_demo import backup, backup_cli
from browserops_demo.backup import BackupError, create_backup, restore_backup, verify_backup
from browserops_demo.evidence_lifecycle import reconcile_terminal_evidence
from browserops_demo.identity import IdentityStore
from browserops_demo.maintenance import INCOMPLETE_NAME, MaintenanceError
from browserops_demo.security import SecurityConfig
from browserops_demo.workspaces import WorkspaceRegistry

PASSWORD = "deployment-restore-password-42"


def _enqueue(context, actor, run_id):
    task = {
        "task_id": "TASK-" + run_id,
        "instruction": "Read CUST-0005.",
        "goal": {"kind": "customer_lookup", "customer_id": "CUST-0005"},
    }
    context.store.create_agent_run(
        run_id,
        task["task_id"],
        json.dumps(task),
        "fixture",
        "key-" + run_id,
        submitted_by=actor["id"],
        workspace_id=context.id,
    )
    run = context.store.claim_next_agent_run(run_id, worker_id="backup-test", lease_seconds=3600)
    assert run is not None
    return run


@pytest.fixture
def deployment(tmp_path: Path) -> dict[str, Any]:
    root = tmp_path / "original"
    config = SecurityConfig(data_dir=root)
    identity = IdentityStore(config.identity_path)
    registry = WorkspaceRegistry(config, identity)
    alpha = registry.provision("alpha", "Private Alpha")
    beta = registry.provision("beta", "Private Beta")
    actor = identity.create_user("administrator", PASSWORD)
    identity.set_membership(actor["id"], "alpha", "admin")
    identity.set_membership(actor["id"], "beta", "admin")
    session = identity.login("administrator", PASSWORD)
    run = _enqueue(alpha, actor, "RUN-SEALED")
    directory = alpha.artifact_root / run["id"] / "attempt-001"
    directory.mkdir(parents=True)
    assert alpha.store.set_agent_run_artifact_dir(
        run["id"],
        str(directory),
        worker_id=run["worker_id"],
        lease_token=run["lease_token"],
    )
    assert alpha.store.finish_agent_run(
        run["id"],
        "failed",
        None,
        "fixture_interrupted",
        worker_id=run["worker_id"],
        lease_token=run["lease_token"],
    )
    assert reconcile_terminal_evidence(alpha, run["id"])["status"] == "ready"
    metadata, content = alpha.store.download_evidence(
        run["id"],
        workspace_id=alpha.id,
        data_binding=alpha.data_binding,
        actor_id=actor["id"],
    )
    pending = _enqueue(beta, actor, "RUN-PENDING")
    capability = identity.issue_service_token("beta", actor["id"], context=beta, run=pending)
    alpha.store.register_worker_presence(
        instance_id="1234567890abcdef1234567890abcdef",
        worker_id="snapshot-worker",
        workspace_id=alpha.id,
        data_binding=alpha.data_binding,
        ttl_seconds=15,
    )
    (directory / "unexported-private-note.txt").write_text("source captures are excluded")
    saved = {
        "root": root,
        "config": config,
        "user": actor,
        "session": session.token,
        "capability": capability,
        "archive": content,
        "archive_metadata": metadata,
        "alpha_binding": alpha.data_binding,
        "beta_binding": beta.data_binding,
        "alpha_run": alpha.store.get_agent_run(run["id"]),
        "beta_run": beta.store.get_agent_run(pending["id"]),
        "customers": alpha.store.list_customers(),
    }
    registry.close()
    identity.close()
    return saved


def _prepare(deployment, tmp_path):
    output = tmp_path / "private-backup"
    summary = create_backup(deployment["root"], output)
    return output, summary


def test_backup_destroy_original_restore_preserves_business_and_sealed_evidence(
    deployment: dict, tmp_path: Path
) -> None:
    output, saved = _prepare(deployment, tmp_path)
    assert saved["status"] == "passed"
    assert saved["database_count"] == 3 and saved["workspace_count"] == 2
    assert saved["pending_runs"] == 1 and saved["unarchived_terminal_attempts"] == 0
    assert saved["raw_captures_included"] is False
    verified = verify_backup(output, expected_sha256=saved["manifest_sha256"])
    assert verified == {**saved, "operation": "verify"}
    for path in [output, *output.rglob("*")]:
        assert stat.S_IMODE(path.stat().st_mode) == (0o700 if path.is_dir() else 0o600)
    assert sorted(
        str(path.relative_to(output)) for path in output.rglob("*") if path.is_file()
    ) == [
        "identity.sqlite3",
        "manifest.json",
        "workspaces/alpha/data.sqlite3",
        "workspaces/beta/data.sqlite3",
    ]
    shutil.rmtree(deployment["root"])
    restored_root = tmp_path / "restored"
    result = restore_backup(output, restored_root, expected_sha256=saved["manifest_sha256"])
    assert result["revoked_sessions"] == 1 and result["revoked_service_tokens"] == 1
    assert result["reset_worker_registrations"] == 1
    assert result["manifest_sha256"] == saved["manifest_sha256"]
    config = SecurityConfig(data_dir=restored_root)
    identities = IdentityStore(config.identity_path)
    registry = WorkspaceRegistry(config, identities)
    try:
        alpha, beta = registry.get("alpha"), registry.get("beta")
        assert identities.get_user("administrator") == deployment["user"]
        assert identities.authenticate_session(deployment["session"]) is None
        assert identities.authenticate_service_token(deployment["capability"], context=beta) is None
        assert identities.login("administrator", PASSWORD).user == deployment["user"]
        assert identities.membership(deployment["user"]["id"], "alpha") == "admin"
        assert alpha.data_binding == deployment["alpha_binding"]
        assert beta.data_binding == deployment["beta_binding"]
        assert alpha.store.get_agent_run("RUN-SEALED") == deployment["alpha_run"]
        assert beta.store.get_agent_run("RUN-PENDING") == deployment["beta_run"]
        assert alpha.store.list_customers() == deployment["customers"]
        assert not list(alpha.artifact_root.iterdir())
        with closing(sqlite3.connect(alpha.database_path)) as database:
            assert database.execute("SELECT count(*) FROM runtime_workers").fetchone()[0] == 0
        metadata, content = alpha.store.download_evidence(
            "RUN-SEALED",
            actor_id=deployment["user"]["id"],
            workspace_id=alpha.id,
            data_binding=alpha.data_binding,
        )
        assert content == deployment["archive"]
        assert metadata["archive_sha256"] == deployment["archive_metadata"]["archive_sha256"]
        verify_evidence_archive(content, metadata["archive_sha256"])
    finally:
        registry.close()
        identities.close()
    assert verify_backup(output)["manifest_sha256"] == saved["manifest_sha256"]


def test_live_api_or_idle_worker_identity_prevents_any_snapshot_output(
    deployment: dict, tmp_path: Path
) -> None:
    identities = IdentityStore(deployment["config"].identity_path)
    output = tmp_path / "not-created"
    try:
        with pytest.raises(MaintenanceError, match="maintenance_busy"):
            create_backup(deployment["root"], output)
        assert not output.exists()
        assert not list(tmp_path.glob(".browserops-backup-*"))
    finally:
        identities.close()
    assert create_backup(deployment["root"], output)["status"] == "passed"


def test_sqlite_backup_includes_committed_wal_without_copying_companion_files(
    deployment: dict, tmp_path: Path
) -> None:
    path = deployment["root"] / "workspaces" / "alpha" / "data.sqlite3"
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA wal_autocheckpoint=0")
        db.execute("UPDATE customers SET name='Committed WAL record' WHERE id='CUST-0005'")
        db.commit()
        assert Path(str(path) + "-wal").stat().st_size > 0
        output, _ = _prepare(deployment, tmp_path)
    with closing(sqlite3.connect(output / "workspaces" / "alpha" / "data.sqlite3")) as snapshot:
        assert snapshot.execute("SELECT name FROM customers WHERE id='CUST-0005'").fetchone() == (
            "Committed WAL record",
        )
    assert not list(output.rglob("*-wal")) and not list(output.rglob("*-shm"))


@pytest.mark.parametrize("operation", ["backup", "restore"])
@pytest.mark.parametrize("existing", ["empty_directory", "populated_directory", "file", "symlink"])
def test_destinations_are_never_reused_or_overwritten(
    deployment: dict, tmp_path: Path, operation: str, existing: str
) -> None:
    snapshot, _ = _prepare(deployment, tmp_path)
    target = tmp_path / "occupied"
    sentinel = tmp_path / "sentinel"
    sentinel.write_text("keep")
    if existing.endswith("directory"):
        target.mkdir()
        if existing == "populated_directory":
            (target / "keep.txt").write_text("keep")
    elif existing == "file":
        target.write_text("keep")
    else:
        target.symlink_to(sentinel)
    with pytest.raises(BackupError, match="backup_destination_exists"):
        if operation == "backup":
            create_backup(deployment["root"], target)
        else:
            restore_backup(snapshot, target)
    assert sentinel.read_text() == "keep"
    if existing == "file":
        assert target.read_text() == "keep"
    if existing == "populated_directory":
        assert (target / "keep.txt").read_text() == "keep"


@pytest.mark.parametrize(
    "fault", ["digest", "extra", "missing", "symlink", "hardlink", "fifo", "parent_symlink"]
)
def test_corrupt_or_unsafe_snapshots_never_publish_a_restore(
    deployment: dict, tmp_path: Path, fault: str
) -> None:
    snapshot, _ = _prepare(deployment, tmp_path)
    target = snapshot / "workspaces" / "alpha" / "data.sqlite3"
    original = target.read_bytes()
    if fault == "digest":
        target.write_bytes(original + b"changed")
    elif fault == "extra":
        (snapshot / "unexpected.txt").write_text("not in inventory")
    elif fault == "missing":
        target.unlink()
    elif fault == "parent_symlink":
        parent = target.parent
        parent.rename(tmp_path / "moved")
        parent.symlink_to(tmp_path / "moved", target_is_directory=True)
    else:
        target.unlink()
        outside = tmp_path / "outside.sqlite3"
        outside.write_bytes(original)
        if fault == "symlink":
            target.symlink_to(outside)
        elif fault == "hardlink":
            os.link(outside, target)
        else:
            os.mkfifo(target)
    restored = tmp_path / "rejected"
    with pytest.raises((BackupError, OSError)):
        restore_backup(snapshot, restored)
    assert not restored.exists()
    assert not list(tmp_path.glob(".browserops-restore-*"))


@pytest.mark.parametrize(
    "fault",
    ["duplicate_key", "path_traversal", "boolean_size", "extra_workspace", "external_digest"],
)
def test_manifest_contract_is_bounded_and_cannot_redirect_writes(
    deployment: dict, tmp_path: Path, fault: str
) -> None:
    snapshot, _ = _prepare(deployment, tmp_path)
    path = snapshot / "manifest.json"
    content = path.read_bytes()
    manifest = json.loads(content)
    if fault == "duplicate_key":
        path.write_bytes(content[:-1] + b',"schema_version":1}')
    elif fault == "path_traversal":
        manifest["files"][0]["path"] = "../outside.sqlite3"
    elif fault == "boolean_size":
        manifest["files"][0]["size_bytes"] = True
    elif fault == "extra_workspace":
        manifest["workspaces"].append({"id": "../../outside", "data_binding": "bad"})
    if fault not in {"duplicate_key", "external_digest"}:
        path.write_bytes(backup._canonical(manifest))
    with pytest.raises(BackupError):
        restore_backup(
            snapshot,
            tmp_path / "not-published",
            expected_sha256="0" * 64 if fault == "external_digest" else None,
        )
    assert not (tmp_path / "not-published").exists()
    assert not (tmp_path / "outside.sqlite3").exists()


def test_rehashed_foreign_workspace_database_is_rejected_by_binding(
    deployment: dict, tmp_path: Path
) -> None:
    snapshot, _ = _prepare(deployment, tmp_path)
    target = snapshot / "workspaces" / "alpha" / "data.sqlite3"
    target.write_bytes((snapshot / "workspaces" / "beta" / "data.sqlite3").read_bytes())
    manifest = json.loads((snapshot / "manifest.json").read_bytes())
    manifest["files"][1] = backup._file_record(target, "workspaces/alpha/data.sqlite3")
    (snapshot / "manifest.json").write_bytes(backup._canonical(manifest))
    with pytest.raises(BackupError, match="backup_binding_invalid"):
        restore_backup(snapshot, tmp_path / "not-published")


def test_failure_after_partial_copy_publishes_nothing_and_removes_private_stage(
    deployment: dict, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    snapshot, _ = _prepare(deployment, tmp_path)
    original_copy = backup._copy_checked
    count = 0

    def disk_failure(source, destination, entry):
        nonlocal count
        count += 1
        if count == 2:
            raise OSError("injected private disk failure")
        original_copy(source, destination, entry)

    monkeypatch.setattr(backup, "_copy_checked", disk_failure)
    with pytest.raises(OSError, match="injected"):
        restore_backup(snapshot, tmp_path / "not-published")
    assert count == 2 and not (tmp_path / "not-published").exists()
    assert not list(tmp_path.glob(".browserops-restore-*"))
    assert verify_backup(snapshot)["status"] == "passed"


@pytest.mark.parametrize("operation", ["backup", "restore"])
def test_atomic_publication_cannot_replace_a_concurrent_empty_directory(
    deployment: dict, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    snapshot, _ = _prepare(deployment, tmp_path)
    original_publish = backup._publish
    destination = tmp_path / "racing-target"
    created_inode = None

    def competing_creator(stage, target):
        nonlocal created_inode
        target.mkdir()
        created_inode = target.stat().st_ino
        original_publish(stage, target)

    monkeypatch.setattr(backup, "_publish", competing_creator)
    with pytest.raises(BackupError, match="backup_destination_exists"):
        if operation == "backup":
            create_backup(deployment["root"], destination)
        else:
            restore_backup(snapshot, destination)
    assert destination.stat().st_ino == created_inode
    assert not list(destination.iterdir())
    assert not list(tmp_path.glob(".browserops-restore-*"))
    assert not list(tmp_path.glob(".browserops-backup-*"))


def test_source_symlink_and_nested_output_do_not_modify_the_deployment(
    deployment: dict, tmp_path: Path
) -> None:
    alias = tmp_path / "alias"
    alias.symlink_to(deployment["root"], target_is_directory=True)
    with pytest.raises(BackupError, match="backup_path_invalid"):
        create_backup(alias, tmp_path / "bad-backup")
    with pytest.raises(BackupError, match="backup_path_invalid"):
        create_backup(deployment["root"], deployment["root"] / "nested")
    assert not (deployment["root"] / "nested").exists()


def test_workspace_and_total_size_limits_fail_before_publication(
    deployment: dict, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(backup, "MAX_WORKSPACES", 1)
    with pytest.raises(BackupError, match="backup_limits_exceeded"):
        create_backup(deployment["root"], tmp_path / "too-many")
    assert not (tmp_path / "too-many").exists()
    monkeypatch.setattr(backup, "MAX_WORKSPACES", 128)
    monkeypatch.setattr(backup, "MAX_TOTAL_BYTES", 1)
    with pytest.raises(BackupError, match="backup_limits_exceeded"):
        create_backup(deployment["root"], tmp_path / "too-large")
    assert not (tmp_path / "too-large").exists()
    assert not list(tmp_path.glob(".browserops-backup-*"))


def test_real_host_cli_roundtrip_and_sanitized_failure(deployment: dict, tmp_path: Path) -> None:
    snapshot = tmp_path / "cli-backup"
    command = [sys.executable, "-m", "browserops_demo.backup_cli"]
    result = subprocess.run(
        [*command, "backup", "--data-dir", str(deployment["root"]), "--output", str(snapshot)],
        text=True,
        capture_output=True,
        timeout=15,
    )
    assert result.returncode == 0, result.stderr
    summary = json.loads(result.stdout)
    assert summary["operation"] == "backup" and summary["status"] == "passed"
    assert str(deployment["root"]) not in result.stdout and PASSWORD not in result.stdout
    verify = subprocess.run(
        [*command, "verify", str(snapshot), "--manifest-sha256", summary["manifest_sha256"]],
        text=True,
        capture_output=True,
        timeout=15,
    )
    assert verify.returncode == 0 and json.loads(verify.stdout)["operation"] == "verify"
    restore = subprocess.run(
        [*command, "restore", str(snapshot), "--data-dir", str(tmp_path / "cli-restored")],
        text=True,
        capture_output=True,
        timeout=15,
    )
    assert restore.returncode == 0 and json.loads(restore.stdout)["revoked_sessions"] == 1
    failure = subprocess.run(
        [*command, "verify", str(tmp_path / "private-nonexistent")],
        text=True,
        capture_output=True,
        timeout=15,
    )
    assert failure.returncode == 1 and not failure.stdout
    error = json.loads(failure.stderr)
    assert error == {"status": "failed", "operation": "verify", "error_code": "backup_path_invalid"}


def test_cli_does_not_emit_raw_sqlite_errors_or_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def unavailable(*_args, **_kwargs):
        raise sqlite3.DatabaseError("/private/path secret-token")

    monkeypatch.setattr(backup_cli, "verify_backup", unavailable)
    assert backup_cli.main(["verify", str(tmp_path)]) == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert json.loads(output.err)["error_code"] == "backup_unavailable"
    assert "/private/path" not in output.err and "secret-token" not in output.err


def test_backup_hash_detects_changed_snapshot_bytes(deployment: dict, tmp_path: Path) -> None:
    output, summary = _prepare(deployment, tmp_path)
    assert (
        hashlib.sha256((output / "manifest.json").read_bytes()).hexdigest()
        == summary["manifest_sha256"]
    )
    path = output / "identity.sqlite3"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE users SET display_name='Changed after backup'")
    with pytest.raises(BackupError, match="backup_integrity_mismatch"):
        verify_backup(output, expected_sha256=summary["manifest_sha256"])


def test_orphan_workspace_is_not_silently_dropped(deployment: dict, tmp_path: Path) -> None:
    orphan = deployment["root"] / "workspaces" / "unregistered"
    orphan.mkdir()
    (orphan / "do-not-lose.txt").write_text("unfinished provisioning")
    with pytest.raises(BackupError, match="backup_catalog_mismatch"):
        create_backup(deployment["root"], tmp_path / "rejected")
    assert (orphan / "do-not-lose.txt").read_text() == "unfinished provisioning"
    assert not (tmp_path / "rejected").exists()


@pytest.mark.parametrize("phase", ["partial_copy", "published_before_ack"])
def test_actual_sigkill_leaves_only_unpublished_stage_or_complete_deployment(
    deployment: dict, tmp_path: Path, phase: str
) -> None:
    snapshot, summary = _prepare(deployment, tmp_path)
    destination = tmp_path / "crash-target"
    script = """
import sys
from pathlib import Path
from browserops_demo import backup
original_copy, original_publish = backup._copy_checked, backup._publish
def stop():
    print('checkpoint', flush=True)
    sys.stdin.read(1)
def copy(source, destination, entry):
    original_copy(source, destination, entry)
    stop()
def publish(stage, destination):
    original_publish(stage, destination)
    stop()
if sys.argv[3] == 'partial_copy':
    backup._copy_checked = copy
else:
    backup._publish = publish
backup.restore_backup(Path(sys.argv[1]), Path(sys.argv[2]))
"""
    child = subprocess.Popen(
        [sys.executable, "-c", script, str(snapshot), str(destination), phase],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert child.stdout is not None
        ready, _, _ = select.select([child.stdout], [], [], 15)
        assert ready and child.stdout.readline().strip() == "checkpoint"
        child.kill()
        child.communicate(timeout=10)
        if phase == "partial_copy":
            assert not destination.exists()
            stages = list(tmp_path.glob(".browserops-restore-*"))
            assert len(stages) == 1 and (stages[0] / INCOMPLETE_NAME).is_file()
            assert stat.S_IMODE(stages[0].stat().st_mode) == 0o700
            with pytest.raises(MaintenanceError, match="maintenance_incomplete_restore"):
                IdentityStore(stages[0] / "identity.sqlite3")
        else:
            assert destination.is_dir() and not (destination / INCOMPLETE_NAME).exists()
            report = json.loads((destination / "restore-report.json").read_bytes())
            assert report["manifest_sha256"] == summary["manifest_sha256"]
            restored = IdentityStore(destination / "identity.sqlite3")
            registry = WorkspaceRegistry(SecurityConfig(data_dir=destination), restored)
            try:
                assert restored.authenticate_session(deployment["session"]) is None
                assert (
                    registry.get("alpha").store.get_agent_run("RUN-SEALED")
                    == deployment["alpha_run"]
                )
                assert (
                    registry.get("beta").store.get_agent_run("RUN-PENDING")
                    == deployment["beta_run"]
                )
            finally:
                registry.close()
                restored.close()
        assert verify_backup(snapshot)["manifest_sha256"] == summary["manifest_sha256"]
    finally:
        if child.poll() is None:
            child.kill()
            child.communicate(timeout=10)
        for stage in tmp_path.glob(".browserops-restore-*"):
            shutil.rmtree(stage)
