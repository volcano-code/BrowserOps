"""Evidence recovery never repeats an attempt or rewrites its business outcome."""

from __future__ import annotations

import asyncio
import json
import shutil
import sqlite3
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from browserops_agent import worker
from browserops_core.evidence import verify_evidence_archive
from browserops_demo import evidence_cli
from browserops_demo.evidence_lifecycle import reconcile_terminal_evidence
from browserops_demo.evidence_store import EvidenceStoreError
from browserops_demo.identity import IdentityStore
from browserops_demo.security import SecurityConfig
from browserops_demo.workspaces import WorkspaceContext, WorkspaceRegistry

TASK = {
    "task_id": "EVIDENCE-RECOVERY-001",
    "instruction": "Return the complete record for CUST-0005.",
    "goal": {"kind": "customer_lookup", "customer_id": "CUST-0005"},
}


@pytest.fixture
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple]:
    monkeypatch.delenv("BROWSEROPS_AGENT_ORIGIN", raising=False)
    config = SecurityConfig(
        data_dir=tmp_path / "control",
        public_origin="http://127.0.0.1:3100",
        allow_insecure_http=True,
    )
    identity = IdentityStore(config.identity_path)
    registry = WorkspaceRegistry(config, identity)
    context = registry.provision("alpha", "Alpha evidence")
    actor = identity.create_user("operator", "evidence-recovery-password-42")
    identity.set_membership(actor["id"], context.id, "operator")
    try:
        yield config, identity, registry, context, actor
    finally:
        registry.close()
        identity.close()


def enqueue(context: WorkspaceContext, actor: dict[str, Any]) -> dict[str, Any]:
    run, _ = context.store.create_agent_run(
        "RUN-EVIDENCE-RECOVERY", TASK["task_id"], json.dumps(TASK), "fixture",
        "evidence-recovery-idempotency", submitted_by=actor["id"], workspace_id=context.id,
    )
    return run


def terminal(context: WorkspaceContext, actor: dict[str, Any], status: str = "failed") -> dict:
    enqueue(context, actor)
    run = context.store.claim_next_agent_run(
        "RUN-EVIDENCE-RECOVERY", worker_id="evidence-host", lease_seconds=60
    )
    assert run is not None
    directory = context.artifact_root / run["id"] / "attempt-001"
    directory.mkdir(parents=True)
    assert context.store.set_agent_run_artifact_dir(
        run["id"], str(directory), worker_id=run["worker_id"], lease_token=run["lease_token"]
    )
    assert context.store.finish_agent_run(
        run["id"], status, None, "fixture_failed" if status == "failed" else None,
        worker_id=run["worker_id"], lease_token=run["lease_token"],
    )
    saved = context.store.get_agent_run(run["id"])
    assert saved is not None
    return saved


def test_reconcile_recovers_terminal_commit_then_survives_capture_deletion_and_reopen(
    workspace: tuple,
) -> None:
    config, identity, registry, context, actor = workspace
    run = terminal(context, actor)
    scope = {"workspace_id": context.id, "data_binding": context.data_binding}
    before = context.store.get_evidence_status(run["id"], **scope)
    assert before["status"] == "not_captured"
    sealed = reconcile_terminal_evidence(context, run["id"], expected_attempt=1)
    assert sealed["status"] == "ready" and sealed["evidence_kind"] == "diagnostic"
    metadata, content = context.store.download_evidence(run["id"], actor_id=actor["id"], **scope)
    verify_evidence_archive(content, metadata["archive_sha256"])
    shutil.rmtree(context.artifact_root / run["id"])
    assert reconcile_terminal_evidence(context, run["id"])["archive_sha256"] == metadata[
        "archive_sha256"
    ]
    registry.close()
    identity.close()
    reopened_identity = IdentityStore(config.identity_path)
    reopened = WorkspaceRegistry(config, reopened_identity)
    try:
        restored = reopened.get(context.id)
        restored_metadata, restored_bytes = restored.store.download_evidence(
            run["id"], actor_id=actor["id"], **scope
        )
        assert restored_bytes == content
        assert restored_metadata["archive_sha256"] == metadata["archive_sha256"]
        assert restored.store.get_agent_run(run["id"]) == run
    finally:
        reopened.close()
        reopened_identity.close()


def test_reconcile_never_seals_another_attempt_or_reruns_a_pending_task(workspace: tuple) -> None:
    _, _, _, context, actor = workspace
    run = enqueue(context, actor)
    assert reconcile_terminal_evidence(context, run["id"])["status"] in {
        "pending", "not_available"
    }
    with pytest.raises(EvidenceStoreError, match="evidence_stale_attempt"):
        reconcile_terminal_evidence(context, run["id"], expected_attempt=1)
    assert context.store.get_agent_run(run["id"]) == run


@pytest.mark.parametrize("fault", ["missing", "symlink", "credential", "fake_verified"])
def test_failed_capture_preserves_terminal_result_and_safe_error(workspace: tuple, fault: str):
    _, _, _, context, actor = workspace
    run = terminal(context, actor, "verified" if fault == "fake_verified" else "failed")
    directory = Path(run["artifact_dir"])
    if fault == "missing":
        directory.rmdir()
    elif fault == "symlink":
        alternate = context.artifact_root / "unregistered"
        directory.rename(alternate)
        directory.symlink_to(alternate, target_is_directory=True)
    elif fault == "credential":
        (directory / "worker-result.json").write_text(
            json.dumps({"error_code": "bow_" + "X" * 43})
        )
    result = reconcile_terminal_evidence(context, run["id"])
    assert result["status"] == "failed" and result["error_code"]
    assert "bow_" not in json.dumps(result) and str(directory) not in json.dumps(result)
    assert context.store.get_agent_run(run["id"]) == run


def test_quota_failure_is_recoverable_without_another_attempt(
    workspace: tuple, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, _, _, context, actor = workspace
    run = terminal(context, actor)
    real_put = context.store.put_evidence_archive

    def full(**_kwargs):
        raise EvidenceStoreError("evidence_quota_exceeded", 507)

    monkeypatch.setattr(context.store, "put_evidence_archive", full)
    failed = reconcile_terminal_evidence(context, run["id"])
    assert failed["status"] == "failed" and failed["error_code"] == "evidence_quota_exceeded"
    monkeypatch.setattr(context.store, "put_evidence_archive", real_put)
    assert reconcile_terminal_evidence(context, run["id"])["status"] == "ready"
    assert context.store.get_agent_run(run["id"]) == run


@pytest.mark.parametrize("cleanup_failure", [False, True])
async def test_supervisor_seals_diagnostics_after_child_shutdown_and_capability_revocation(
    workspace: tuple, monkeypatch: pytest.MonkeyPatch, cleanup_failure: bool,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _, identity, registry, context, actor = workspace
    run = enqueue(context, actor)
    children: list[asyncio.subprocess.Process] = []
    capabilities: list[str] = []
    original_issue = identity.issue_service_token

    def issue(*args, **kwargs):
        token = original_issue(*args, **kwargs)
        capabilities.append(token)
        return token

    def cleanup_error(*_args):
        raise sqlite3.OperationalError("private-cleanup-diagnostic-must-not-be-exported")

    monkeypatch.setattr(identity, "issue_service_token", issue)
    if cleanup_failure:
        monkeypatch.setattr(identity, "revoke_service_token", cleanup_error)

    async def child(_run, directory, _database):
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-c",
            "import json,sys; from pathlib import Path; "
            "(Path(sys.argv[1])/'worker-result.json').write_text("
            "json.dumps({'error_code':'fixture_child_failed'}))", str(directory),
            start_new_session=True,
        )
        children.append(process)
        return process

    real_put = context.store.put_evidence_archive

    def after_shutdown(**kwargs):
        assert children and children[0].returncode == 0
        with sqlite3.connect(identity.path) as database:
            assert database.execute("SELECT COUNT(*) FROM service_tokens").fetchone()[0] == int(
                cleanup_failure
            )
        return real_put(**kwargs)

    monkeypatch.setattr(worker, "_spawn_attempt", child)
    monkeypatch.setattr(context.store, "put_evidence_archive", after_shutdown)
    result = await worker.process_one_run_async(
        run_id=run["id"], workspace_id=context.id, registry=registry,
        settings=worker.WorkerSettings(lease_seconds=10, heartbeat_seconds=0.2),
    )
    assert result is not None and result["status"] == "failed"
    assert result["error_code"] == "fixture_child_failed"
    assert result["evidence"]["status"] == "ready"
    assert result["evidence"]["evidence_kind"] == "diagnostic"
    assert capabilities and identity.authenticate_service_token(
        capabilities[0], context=context
    ) is None
    diagnostic = capsys.readouterr().err
    if cleanup_failure:
        assert "service_token_cleanup_unavailable" in diagnostic
    assert "private-cleanup-diagnostic" not in diagnostic


def test_offline_cli_checks_hash_without_source_or_workspace(
    workspace: tuple, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _, _, _, context, actor = workspace
    run = terminal(context, actor)
    reconcile_terminal_evidence(context, run["id"])
    metadata, content = context.store.download_evidence(
        run["id"], workspace_id=context.id, data_binding=context.data_binding, actor_id=actor["id"]
    )
    archive = tmp_path / "download.zip"
    archive.write_bytes(content)
    shutil.rmtree(context.artifact_root)
    assert evidence_cli.main(["verify", str(archive), "--sha256", metadata["archive_sha256"]]) == 0
    assert json.loads(capsys.readouterr().out)["integrity"] == "valid"
    assert evidence_cli.main(["verify", str(archive), "--sha256", "0" * 64]) == 1
    assert "error_code" in json.loads(capsys.readouterr().err)
    archive.unlink()
    archive.symlink_to(context.database_path)
    assert evidence_cli.main(["verify", str(archive)]) == 1
    assert json.loads(capsys.readouterr().err)["error_code"] == "evidence_unavailable"


def test_reconcile_cli_has_no_effect_on_pending_run_and_limits_are_bounded(
    workspace: tuple, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    config, _, _, context, actor = workspace
    run = enqueue(context, actor)
    monkeypatch.setenv("BROWSEROPS_AUTH_MODE", "secure")
    options = ["reconcile", "--data-dir", str(config.data_dir), "--workspace", context.id]
    assert evidence_cli.main(options + ["--limit", "101"]) == 1
    assert "evidence_unavailable" in capsys.readouterr().err
    assert evidence_cli.main(options + ["--run-id", run["id"]]) == 0
    assert len(json.loads(capsys.readouterr().out)["items"]) == 1
    assert context.store.get_agent_run(run["id"]) == run
