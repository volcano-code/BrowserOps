"""Durable sealing, atomic audit, quota, expiry and cross-connection acceptance."""

from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from browserops_core.evidence import (
    EvidenceArchive,
    build_evidence_archive,
    verify_evidence_archive,
)
from browserops_demo import evidence_store
from browserops_demo.evidence_store import EvidenceStoreError
from browserops_demo.store import DemoStore

WORKSPACE = "alpha"
BINDING = "598ba87f-4525-4746-b1b0-03a953005de5"
SCOPE = {"workspace_id": WORKSPACE, "data_binding": BINDING}
ACTOR = "USR-auditor"


@dataclass
class Clock:
    now: float = 10_000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clock: Clock):
    instance = DemoStore(tmp_path / "workspace.sqlite3")
    monkeypatch.setattr(instance, "_queue_now", clock)
    monkeypatch.setattr(instance, "_evidence_now", clock)
    with sqlite3.connect(instance.db_path) as db:
        db.execute(
            "CREATE TABLE workspace_binding(singleton INTEGER PRIMARY KEY,"
            "workspace_id TEXT NOT NULL,data_binding TEXT NOT NULL)"
        )
        db.execute("INSERT INTO workspace_binding VALUES(1,?,?)", (WORKSPACE, BINDING))
    try:
        yield instance
    finally:
        instance.close()


def _enqueue(store: DemoStore, run_id: str = "RUN-A") -> dict[str, Any]:
    task_id = "TASK-" + run_id
    task = {
        "task_id": task_id, "instruction": "Read customer CUST-0005.",
        "goal": {"kind": "customer_lookup", "customer_id": "CUST-0005"},
    }
    run, created = store.create_agent_run(
        run_id, task_id, json.dumps(task), "fixture", "idempotency-" + run_id,
        workspace_id=WORKSPACE, submitted_by="USR-operator",
    )
    assert created
    return run


def _terminal(
    store: DemoStore, tmp_path: Path, run_id: str = "RUN-A", *, status: str = "failed"
) -> tuple[dict[str, Any], EvidenceArchive]:
    _enqueue(store, run_id)
    run = store.claim_next_agent_run(run_id, worker_id="evidence-worker", lease_seconds=30)
    assert run is not None
    root = tmp_path / "artifacts"
    directory = root / run_id / f"attempt-{run['attempt_count']:03d}"
    directory.mkdir(parents=True)
    assert store.set_agent_run_artifact_dir(
        run_id, str(directory), worker_id=run["worker_id"], lease_token=run["lease_token"],
    )
    assert store.finish_agent_run(
        run_id, status, None,
        "worker_execution_failed" if status == "failed" else "cancelled",
        worker_id=run["worker_id"], lease_token=run["lease_token"],
    )
    terminal = store.get_agent_run(run_id)
    assert terminal is not None
    return terminal, build_evidence_archive(
        directory=directory, artifact_root=root, run=terminal, **SCOPE,
    )


def _put(store: DemoStore, run: dict[str, Any], archive: EvidenceArchive, **changes: Any):
    return store.put_evidence_archive(**{
        **SCOPE, "run_id": run["id"], "attempt_count": run["attempt_count"],
        "artifact_dir": run["artifact_dir"], "archive": archive, **changes,
    })


def _audit(store: DemoStore) -> list[dict[str, Any]]:
    with sqlite3.connect(store.db_path) as db:
        db.row_factory = sqlite3.Row
        return [dict(row) for row in db.execute("SELECT * FROM evidence_audit ORDER BY id")]


def _fail_audit(store: DemoStore) -> None:
    with sqlite3.connect(store.db_path) as db:
        db.execute(
            "CREATE TRIGGER deny_evidence_audit BEFORE INSERT ON evidence_audit "
            "BEGIN SELECT RAISE(ABORT,'audit unavailable'); END"
        )


def _status(store: DemoStore, run_id: str = "RUN-A") -> dict[str, Any]:
    return store.get_evidence_status(run_id, **SCOPE)


def test_schema_upgrade_preserves_business_queue_and_enables_full_local_commit(
    store: DemoStore, tmp_path: Path,
) -> None:
    run, archive = _terminal(store, tmp_path)
    before = store.get_agent_run(run["id"])
    customers = store.list_customers()
    other = DemoStore(store.db_path)
    try:
        assert other.get_agent_run(run["id"]) == before
        assert other.list_customers() == customers
        assert other._connection.execute("PRAGMA synchronous").fetchone()[0] == 2
        assert other._connection.execute(
            "SELECT version FROM browserops_schema_meta WHERE name='evidence_vault'"
        ).fetchone()[0] == 1
        assert _put(store, run, archive)["status"] == "ready"
    finally:
        other.close()


def test_durable_archive_survives_raw_directory_loss_and_store_restart(
    store: DemoStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clock: Clock,
) -> None:
    run, archive = _terminal(store, tmp_path)
    metadata = _put(store, run, archive)
    assert metadata["status"] == "ready"
    assert metadata["archive_sha256"] == archive.sha256
    assert metadata["evidence_kind"] == "diagnostic"
    assert metadata["expires_at"] == clock.now + 30 * 86400
    assert metadata["size_bytes"] == len(archive.content)
    assert "artifact_dir" not in metadata
    shutil.rmtree(tmp_path / "artifacts")
    reopened = DemoStore(store.db_path)
    monkeypatch.setattr(reopened, "_evidence_now", clock)
    try:
        saved, content = reopened.download_evidence(run["id"], actor_id=ACTOR, **SCOPE)
        assert saved == metadata and content == archive.content
        assert verify_evidence_archive(content, saved["archive_sha256"]) == archive.manifest
        assert reopened.get_agent_run(run["id"]) == run
        assert [row["action"] for row in _audit(reopened)] == [
            "evidence.sealed", "evidence.download",
        ]
    finally:
        reopened.close()


def test_unsealed_lifecycle_states_never_imply_evidence_available(
    store: DemoStore, tmp_path: Path,
) -> None:
    _enqueue(store, "RUN-PENDING")
    assert _status(store, "RUN-PENDING")["status"] == "pending"
    assert store.request_agent_run_cancel("RUN-PENDING") is not None
    assert _status(store, "RUN-PENDING")["status"] == "not_available"
    _enqueue(store, "RUN-RUNNING")
    assert store.claim_next_agent_run("RUN-RUNNING", worker_id="worker-a") is not None
    assert _status(store, "RUN-RUNNING")["status"] == "pending"
    _terminal(store, tmp_path)
    assert _status(store)["status"] == "not_captured"
    for run_id in ("RUN-PENDING", "RUN-RUNNING", "RUN-A"):
        with pytest.raises(EvidenceStoreError, match="evidence_not_available") as failure:
            store.download_evidence(run_id, actor_id=ACTOR, **SCOPE)
        assert failure.value.status_code == 409
    assert [row["outcome"] for row in _audit(store)] == ["denied"] * 3


def test_idempotent_seal_never_duplicates_bytes_or_capture_receipt(
    store: DemoStore, tmp_path: Path, clock: Clock,
) -> None:
    run, archive = _terminal(store, tmp_path)
    first = _put(store, run, archive)
    clock.now += 100
    assert _put(store, run, archive) == first
    policy = store.evidence_policy(**SCOPE)
    assert policy["archive_count"] == 1
    assert policy["stored_bytes"] == len(archive.content)
    assert len(_audit(store)) == 1


def test_different_valid_archive_cannot_replace_existing_seal(
    store: DemoStore, tmp_path: Path,
) -> None:
    run, archive = _terminal(store, tmp_path)
    _put(store, run, archive)
    (Path(run["artifact_dir"]) / "blocked-requests.json").write_text("[]")
    changed = build_evidence_archive(
        directory=Path(run["artifact_dir"]), artifact_root=tmp_path / "artifacts", run=run, **SCOPE,
    )
    assert archive.sha256 != changed.sha256
    with pytest.raises(EvidenceStoreError, match="evidence_already_sealed"):
        _put(store, run, changed)
    assert _status(store)["archive_sha256"] == archive.sha256


@pytest.mark.parametrize("column,value", [
    ("archive_sha256", "0" * 64), ("manifest_json", "{}"),
    ("archive_blob", b"changed"), ("expires_at", 1.0), ("retention_days", 1),
    ("size_bytes", 1), ("created_at", 1.0), ("status", "failed"),
    ("workspace_id", "beta"), ("data_binding", "other"), ("run_id", "RUN-OTHER"),
    ("attempt_count", 2),
])
def test_ready_archive_fields_are_immutable(
    store: DemoStore, tmp_path: Path, column: str, value: Any,
) -> None:
    run, archive = _terminal(store, tmp_path)
    before = _put(store, run, archive)
    with sqlite3.connect(store.db_path) as db, pytest.raises(sqlite3.IntegrityError):
        db.execute(f"UPDATE evidence_archives SET {column}=?", (value,))
    assert _status(store) == before


@pytest.mark.parametrize("operation", [
    "DELETE FROM evidence_archives", "DELETE FROM evidence_audit",
    "UPDATE evidence_audit SET outcome='denied'",
])
def test_tombstone_and_audit_records_cannot_be_deleted_or_rewritten(
    store: DemoStore, tmp_path: Path, operation: str,
) -> None:
    run, archive = _terminal(store, tmp_path)
    _put(store, run, archive)
    with sqlite3.connect(store.db_path) as db, pytest.raises(sqlite3.IntegrityError):
        db.execute(operation)
    assert len(_audit(store)) == 1 and _status(store)["status"] == "ready"


def test_failed_capture_can_be_reconciled_without_changing_business_result(
    store: DemoStore, tmp_path: Path, clock: Clock,
) -> None:
    run, archive = _terminal(store, tmp_path)
    arguments = {**SCOPE, "run_id": run["id"], "attempt_count": 1}
    failed = store.record_evidence_failure(**arguments, code="evidence_source_unavailable")
    assert failed["status"] == "failed"
    assert failed["error_code"] == "evidence_source_unavailable"
    clock.now += 5
    assert store.record_evidence_failure(
        **arguments, code="evidence_source_unavailable",
    ) == failed
    assert len(_audit(store)) == 1
    _put(store, run, archive)
    ready = _status(store)
    assert ready["created_at"] == clock.now
    assert ready["error_code"] is None
    assert store.record_evidence_failure(**arguments, code="evidence_source_unavailable") == ready
    assert store.get_agent_run(run["id"]) == run
    assert [row["action"] for row in _audit(store)] == [
        "evidence.capture_failed", "evidence.sealed",
    ]


@pytest.mark.parametrize("changes,code", [
    ({"attempt_count": 2}, "evidence_stale_attempt"),
    ({"attempt_count": True}, "evidence_attempt_invalid"),
    ({"artifact_dir": "/elsewhere"}, "evidence_source_changed"),
    ({"run_id": "RUN-MISSING"}, "evidence_run_not_found"),
    ({"workspace_id": "beta"}, "evidence_binding_mismatch"),
    ({"data_binding": "398ba87f-4525-4746-b1b0-03a953005de5"}, "evidence_binding_mismatch"),
])
def test_seal_rechecks_attempt_source_and_workspace_binding(
    store: DemoStore, tmp_path: Path, changes: dict[str, Any], code: str,
) -> None:
    run, archive = _terminal(store, tmp_path)
    with pytest.raises(EvidenceStoreError, match=code):
        _put(store, run, archive, **changes)
    assert _status(store)["status"] == "not_captured" and _audit(store) == []


@pytest.mark.parametrize("column,value", [
    ("attempt_count", 2), ("status", "completed_unverified"),
    ("task_json", '{"task_id":"changed"}'), ("result_json", '{"changed":true}'),
    ("task_id", "CHANGED-TASK"),
])
def test_valid_archive_cannot_bind_to_a_changed_terminal_snapshot(
    store: DemoStore, tmp_path: Path, column: str, value: Any,
) -> None:
    run, archive = _terminal(store, tmp_path)
    with sqlite3.connect(store.db_path) as db:
        db.execute(f"UPDATE agent_runs SET {column}=? WHERE id=?", (value, run["id"]))
    with pytest.raises(EvidenceStoreError, match="evidence_(stale_attempt|snapshot_mismatch)"):
        _put(store, run, archive)
    assert _audit(store) == []


def test_queue_reclamation_fences_archive_from_prior_attempt(
    store: DemoStore, tmp_path: Path, clock: Clock,
) -> None:
    _enqueue(store)
    old = store.claim_next_agent_run(worker_id="old-worker", lease_seconds=10)
    assert old is not None
    root = tmp_path / "artifacts"
    directory = root / "RUN-A" / "attempt-001"
    directory.mkdir(parents=True)
    assert store.set_agent_run_artifact_dir(
        old["id"], str(directory), worker_id=old["worker_id"], lease_token=old["lease_token"],
    )
    old_snapshot = {**old, "status": "failed", "artifact_dir": str(directory)}
    archive = build_evidence_archive(
        directory=directory, artifact_root=root, run=old_snapshot, **SCOPE,
    )
    clock.now += 11
    current = store.claim_next_agent_run(worker_id="new-worker", lease_seconds=10)
    assert current is not None and current["attempt_count"] == 2
    with pytest.raises(EvidenceStoreError, match="evidence_stale_attempt"):
        _put(store, old_snapshot, archive)
    with pytest.raises(EvidenceStoreError, match="evidence_stale_attempt"):
        store.record_evidence_failure(
            run_id=old["id"], attempt_count=1, code="evidence_source_unavailable", **SCOPE,
        )
    assert _status(store)["status"] == "pending" and _audit(store) == []


def test_logical_expiry_blocks_access_before_physical_prune(
    store: DemoStore, tmp_path: Path, clock: Clock,
) -> None:
    run, archive = _terminal(store, tmp_path)
    sealed = _put(store, run, archive)
    clock.now = sealed["expires_at"]
    status = _status(store)
    assert status["status"] == "expired" and status["stored_bytes"] == len(archive.content)
    with pytest.raises(EvidenceStoreError, match="evidence_expired") as failure:
        store.download_evidence(run["id"], actor_id=ACTOR, **SCOPE)
    assert failure.value.status_code == 410
    denied = _audit(store)[-1]
    assert denied["outcome"] == "denied" and denied["code"] == "evidence_expired"
    assert store.evidence_policy(**SCOPE)["stored_bytes"] == len(archive.content)


def test_download_rechecks_expiry_after_verifying_bytes(
    store: DemoStore, tmp_path: Path, clock: Clock, monkeypatch: pytest.MonkeyPatch,
) -> None:
    run, archive = _terminal(store, tmp_path)
    sealed = _put(store, run, archive)
    original = evidence_store.verify_evidence_archive

    def crosses_expiry(*args: Any, **kwargs: Any):
        manifest = original(*args, **kwargs)
        clock.now = sealed["expires_at"]
        return manifest

    monkeypatch.setattr(evidence_store, "verify_evidence_archive", crosses_expiry)
    with pytest.raises(EvidenceStoreError, match="evidence_expired"):
        store.download_evidence(run["id"], actor_id=ACTOR, **SCOPE)
    assert _audit(store)[-1]["outcome"] == "denied"


def test_future_only_retention_policy_does_not_rewrite_existing_seal(
    store: DemoStore, tmp_path: Path, clock: Clock,
) -> None:
    run, archive = _terminal(store, tmp_path)
    first = _put(store, run, archive)
    policy = store.set_evidence_policy(actor_id=ACTOR, retention_days=1, **SCOPE)
    assert policy["retention_days"] == 1
    assert policy["retention_applies_to"] == "future_archives"
    assert _status(store) == first
    clock.now += 100
    another, next_archive = _terminal(store, tmp_path, "RUN-B")
    second = _put(store, another, next_archive)
    assert second["expires_at"] == clock.now + 86400
    assert second["retention_days"] == 1
    assert _audit(store)[1]["action"] == "evidence.policy"


@pytest.mark.parametrize("days", [0, 366, -1, True, 1.0, "30", None])
def test_policy_rejects_unbounded_or_nonintegral_retention(store: DemoStore, days: Any) -> None:
    with pytest.raises(EvidenceStoreError, match="evidence_retention_invalid"):
        store.set_evidence_policy(actor_id=ACTOR, retention_days=days, **SCOPE)
    assert store.evidence_policy(**SCOPE)["retention_days"] == 30
    assert _audit(store) == []


def test_prune_preview_then_commit_retains_nonresurrectable_tombstone(
    store: DemoStore, tmp_path: Path, clock: Clock,
) -> None:
    run, archive = _terminal(store, tmp_path)
    sealed = _put(store, run, archive)
    clock.now = sealed["expires_at"] + 1
    preview = store.prune_evidence(actor_id=ACTOR, **SCOPE)
    assert preview["dry_run"] and preview["count"] == 1
    assert preview["bytes_to_free"] == len(archive.content) and preview["freed_bytes"] == 0
    assert preview["candidates"][0]["run_id"] == run["id"]
    assert _status(store)["status"] == "expired"
    result = store.prune_evidence(actor_id=ACTOR, dry_run=False, **SCOPE)
    assert result["freed_bytes"] == len(archive.content)
    pruned = _status(store)
    assert pruned["status"] == "pruned" and pruned["stored_bytes"] == 0
    assert pruned["size_bytes"] == len(archive.content)
    assert pruned["archive_sha256"] == sealed["archive_sha256"]
    assert pruned["pruned_at"] == clock.now
    assert _put(store, run, archive) == pruned
    assert store.record_evidence_failure(
        run_id=run["id"], attempt_count=1, code="evidence_source_unavailable", **SCOPE,
    ) == pruned
    with pytest.raises(EvidenceStoreError, match="evidence_pruned"):
        store.download_evidence(run["id"], actor_id=ACTOR, **SCOPE)
    assert store.prune_evidence(actor_id=ACTOR, dry_run=False, **SCOPE)["freed_bytes"] == 0
    with sqlite3.connect(store.db_path) as db, pytest.raises(sqlite3.IntegrityError):
        db.execute("UPDATE evidence_archives SET status='ready',archive_blob=?", (archive.content,))
    assert store.get_agent_run(run["id"]) == run


def test_prune_is_bounded_and_never_selects_unexpired_archive(
    store: DemoStore, tmp_path: Path, clock: Clock,
) -> None:
    expires = 0.0
    for index in range(3):
        run, archive = _terminal(store, tmp_path, f"RUN-{index}")
        expires = _put(store, run, archive)["expires_at"]
    clock.now += 10
    run, archive = _terminal(store, tmp_path, "RUN-KEEP")
    keep = _put(store, run, archive)
    clock.now = expires
    first = store.prune_evidence(actor_id=ACTOR, dry_run=False, limit=2, **SCOPE)
    assert first["count"] == 2 and first["has_more"]
    second = store.prune_evidence(actor_id=ACTOR, dry_run=False, limit=2, **SCOPE)
    assert second["count"] == 1 and not second["has_more"]
    assert _status(store, run["id"]) == keep


@pytest.mark.parametrize("arguments", [
    {"dry_run": 0}, {"dry_run": "false"}, {"limit": 0}, {"limit": 101},
    {"limit": True}, {"limit": 1.0},
])
def test_prune_validates_explicit_boundaries(store: DemoStore, arguments: dict[str, Any]) -> None:
    with pytest.raises(EvidenceStoreError, match="evidence_prune_request_invalid"):
        store.prune_evidence(actor_id=ACTOR, **SCOPE, **arguments)
    assert _audit(store) == []


def test_quota_counts_expired_bytes_and_allows_retry_only_after_prune(
    store: DemoStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clock: Clock,
) -> None:
    run, archive = _terminal(store, tmp_path)
    another, next_archive = _terminal(store, tmp_path, "RUN-B")
    monkeypatch.setattr(
        evidence_store, "EVIDENCE_QUOTA_BYTES",
        max(len(archive.content), len(next_archive.content)),
    )
    first = _put(store, run, archive)
    clock.now = first["expires_at"]
    with pytest.raises(EvidenceStoreError, match="evidence_quota_exceeded") as error:
        _put(store, another, next_archive)
    assert error.value.status_code == 507
    assert _status(store, another["id"])["status"] == "failed"
    assert _status(store, another["id"])["error_code"] == "evidence_quota_exceeded"
    assert store.evidence_policy(**SCOPE)["stored_bytes"] == len(archive.content)
    store.prune_evidence(actor_id=ACTOR, dry_run=False, **SCOPE)
    retried = _put(store, another, next_archive)
    assert retried["status"] == "ready" and retried["created_at"] == clock.now
    assert store.evidence_policy(**SCOPE)["stored_bytes"] == len(next_archive.content)


def test_independent_connections_concurrent_seal_is_one_immutable_record(
    store: DemoStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clock: Clock,
) -> None:
    run, archive = _terminal(store, tmp_path)
    other = DemoStore(store.db_path)
    monkeypatch.setattr(other, "_evidence_now", clock)
    barrier = threading.Barrier(2)

    def seal(instance: DemoStore):
        barrier.wait(timeout=5)
        return _put(instance, run, archive)

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = [pool.submit(seal, instance) for instance in (store, other)]
            assert results[0].result(timeout=10) == results[1].result(timeout=10)
        assert len(_audit(store)) == 1
        assert store.evidence_policy(**SCOPE)["archive_count"] == 1
    finally:
        other.close()


def test_concurrent_seals_cannot_overcommit_shared_quota(
    store: DemoStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clock: Clock,
) -> None:
    first_run, first_archive = _terminal(store, tmp_path, "RUN-A")
    second_run, second_archive = _terminal(store, tmp_path, "RUN-B")
    quota = max(len(first_archive.content), len(second_archive.content))
    monkeypatch.setattr(evidence_store, "EVIDENCE_QUOTA_BYTES", quota)
    other = DemoStore(store.db_path)
    monkeypatch.setattr(other, "_evidence_now", clock)
    barrier = threading.Barrier(2)

    def seal(instance: DemoStore, run: dict[str, Any], archive: EvidenceArchive):
        barrier.wait(timeout=5)
        try:
            return _put(instance, run, archive)["status"]
        except EvidenceStoreError as exc:
            return exc.code

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = [
                pool.submit(seal, store, first_run, first_archive),
                pool.submit(seal, other, second_run, second_archive),
            ]
            assert sorted(future.result(timeout=10) for future in results) == [
                "evidence_quota_exceeded", "ready",
            ]
        assert store.evidence_policy(**SCOPE)["stored_bytes"] <= quota
        assert sorted(row["action"] for row in _audit(store)) == [
            "evidence.capture_failed", "evidence.sealed",
        ]
    finally:
        other.close()


def test_download_and_prune_serialize_without_returning_expired_bytes(
    store: DemoStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clock: Clock,
) -> None:
    run, archive = _terminal(store, tmp_path)
    first = _put(store, run, archive)
    clock.now = first["expires_at"]
    other = DemoStore(store.db_path)
    monkeypatch.setattr(other, "_evidence_now", clock)
    barrier = threading.Barrier(2)

    def download():
        barrier.wait(timeout=5)
        try:
            store.download_evidence(run["id"], actor_id=ACTOR, **SCOPE)
        except EvidenceStoreError as exc:
            return exc.code
        return "unexpected_payload"

    def prune():
        barrier.wait(timeout=5)
        return other.prune_evidence(actor_id=ACTOR, dry_run=False, **SCOPE)

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            reading = pool.submit(download)
            pruning = pool.submit(prune)
            assert reading.result(timeout=10) in {"evidence_expired", "evidence_pruned"}
            assert pruning.result(timeout=10)["freed_bytes"] == len(archive.content)
        assert _status(store)["status"] == "pruned"
        downloads = [row for row in _audit(store) if row["action"] == "evidence.download"]
        assert len(downloads) == 1 and downloads[0]["outcome"] == "denied"
    finally:
        other.close()


@pytest.mark.parametrize("operation", ["seal", "failure", "download", "policy", "prune", "export"])
def test_audit_failure_rolls_back_mutations_and_withholds_downloads_and_exports(
    store: DemoStore, tmp_path: Path, clock: Clock, operation: str,
) -> None:
    run, archive = _terminal(store, tmp_path)
    if operation not in {"seal", "failure"}:
        sealed = _put(store, run, archive)
        if operation == "prune":
            clock.now = sealed["expires_at"]
    before = _status(store)
    previous_policy = store.evidence_policy(**SCOPE)
    previous_audit = _audit(store)
    _fail_audit(store)
    with pytest.raises(sqlite3.IntegrityError, match="audit unavailable"):
        if operation == "seal":
            _put(store, run, archive)
        elif operation == "failure":
            store.record_evidence_failure(
                run_id=run["id"], attempt_count=1, code="evidence_source_unavailable", **SCOPE,
            )
        elif operation == "download":
            store.download_evidence(run["id"], actor_id=ACTOR, **SCOPE)
        elif operation == "policy":
            store.set_evidence_policy(actor_id=ACTOR, retention_days=1, **SCOPE)
        elif operation == "prune":
            store.prune_evidence(actor_id=ACTOR, dry_run=False, **SCOPE)
        else:
            store.export_evidence_audit(actor_id=ACTOR, **SCOPE)
    assert _status(store) == before
    assert store.evidence_policy(**SCOPE) == previous_policy
    assert _audit(store) == previous_audit
    assert store.get_agent_run(run["id"]) == run


@pytest.mark.parametrize("operation", [
    "status", "policy_read", "download", "policy", "prune", "export",
])
def test_final_authority_callback_failure_rolls_back_operation(
    store: DemoStore, tmp_path: Path, clock: Clock, operation: str,
) -> None:
    run, archive = _terminal(store, tmp_path)
    sealed = _put(store, run, archive)
    if operation == "prune":
        clock.now = sealed["expires_at"]
    before = _status(store)
    previous_policy = store.evidence_policy(**SCOPE)
    previous_audit = _audit(store)
    checks = 0

    def validate() -> None:
        nonlocal checks
        checks += 1
        if checks == 2:
            raise PermissionError("authority expired before commit")

    with pytest.raises(PermissionError):
        if operation == "status":
            store.get_evidence_status(run["id"], validate_request=validate, **SCOPE)
        elif operation == "policy_read":
            store.evidence_policy(validate_request=validate, **SCOPE)
        elif operation == "download":
            store.download_evidence(run["id"], actor_id=ACTOR, validate_request=validate, **SCOPE)
        elif operation == "policy":
            store.set_evidence_policy(
                actor_id=ACTOR, retention_days=1, validate_request=validate, **SCOPE,
            )
        elif operation == "prune":
            store.prune_evidence(actor_id=ACTOR, dry_run=False, validate_request=validate, **SCOPE)
        else:
            store.export_evidence_audit(actor_id=ACTOR, validate_request=validate, **SCOPE)
    assert checks == 2
    assert _status(store) == before and store.evidence_policy(**SCOPE) == previous_policy
    assert _audit(store) == previous_audit


def test_corrupt_persisted_blob_is_never_delivered_and_denial_is_audited(
    store: DemoStore, tmp_path: Path,
) -> None:
    run, archive = _terminal(store, tmp_path)
    _put(store, run, archive)
    changed = bytearray(archive.content)
    changed[len(changed) // 2] ^= 1
    with sqlite3.connect(store.db_path) as db:
        # Simulate privileged disk corruption, beyond application mutation guards.
        db.execute("DROP TRIGGER immutable_evidence_archive")
        db.execute("UPDATE evidence_archives SET archive_blob=?", (bytes(changed),))
    with pytest.raises(EvidenceStoreError, match="evidence_corrupt") as failure:
        store.download_evidence(run["id"], actor_id=ACTOR, **SCOPE)
    assert failure.value.status_code == 503
    denied = _audit(store)[-1]
    assert denied["action"] == "evidence.download" and denied["outcome"] == "denied"
    assert denied["code"] == "evidence_corrupt"


@pytest.mark.parametrize("corruption", ["sha", "manifest", "content"])
def test_seal_validates_the_supplied_archive_not_just_its_dataclass(
    store: DemoStore, tmp_path: Path, corruption: str,
) -> None:
    run, archive = _terminal(store, tmp_path)
    bad = EvidenceArchive(
        content=b"invalid" if corruption == "content" else archive.content,
        manifest={**archive.manifest, "run_id": "RUN-CHANGED"} if corruption == "manifest"
        else archive.manifest,
        sha256="0" * 64 if corruption == "sha" else archive.sha256,
    )
    with pytest.raises(EvidenceStoreError):
        _put(store, run, bad)
    assert _status(store)["status"] == "not_captured" and _audit(store) == []


@pytest.mark.parametrize("method", ["status", "download", "policy", "prune", "export", "failure"])
def test_database_rebinding_invalidates_every_evidence_operation(
    store: DemoStore, tmp_path: Path, method: str,
) -> None:
    run, archive = _terminal(store, tmp_path)
    _put(store, run, archive)
    previous = _audit(store)
    with sqlite3.connect(store.db_path) as db:
        db.execute(
            "UPDATE workspace_binding SET data_binding=?",
            ("398ba87f-4525-4746-b1b0-03a953005de5",),
        )
    with pytest.raises(EvidenceStoreError, match="evidence_binding_mismatch"):
        if method == "status":
            _status(store)
        elif method == "download":
            store.download_evidence(run["id"], actor_id=ACTOR, **SCOPE)
        elif method == "policy":
            store.evidence_policy(**SCOPE)
        elif method == "prune":
            store.prune_evidence(actor_id=ACTOR, **SCOPE)
        elif method == "export":
            store.export_evidence_audit(actor_id=ACTOR, **SCOPE)
        else:
            store.record_evidence_failure(
                run_id=run["id"], attempt_count=1, code="evidence_source_unavailable", **SCOPE,
            )
    assert _audit(store) == previous


def test_old_archive_binding_does_not_follow_reimported_database_instance(
    store: DemoStore, tmp_path: Path,
) -> None:
    run, archive = _terminal(store, tmp_path)
    _put(store, run, archive)
    new_binding = "398ba87f-4525-4746-b1b0-03a953005de5"
    with sqlite3.connect(store.db_path) as db:
        db.execute("UPDATE workspace_binding SET data_binding=?", (new_binding,))
    with pytest.raises(EvidenceStoreError, match="evidence_binding_mismatch"):
        store.get_evidence_status(run["id"], workspace_id=WORKSPACE, data_binding=new_binding)
    with pytest.raises(EvidenceStoreError, match="evidence_binding_mismatch"):
        store.download_evidence(
            run["id"], workspace_id=WORKSPACE, data_binding=new_binding, actor_id=ACTOR,
        )


def test_audit_export_uses_frozen_cursor_excludes_own_receipt_and_finishes(
    store: DemoStore, tmp_path: Path,
) -> None:
    run, archive = _terminal(store, tmp_path)
    _put(store, run, archive)
    store.download_evidence(run["id"], actor_id=ACTOR, **SCOPE)
    store.set_evidence_policy(actor_id=ACTOR, retention_days=2, **SCOPE)
    expected = _audit(store)
    first = store.export_evidence_audit(actor_id=ACTOR, limit=1, **SCOPE)
    assert first["count"] == 1 and first["has_more"]
    assert first["through_id"] == expected[-1]["id"]
    captured = [*first["items"]]
    page = first
    for _ in range(len(expected)):
        if not page["has_more"]:
            break
        page = store.export_evidence_audit(
            actor_id=ACTOR, after_id=page["next_after_id"],
            through_id=first["through_id"], limit=1, **SCOPE,
        )
        captured.extend(page["items"])
    assert not page["has_more"]
    assert [item["id"] for item in captured] == [item["id"] for item in expected]
    assert len(_audit(store)) == len(expected) * 2
    assert all(item["action"] != "evidence.audit_export" for item in captured)
    encoded = json.dumps(captured)
    assert "artifact_dir" not in encoded and run["artifact_dir"] not in encoded
    assert "lease_token" not in encoded and "task_json" not in encoded


@pytest.mark.parametrize("arguments", [
    {"after_id": -1}, {"after_id": True}, {"after_id": 1.0}, {"after_id": 1 << 63},
    {"through_id": -1}, {"through_id": True}, {"through_id": 1 << 63},
    {"after_id": 10, "through_id": 9}, {"limit": 0}, {"limit": 1001}, {"limit": True},
])
def test_audit_export_bounds_numeric_inputs(store: DemoStore, arguments: dict[str, Any]) -> None:
    with pytest.raises(EvidenceStoreError, match="evidence_audit_cursor_invalid"):
        store.export_evidence_audit(actor_id=ACTOR, **arguments, **SCOPE)
    assert _audit(store) == []


@pytest.mark.parametrize("actor", ["bow_" + "a" * 43, "bos_" + "b" * 43, "../path", "", "x\n"])
def test_audit_never_persists_credential_or_path_as_actor(store: DemoStore, actor: str) -> None:
    with pytest.raises(EvidenceStoreError, match="evidence_actor_invalid"):
        store.export_evidence_audit(actor_id=actor, **SCOPE)
    assert _audit(store) == []


@pytest.mark.parametrize("change", [
    "future", "missing_metadata", "missing_table", "missing_trigger",
])
def test_unsupported_or_partial_evidence_schema_fails_closed(
    store: DemoStore, change: str,
) -> None:
    with sqlite3.connect(store.db_path) as db:
        if change == "future":
            db.execute("UPDATE browserops_schema_meta SET version=2 WHERE name='evidence_vault'")
        elif change == "missing_metadata":
            db.execute("DELETE FROM browserops_schema_meta WHERE name='evidence_vault'")
        elif change == "missing_table":
            db.execute("DROP TABLE evidence_policy")
        else:
            db.execute("DROP TRIGGER append_only_evidence_audit_update")
    with pytest.raises(RuntimeError, match="evidence schema"):
        DemoStore(store.db_path)


def test_nested_transaction_rejected_without_committing_the_callers_changes(
    store: DemoStore,
) -> None:
    with store._lock, store._connection:
        store._connection.execute("BEGIN IMMEDIATE")
        store._connection.execute("UPDATE customers SET owner='uncommitted' WHERE id='CUST-0005'")
        with pytest.raises(RuntimeError, match="evidence transactions cannot be nested"):
            store.evidence_policy(**SCOPE)
        store._connection.rollback()
    customer = store.get_customer("CUST-0005")
    assert customer is not None and customer["owner"] != "uncommitted"


def test_metadata_manifest_corruption_is_not_treated_as_ready(
    store: DemoStore, tmp_path: Path,
) -> None:
    run, archive = _terminal(store, tmp_path)
    _put(store, run, archive)
    with sqlite3.connect(store.db_path) as db:
        db.execute("DROP TRIGGER immutable_evidence_archive")
        db.execute("UPDATE evidence_archives SET manifest_json='{}'")
    with pytest.raises(EvidenceStoreError, match="evidence_corrupt"):
        _status(store)
    with pytest.raises(EvidenceStoreError, match="evidence_corrupt"):
        store.download_evidence(run["id"], actor_id=ACTOR, **SCOPE)
    assert _audit(store)[-1]["outcome"] == "denied"


def test_seal_rejects_oversize_payload_before_parsing(
    store: DemoStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    run, archive = _terminal(store, tmp_path)
    monkeypatch.setattr(evidence_store, "MAX_ARCHIVE_BYTES", len(archive.content) - 1)
    with pytest.raises(EvidenceStoreError, match="evidence_archive_too_large"):
        _put(store, run, archive)
    assert _audit(store) == []


def test_payload_digest_is_full_archive_digest(store: DemoStore, tmp_path: Path) -> None:
    run, archive = _terminal(store, tmp_path)
    _put(store, run, archive)
    metadata, blob = store.download_evidence(run["id"], actor_id=ACTOR, **SCOPE)
    assert hashlib.sha256(blob).hexdigest() == metadata["archive_sha256"]


def test_oversize_blob_metadata_rejects_before_blob_is_materialized(
    store: DemoStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    run, archive = _terminal(store, tmp_path)
    _put(store, run, archive)
    # A tiny budget exercises the same boundary without allocating a giant BLOB.
    monkeypatch.setattr(evidence_store, "MAX_ARCHIVE_BYTES", len(archive.content) - 1)
    statements: list[str] = []
    store._connection.set_trace_callback(statements.append)
    try:
        with pytest.raises(EvidenceStoreError, match="evidence_corrupt"):
            store.download_evidence(run["id"], actor_id=ACTOR, **SCOPE)
    finally:
        store._connection.set_trace_callback(None)
    assert not any(statement.startswith("SELECT archive_blob ") for statement in statements)
    assert _audit(store)[-1]["code"] == "evidence_corrupt"


def test_download_sql_rechecks_blob_type_length_and_budget(
    store: DemoStore, tmp_path: Path,
) -> None:
    run, archive = _terminal(store, tmp_path)
    _put(store, run, archive)
    statements: list[str] = []
    store._connection.set_trace_callback(statements.append)
    try:
        store.download_evidence(run["id"], actor_id=ACTOR, **SCOPE)
    finally:
        store._connection.set_trace_callback(None)
    reads = [statement for statement in statements if statement.startswith("SELECT archive_blob ")]
    assert len(reads) == 1
    assert "typeof(archive_blob)='blob'" in reads[0]
    assert "length(archive_blob) BETWEEN 1 AND " in reads[0]
    assert f"length(archive_blob)={len(archive.content)}" in reads[0]


@pytest.mark.parametrize("field", ["manifest_json", "details_json"])
def test_text_budget_applies_in_sql_before_any_row_reaches_python(
    store: DemoStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, field: str,
) -> None:
    run, archive = _terminal(store, tmp_path)
    _put(store, run, archive)
    budget = 16
    monkeypatch.setattr(
        evidence_store,
        "_MAX_MANIFEST_BYTES" if field == "manifest_json" else "_MAX_AUDIT_DETAIL_BYTES",
        budget,
    )
    observed: list[Any] = []

    def check_row(cursor: sqlite3.Cursor, row: tuple[Any, ...]):
        names = [column[0] for column in cursor.description]
        if field in names:
            value = row[names.index(field)]
            observed.append(value)
            # Unlike a post-fetch len check, this fails if the SQLite driver
            # materializes the original oversized text before store validation.
            assert value is None or len(value.encode()) <= budget
        return sqlite3.Row(cursor, row)

    store._connection.row_factory = check_row
    try:
        with pytest.raises(EvidenceStoreError, match="evidence_(audit_)?corrupt"):
            if field == "manifest_json":
                store.get_evidence_status(run["id"], **SCOPE)
            else:
                store.export_evidence_audit(actor_id=ACTOR, **SCOPE)
    finally:
        store._connection.row_factory = sqlite3.Row
    assert observed and all(value is None for value in observed)


@pytest.mark.parametrize("code", ["bos_" + "a" * 43, "bow_" + "a" * 43])
def test_failure_code_cannot_be_used_to_persist_a_credential(
    store: DemoStore, tmp_path: Path, code: str,
) -> None:
    run, _ = _terminal(store, tmp_path)
    with pytest.raises(EvidenceStoreError, match="evidence_error_code_invalid"):
        store.record_evidence_failure(run_id=run["id"], attempt_count=1, code=code, **SCOPE)
    assert _audit(store) == []


@pytest.mark.parametrize("crash_point", ["before_commit", "after_commit"])
def test_real_process_death_preserves_atomic_seal_and_idempotent_recovery(
    store: DemoStore, tmp_path: Path, crash_point: str,
) -> None:
    run, archive = _terminal(store, tmp_path)
    archive_path = tmp_path / "candidate.zip"
    archive_path.write_bytes(archive.content)
    child = r'''
import hashlib, os, signal, sys
from pathlib import Path
from browserops_core.evidence import EvidenceArchive, verify_evidence_archive
from browserops_demo.store import DemoStore

database, source, artifact_dir, crash_point = sys.argv[1:]
store = DemoStore(database)
content = Path(source).read_bytes()
manifest = verify_evidence_archive(content)
archive = EvidenceArchive(content, manifest, hashlib.sha256(content).hexdigest())
if crash_point == "before_commit":
    audit = store._evidence_audit
    def crash(**kwargs):
        audit(**kwargs)
        # A real SIGKILL after both writes, before the connection commits.
        os.kill(os.getpid(), signal.SIGKILL)
    store._evidence_audit = crash
store.put_evidence_archive(
    run_id=manifest["run_id"], attempt_count=manifest["attempt_count"],
    artifact_dir=artifact_dir, workspace_id=manifest["workspace_id"],
    data_binding=manifest["data_binding"], archive=archive,
)
# Simulate a lost acknowledgement after the SQLite commit.
os.kill(os.getpid(), signal.SIGKILL)
'''
    completed = subprocess.run(
        [sys.executable, "-c", child, store.db_path, str(archive_path),
         run["artifact_dir"], crash_point],
        check=False, timeout=15, capture_output=True, text=True,
    )
    assert completed.returncode == -9, completed.stderr
    reopened = DemoStore(store.db_path)
    try:
        before = reopened.get_evidence_status(run["id"], **SCOPE)
        if crash_point == "before_commit":
            assert before["status"] == "not_captured"
            assert _audit(reopened) == []
        else:
            assert before["status"] == "ready"
            assert len(_audit(reopened)) == 1
        sealed = _put(reopened, run, archive)
        assert sealed["status"] == "ready" and len(_audit(reopened)) == 1
        metadata, contents = reopened.download_evidence(run["id"], actor_id=ACTOR, **SCOPE)
        assert contents == archive.content and metadata["archive_sha256"] == archive.sha256
        assert reopened.get_agent_run(run["id"]) == run
    finally:
        reopened.close()


def test_schema_rejects_null_expiry_even_without_immutability_trigger(
    store: DemoStore, tmp_path: Path,
) -> None:
    run, archive = _terminal(store, tmp_path)
    _put(store, run, archive)
    with sqlite3.connect(store.db_path) as db:
        db.execute("DROP TRIGGER immutable_evidence_archive")
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("UPDATE evidence_archives SET expires_at=NULL")


@pytest.mark.parametrize("column,value", [
    ("expires_at", None), ("expires_at", float("inf")), ("expires_at", "not-a-timestamp"),
    ("created_at", float("inf")), ("created_at", "not-a-timestamp"),
    ("retention_days", None), ("retention_days", 0), ("retention_days", 1.5),
    ("size_bytes", 1.5),
])
def test_corrupt_retention_metadata_yields_stable_error_not_type_error(
    store: DemoStore, tmp_path: Path, column: str, value: Any,
) -> None:
    run, archive = _terminal(store, tmp_path)
    _put(store, run, archive)
    with sqlite3.connect(store.db_path) as db:
        db.execute("DROP TRIGGER immutable_evidence_archive")
        db.execute("PRAGMA ignore_check_constraints=ON")
        db.execute(f"UPDATE evidence_archives SET {column}=?", (value,))
    with pytest.raises(EvidenceStoreError, match="evidence_corrupt"):
        _status(store)
    with pytest.raises(EvidenceStoreError, match="evidence_corrupt"):
        store.download_evidence(run["id"], actor_id=ACTOR, **SCOPE)
    assert _audit(store)[-1]["outcome"] == "denied"
