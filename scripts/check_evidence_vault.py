"""Cloud acceptance: real isolated execution, exported evidence, and a fresh restore.

Only synthetic fixture evidence and a small assertion report leave the temporary
workspace. Private SQLite snapshots used to prove restart persistence are removed
before exit and are never included in CI artifacts.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import secrets
import sqlite3
import tempfile
import zipfile
from contextlib import closing
from pathlib import Path
from typing import Any

import httpx
from fastapi.testclient import TestClient

from browserops_agent.benchmarks.workspace import BenchmarkWorkspace
from browserops_agent.contracts import AgentTask
from browserops_agent.worker import process_one_run
from browserops_core.evidence import verify_evidence_archive
from browserops_demo.app import create_app
from browserops_demo.evidence_lifecycle import reconcile_terminal_evidence
from browserops_demo.identity import IdentityStore
from browserops_demo.security import SecurityConfig
from browserops_demo.workspaces import WorkspaceRegistry


def _snapshot(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (
        closing(sqlite3.connect(source)) as original,
        closing(sqlite3.connect(destination)) as copy,
    ):
        original.backup(copy)
    destination.chmod(0o600)


def check(output: Path) -> int:
    output.mkdir(parents=True, exist_ok=False)
    report: dict[str, Any] = {
        "schema_version": 1,
        "check": "evidence_vault_acceptance",
        "commit": os.getenv("GITHUB_SHA"),
        "workflow_run_id": os.getenv("GITHUB_RUN_ID"),
        "provider": "fixture",
        "paid_model_calls": 0,
        "status": "running",
        "stage": "isolated_execution",
    }
    try:
        with tempfile.TemporaryDirectory(prefix="browserops-evidence-restore-") as recovery:
            restore = Path(recovery).resolve() / "data"
            password = secrets.token_urlsafe(32)
            run_id = "RUN-EVIDENCE-VAULT-001"
            with BenchmarkWorkspace() as workspace:
                original_root = workspace.root
                admin = workspace.identity.create_user("evidence-admin", password)
                viewer = workspace.identity.create_user("evidence-viewer", password)
                workspace.identity.set_membership(admin["id"], workspace.context.id, "admin")
                workspace.identity.set_membership(viewer["id"], workspace.context.id, "viewer")
                task = AgentTask.model_validate({
                    "task_id": "EVIDENCE-VAULT-ACCEPTANCE-001",
                    "instruction": "Read customer CUST-0005 and all of their support tickets.",
                    "goal": {"kind": "customer_support_overview", "customer_id": "CUST-0005"},
                })
                workspace.enqueue(task, run_id)
                outcome = process_one_run(
                    run_id=run_id, workspace_id=workspace.context.id, registry=workspace.registry
                )
                assert outcome is not None and outcome["status"] == "verified", outcome
                assert outcome["evidence"]["status"] == "ready", outcome["evidence"]
                assert workspace.business_sha256() == workspace.baseline_sha256
                report.update(
                    run_id=run_id,
                    business_snapshot_sha256=workspace.baseline_sha256,
                    business_unchanged=True,
                    terminal_status=outcome["status"],
                    stage="authenticated_http_export",
                )
                scope = {"X-Workspace-ID": workspace.context.id}
                with httpx.Client(base_url=workspace.origin, trust_env=False, timeout=20) as client:
                    login = client.post(
                        "/api/auth/login", headers={"Origin": workspace.origin},
                        json={"username": "evidence-admin", "password": password},
                    )
                    assert login.status_code == 200
                    downloaded = client.get(
                        f"/api/agent/runs/{run_id}/evidence/download", headers=scope
                    )
                    assert downloaded.status_code == 200
                    assert downloaded.headers["cache-control"] == "no-store"
                    assert downloaded.headers["x-content-type-options"] == "nosniff"
                    assert "attachment" in downloaded.headers["content-disposition"]
                    content = downloaded.content
                digest = hashlib.sha256(content).hexdigest()
                assert digest == downloaded.headers["x-evidence-sha256"]
                assert digest == outcome["evidence"]["archive_sha256"]
                manifest = verify_evidence_archive(content, digest)
                assert manifest["evidence_kind"] == "completed"
                assert manifest["journal_integrity"] == "complete"
                with zipfile.ZipFile(io.BytesIO(content)) as bundle:
                    isolation = json.loads(bundle.read("files/isolation-report.json"))
                assert isolation["requested"] == "bubblewrap" and isolation["enforced"] is True
                assert isolation["status"] == "launched"
                assert isolation["boundary"] == "chromium_process_tree"
                assert isolation["egress"] == "host_read_only_broker"
                profile = isolation["profile"]
                assert profile["backend"] == "bubblewrap" and profile["prepared"] is True
                assert profile["protected_path_checks"] is True
                assert profile["protected_paths_exposed"] is False
                assert set(profile["namespace_checks"]) == {
                    "user", "pid", "net", "ipc", "uts", "mnt"
                }
                assert all(
                    profile["namespace_checks"][name] is True
                    for name in ("user", "pid", "net", "ipc", "uts", "mnt")
                )
                (output / "verified-api.zip").write_bytes(content)
                (output / "manifest.json").write_text(
                    json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
                )
                report.update(
                    archive_sha256=digest, archive_bytes=len(content),
                    archive_file_count=len(manifest["files"]),
                    journal_events=manifest["journal_events"],
                    recorded_isolation="bubblewrap_six_namespaces",
                    stage="storage_reopen",
                )
                origin = workspace.origin
                workspace_id = workspace.context.id
                _snapshot(workspace.config.identity_path, restore / "identity.sqlite3")
                destination = restore / "workspaces" / workspace_id
                _snapshot(workspace.context.database_path, destination / "data.sqlite3")
                (destination / "artifacts").mkdir(mode=0o700)
            # The old application, worker connections, and original capture tree
            # have all gone. The restore contains only two SQLite backups and an
            # empty capture directory, demonstrating that ZIP bytes are durable.
            assert not original_root.exists()
            config = SecurityConfig(
                data_dir=restore, public_origin=origin, allow_insecure_http=True
            )
            identity = IdentityStore(config.identity_path)
            registry = WorkspaceRegistry(config, identity)
            try:
                context = registry.get(workspace_id)
                application = create_app(config, identity, registry)
                with TestClient(application, base_url=origin) as client:
                    grant = identity.login("evidence-admin", password)
                    headers = {
                        "Cookie": f"{config.cookie_name}={grant.token}",
                        "X-Workspace-ID": workspace_id,
                    }
                    writes = {**headers, "Origin": origin, "X-CSRF-Token": grant.csrf_token}
                    restored = client.get(
                        f"/api/agent/runs/{run_id}/evidence/download", headers=headers
                    )
                    assert restored.status_code == 200 and restored.content == content
                    verify_evidence_archive(restored.content, digest)
                    assert not list(context.artifact_root.iterdir())
                    report.update(
                        original_capture_deleted=True, fresh_application_download_equal=True,
                        stage="permissions_and_retention",
                    )
                    viewer_session = identity.login("evidence-viewer", password)
                    viewer_headers = {
                        **headers, "Cookie": f"{config.cookie_name}={viewer_session.token}"
                    }
                    assert client.get(
                        f"/api/agent/runs/{run_id}/evidence", headers=viewer_headers
                    ).status_code == 200
                    assert client.get(
                        f"/api/agent/runs/{run_id}/evidence/download", headers=viewer_headers
                    ).status_code == 403
                    original_expiry = outcome["evidence"]["expires_at"]
                    changed = client.put(
                        "/api/evidence/policy", headers=writes, json={"retention_days": 7}
                    )
                    assert changed.status_code == 200
                    assert changed.json()["policy"]["retention_days"] == 7
                    status = client.get(
                        f"/api/agent/runs/{run_id}/evidence", headers=headers
                    ).json()["evidence"]
                    assert status["expires_at"] == original_expiry
                    # An explicit fixture clock verifies logical expiry without
                    # claiming that 31 real days elapsed in this acceptance run.
                    real_clock = context.store._evidence_now
                    context.store._evidence_now = lambda: real_clock() + 31 * 86400
                    expired = client.get(
                        f"/api/agent/runs/{run_id}/evidence/download", headers=headers
                    )
                    assert expired.status_code == 410
                    preview = client.post(
                        "/api/evidence/prune", headers=writes, json={"dry_run": True, "limit": 1}
                    )
                    assert preview.status_code == 200 and preview.json()["count"] == 1
                    assert preview.json()["freed_bytes"] == 0
                    removed = client.post(
                        "/api/evidence/prune", headers=writes, json={"dry_run": False, "limit": 1}
                    )
                    assert removed.status_code == 200
                    assert removed.json()["count"] == 1 and removed.json()["freed_bytes"] == len(
                        content
                    )
                    pruned = client.get(
                        f"/api/agent/runs/{run_id}/evidence", headers=headers
                    ).json()["evidence"]
                    assert pruned["status"] == "pruned" and pruned["archive_sha256"] == digest
                    assert client.get(
                        f"/api/agent/runs/{run_id}/evidence/download", headers=headers
                    ).status_code == 410
                    assert reconcile_terminal_evidence(context, run_id)["status"] == "pruned"
                    saved_run = context.store.get_agent_run(run_id)
                    assert saved_run is not None and saved_run["status"] == "verified"
                    report.update(
                        viewer_download_status=403, expired_download_status=410,
                        pruned_download_status=410, existing_expiry_unchanged=True,
                        retention_fixture_clock_offset_days=31,
                        pruned_archive_bytes=removed.json()["freed_bytes"],
                        tombstone_preserved=True, reconcile_did_not_resurrect=True,
                        business_status_preserved=True, stage="audit_export",
                    )
                    events = []
                    after, through = 0, None
                    for _ in range(100):
                        params = {"after_id": after, "limit": 2}
                        if through is not None:
                            params["through_id"] = through
                        response = client.get(
                            "/api/evidence/audit/export", headers=headers, params=params
                        )
                        assert response.status_code == 200
                        page = response.json()
                        through = page["through_id"]
                        events.extend(page["items"])
                        if not page["has_more"]:
                            break
                        assert page["next_after_id"] > after
                        after = page["next_after_id"]
                    else:
                        raise AssertionError("audit export did not terminate")
                    identifiers = [event["id"] for event in events]
                    assert isinstance(through, int)
                    assert identifiers == sorted(set(identifiers))
                    assert all(identifier <= through for identifier in identifiers)
                    actions = {event["action"] for event in events}
                    assert {
                        "evidence.sealed", "evidence.download", "evidence.policy",
                        "evidence.prune_preview", "evidence.pruned", "evidence.prune",
                    } <= actions
                    downloads = [
                        event for event in events if event["action"] == "evidence.download"
                    ]
                    assert sum(event["outcome"] == "allowed" for event in downloads) == 2
                    assert {
                        event["code"] for event in downloads if event["outcome"] == "denied"
                    } == {
                        "evidence_expired", "evidence_pruned",
                    }
                    assert all(event["archive_sha256"] == digest for event in downloads)
                    (output / "audit.json").write_text(json.dumps({
                        "schema_version": 1, "workspace_id": workspace_id,
                        "through_id": through, "items": events,
                    }, indent=2, sort_keys=True) + "\n", encoding="utf-8")
                    report.update(
                        audit_event_count=len(events), audit_export_finite=True,
                        required_audit_actions_present=True,
                    )
            finally:
                registry.close()
                identity.close()
        report.update(status="passed", stage="complete", private_restore_removed=True)
        result = 0
    except Exception as exc:
        report.update(status="failed", error_code=getattr(exc, "code", type(exc).__name__))
        result = 1
    (output / "report.json").write_text(
        json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(json.dumps(report, sort_keys=True))
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output", type=Path, default=Path("artifacts/evidence-vault/acceptance")
    )
    return check(parser.parse_args().output)


if __name__ == "__main__":
    raise SystemExit(main())
