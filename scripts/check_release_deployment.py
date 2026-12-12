"""Exercise the installed wheel through the shipped Linux systemd services.

This destructive fixture is restricted to a fresh GitHub Actions runner. It uses
only synthetic data, publishes an allowlist of evidence, and deletes its private
backup and identity databases. It does not deploy to an external environment.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import io
import json
import os
import secrets
import subprocess
import time
import zipfile
from pathlib import Path
from typing import Any

import httpx

import browserops_agent
import browserops_browser
import browserops_core
import browserops_demo
from browserops_core.evidence import verify_evidence_archive

PREFIX = Path("/opt/browserops")
STATE = Path("/var/lib/browserops")
DATA = STATE / "data"
BACKUP = STATE / "release-backup"
ENV_FILE = Path("/etc/browserops/browserops.env")
PYTHON = PREFIX / "venv/bin/python"
API = "browserops-api.service"
WORKER = "browserops-worker@operations.service"
ORIGIN = "http://127.0.0.1:3100"
SCOPE = {"X-Workspace-ID": "operations"}
ENVIRONMENT = {
    "BROWSEROPS_AUTH_MODE": "secure",
    "BROWSEROPS_DATA_DIR": str(DATA),
    "BROWSEROPS_PUBLIC_ORIGIN": ORIGIN,
    "BROWSEROPS_AGENT_ORIGIN": ORIGIN,
    "BROWSEROPS_ALLOW_INSECURE_HTTP": "1",
    "BROWSEROPS_DEMO_HOST": "127.0.0.1",
    "BROWSEROPS_DEMO_PORT": "3100",
    "BROWSEROPS_DEMO_RELOAD": "false",
    "BROWSEROPS_AGENT_ALLOW_COMPATIBLE": "0",
    "BROWSEROPS_WORKER_PRESENCE_INTERVAL_SECONDS": "0.5",
    "BROWSEROPS_AGENT_POLL_SECONDS": "0.1",
    "PLAYWRIGHT_BROWSERS_PATH": str(PREFIX / "browsers"),
    "PYTHONUNBUFFERED": "1",
}


class CheckFailure(RuntimeError):
    """A stable, deliberately non-sensitive acceptance failure."""


def require(condition: bool, code: str) -> None:
    if not condition:
        raise CheckFailure(code)


def command(
    arguments: list[str], *, stdin: str | None = None, expected: int = 0, timeout: int = 60
) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        arguments, input=stdin, capture_output=True, text=True, timeout=timeout, check=False
    )
    require(result.returncode == expected, f"command_exit_mismatch_{Path(arguments[0]).name}")
    return result


def host_cli(*arguments: str, stdin: str | None = None, expected: int = 0) -> dict[str, Any]:
    result = command(
        [
            "sudo", "-u", "browserops", "env",
            *(f"{key}={value}" for key, value in ENVIRONMENT.items()),
            str(PYTHON), "-I", "-m", *arguments,
        ],
        stdin=stdin, expected=expected,
    )
    if arguments[0] == "browserops_demo.backup_cli":
        return json.loads(result.stdout if expected == 0 else result.stderr)
    return {}


def service(action: str, unit: str) -> None:
    command(["sudo", "systemctl", action, unit])


def check_service_identity() -> None:
    expected_uid = int(command(["id", "-u", "browserops"]).stdout)
    for unit in (API, WORKER):
        pid = int(command(["sudo", "systemctl", "show", "--property=MainPID",
                           "--value", unit]).stdout)
        require(pid > 0, "service_main_process_missing")
        fields = dict(line.split(":", 1) for line in Path(f"/proc/{pid}/status").read_text()
                      .splitlines() if ":" in line)
        require(int(fields["Uid"].split()[1]) == expected_uid, "service_uid_mismatch")
        require(fields["NoNewPrivs"].strip() == "1", "service_no_new_privileges_missing")
        require(all(int(fields[key].strip(), 16) == 0 for key in ("CapEff", "CapBnd", "CapAmb")),
                "service_capabilities_present")
        require(os.readlink(f"/proc/{pid}/cwd") == str(STATE), "service_cwd_mismatch")
        arguments = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\x00")
        require(arguments[0].decode().startswith(str(PREFIX / "venv/bin") + "/"),
                "service_interpreter_outside_install")


def wait_for(callback, code: str, *, seconds: float = 45) -> Any:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            value = callback()
            if value:
                return value
        except httpx.TransportError:
            pass
        time.sleep(0.1)
    raise CheckFailure(code)


def write_json(path: Path, value: Any) -> None:
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def login(client: httpx.Client, username: str, password: str) -> dict[str, str]:
    response = client.post(
        "/api/auth/login", headers={"Origin": ORIGIN},
        json={"username": username, "password": password},
    )
    require(response.status_code == 200, "login_failed")
    return {**SCOPE, "Origin": ORIGIN, "X-CSRF-Token": response.json()["csrf_token"]}


def ops(client: httpx.Client, *, ready: bool | None = None) -> dict[str, Any] | None:
    response = client.get("/api/ops/status", headers=SCOPE)
    if response.status_code != 200:
        return None
    payload = response.json()
    if ready is not None and payload["ready"] is not ready:
        return None
    return payload


def business_digest(client: httpx.Client) -> str:
    snapshot = {}
    for route in ("/crm/customers", "/tickets"):
        response = client.get(route, headers=SCOPE)
        require(response.status_code == 200, "business_read_failed")
        snapshot[route] = response.json()
    return hashlib.sha256(json.dumps(snapshot, sort_keys=True).encode()).hexdigest()


def submit(client: httpx.Client, writes: dict[str, str], suffix: str) -> str:
    response = client.post(
        "/api/agent/runs", headers={**writes, "Idempotency-Key": f"release-{suffix}"},
        json={
            "provider": "fixture",
            "task": {
                "task_id": f"RELEASE-{suffix}",
                "instruction": "Read customer CUST-0005 and all linked support tickets.",
                "goal": {"kind": "customer_support_overview", "customer_id": "CUST-0005"},
            },
        },
    )
    require(response.status_code == 202, "submission_failed")
    return response.json()["run"]["id"]


def completed_archive(client: httpx.Client, run_id: str) -> tuple[bytes, dict[str, Any]]:
    def complete():
        response = client.get(f"/api/agent/runs/{run_id}", headers=SCOPE)
        require(response.status_code == 200, "run_unavailable")
        status = response.json()["run"]["status"]
        require(status not in {"failed", "cancelled"}, "task_failed")
        evidence = client.get(f"/api/agent/runs/{run_id}/evidence", headers=SCOPE)
        require(evidence.status_code == 200, "evidence_metadata_unavailable")
        return status == "verified" and evidence.json()["evidence"]["status"] == "ready"

    wait_for(complete, "task_completion_timeout", seconds=90)
    response = client.get(f"/api/agent/runs/{run_id}/evidence/download", headers=SCOPE)
    require(response.status_code == 200, "evidence_download_failed")
    content = response.content
    digest = hashlib.sha256(content).hexdigest()
    require(digest == response.headers["x-evidence-sha256"], "download_digest_mismatch")
    manifest = verify_evidence_archive(content, digest)
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        isolation = json.loads(archive.read("files/isolation-report.json"))
    require(isolation["enforced"] is True, "browser_not_isolated")
    require(isolation["status"] == "launched", "browser_not_launched")
    namespaces = isolation["profile"]["namespace_checks"]
    require(
        set(namespaces) == {"user", "pid", "net", "mnt", "ipc", "uts"}
        and all(value is True for value in namespaces.values()),
        "namespace_profile_mismatch",
    )
    return content, manifest


def check(output: Path, wheel: Path) -> int:
    require(os.getenv("GITHUB_ACTIONS") == "true", "fresh_github_runner_required")
    require(os.getenv("BROWSEROPS_RELEASE_FIXTURE") == "1", "release_fixture_opt_in_required")
    require(Path.cwd() == STATE, "outside_repository_working_directory_required")
    require(not DATA.exists() and not BACKUP.exists(), "fixture_data_already_exists")
    output.mkdir(parents=True, exist_ok=True)
    report: dict[str, Any] = {
        "schema_version": 1, "check": "installed_systemd_release",
        "commit": os.getenv("GITHUB_SHA"), "workflow_run_id": os.getenv("GITHUB_RUN_ID"),
        "provider": "fixture", "paid_model_calls": 0,
        "status": "running", "stage": "installed_package",
    }
    owned_fixture = False
    try:
        for package in (browserops_core, browserops_demo, browserops_agent, browserops_browser):
            require(
                Path(str(package.__file__)).resolve().is_relative_to(PREFIX / "venv"),
                "source_tree_import_detected",
            )
        installed = importlib.metadata.distribution("browserops")
        direct = json.loads(installed.read_text("direct_url.json") or "{}")
        digest = hashlib.sha256(wheel.read_bytes()).hexdigest()
        require(not direct.get("dir_info", {}).get("editable"), "editable_install_detected")
        require(direct.get("archive_info", {}).get("hashes", {}).get("sha256") == digest,
                "installed_wheel_digest_mismatch")
        report.update(wheel_sha256=digest, version=installed.version, editable=False)
        write_json(output / "installed-manifest.json", {
            "version": installed.version, "wheel_sha256": digest,
            "module_imports_inside_installed_venv": True,
            "working_directory_outside_repository": True,
            "entry_points": sorted(ep.name for ep in installed.entry_points),
        })
        config = "\n".join(f"{key}={value}" for key, value in ENVIRONMENT.items()) + "\n"
        command(["sudo", "tee", str(ENV_FILE)], stdin=config)
        command(["sudo", "chmod", "0640", str(ENV_FILE)])
        command(["sudo", "chown", "root:browserops", str(ENV_FILE)])
        owned_fixture = True
        password = secrets.token_urlsafe(32)
        for username in ("release-admin", "release-viewer"):
            host_cli("browserops_demo.auth_cli", "user-create", username,
                     "--password-stdin", stdin=password + "\n")
        host_cli("browserops_demo.auth_cli", "workspace-create", "operations",
                 "--name", "Release fixture", "--owner", "release-admin")
        host_cli("browserops_demo.auth_cli", "member-set", "operations",
                 "release-viewer", "viewer")
        host_userns_limit = Path("/proc/sys/user/max_user_namespaces")
        initial_limit = host_userns_limit.read_bytes()
        report["stage"] = "systemd_start_and_queue"
        service("start", API)
        with httpx.Client(base_url=ORIGIN, trust_env=False, timeout=10) as client:
            wait_for(lambda: client.get("/health").status_code == 200, "api_start_timeout")
            require(client.get("/api/ops/status").status_code == 401, "anonymous_ops_allowed")
            writes = login(client, "release-admin", password)
            require(client.get("/").status_code == 200, "workbench_missing")
            for asset in ("app.js", "styles.css"):
                require(client.get(f"/static/{asset}").status_code == 200, "static_asset_missing")
            require(client.get("/api/ops/ready", headers=SCOPE).status_code == 503,
                    "workerless_readiness_incorrect")
            baseline = business_digest(client)
            run_id = submit(client, writes, "BEFORE-RESTORE")
            queued = ops(client)
            require(queued is not None and queued["queue"]["counts"]["queued"] == 1,
                    "queue_backlog_not_reported")
            busy = host_cli("browserops_demo.backup_cli", "backup", "--data-dir", str(DATA),
                            "--output", str(BACKUP), expected=1)
            require(busy["error_code"] == "maintenance_busy", "live_api_backup_not_blocked")
            service("start", WORKER)
            wait_for(lambda: ops(client, ready=True), "worker_readiness_timeout")
            check_service_identity()
            before, manifest = completed_archive(client, run_id)
            (output / "before-restore.zip").write_bytes(before)
            report.update(
                run_id=run_id, archive_sha256=hashlib.sha256(before).hexdigest(),
                archive_bytes=len(before), journal_events=manifest["journal_events"],
                systemd_isolated_task_verified=True, live_api_backup_blocked=True,
                service_user_verified=True, service_no_new_privileges=True,
                service_capability_sets_empty=True,
                service_cwd_and_interpreter_verified=True,
            )
            def ready_metrics():
                response = client.get("/api/ops/metrics", headers=SCOPE)
                return (response if response.status_code == 200
                        and "browserops_workspace_ready 1" in response.text else None)

            metrics = wait_for(ready_metrics, "ready_metric_missing", seconds=15)
            require("version=0.0.4" in metrics.headers["content-type"], "metrics_format_invalid")
            require("browserops_evidence_retained_bytes " in metrics.text,
                    "evidence_metric_missing")
            require(all(value not in metrics.text for value in (run_id, password, "CUST-0005")),
                    "high_cardinality_metric_content")
            (output / "ready-metrics.prom").write_text(metrics.text, encoding="utf-8")
            ready_status = wait_for(lambda: ops(client, ready=True), "ready_snapshot_unavailable")
            require(ready_status["queue"]["counts"]["verified"] == 1,
                    "verified_count_mismatch")
            require(ready_status["evidence"]["retained_bytes"] == len(before),
                    "retained_bytes_mismatch")
            require(client.get("/api/ops/ready", headers=SCOPE).status_code == 200,
                    "healthy_readiness_incorrect")
            write_json(output / "ready-status.json", ready_status)
            with httpx.Client(base_url=ORIGIN, trust_env=False, timeout=10) as viewer:
                login(viewer, "release-viewer", password)
                for route in ("status", "ready", "metrics"):
                    require(viewer.get(f"/api/ops/{route}", headers=SCOPE).status_code == 403,
                            "viewer_ops_access_allowed")
            report["stage"] = "worker_liveness_failure"
            # Disable automatic restart only for this deliberate fault. The
            # installed unit's normal Restart=on-failure remains unchanged.
            override = Path("/run/systemd/system") / f"{WORKER}.d"
            command(["sudo", "mkdir", "-p", str(override)])
            command(["sudo", "tee", str(override / "fault.conf")],
                    stdin="[Service]\nRestart=no\n")
            command(["sudo", "systemctl", "daemon-reload"])
            command(["sudo", "systemctl", "kill", "--kill-whom=all", "--signal=SIGKILL", WORKER])
            stale = wait_for(
                lambda: (value if (value := ops(client, ready=False))
                         and value["workers"]["stale"] >= 1 else None),
                "crashed_worker_not_stale", seconds=10,
            )
            require(client.get("/api/ops/ready", headers=SCOPE).status_code == 503,
                    "stale_worker_ready_allowed")
            write_json(output / "stale-status.json", stale)
            report["crashed_worker_degrades_readiness"] = True
            service("start", WORKER)
            wait_for(lambda: ops(client, ready=True), "replacement_worker_not_ready")
            service("stop", API)
            busy = host_cli("browserops_demo.backup_cli", "backup", "--data-dir", str(DATA),
                            "--output", str(BACKUP), expected=1)
            require(busy["error_code"] == "maintenance_busy", "idle_worker_backup_not_blocked")
            report["idle_worker_backup_blocked"] = True
            service("stop", WORKER)
            report["stage"] = "offline_backup_restore"
            backup = host_cli("browserops_demo.backup_cli", "backup", "--data-dir", str(DATA),
                              "--output", str(BACKUP))
            digest = backup["manifest_sha256"]
            verified = host_cli("browserops_demo.backup_cli", "verify", str(BACKUP),
                                "--manifest-sha256", digest)
            require(verified["status"] == "passed", "backup_verification_failed")
            mismatch = host_cli("browserops_demo.backup_cli", "verify", str(BACKUP),
                                "--manifest-sha256", "0" * 64, expected=1)
            require(mismatch["status"] == "failed", "wrong_backup_digest_accepted")
            command(["sudo", "-u", "browserops", str(PYTHON), "-I", "-c",
                     "import shutil; shutil.rmtree('/var/lib/browserops/data')"])
            restored = host_cli("browserops_demo.backup_cli", "restore", str(BACKUP),
                                "--data-dir", str(DATA), "--manifest-sha256", digest)
            require(restored["status"] == "passed", "restore_failed")
            require(restored["revoked_sessions"] >= 2, "restored_sessions_not_revoked")
            require(restored["reset_worker_registrations"] >= 2,
                    "old_worker_registrations_not_cleared")
            report.update(
                backup_manifest_sha256=digest, backup_database_count=backup["database_count"],
                restored_sessions_revoked=restored["revoked_sessions"],
                reset_worker_registrations=restored["reset_worker_registrations"],
                original_data_directory_deleted=True,
            )
            service("start", API)
            wait_for(lambda: client.get("/health").status_code == 200, "restored_api_not_alive")
            require(client.get("/api/auth/session").status_code == 401,
                    "old_session_survived_restore")
            writes = login(client, "release-admin", password)
            restored_status = ops(client, ready=False)
            require(restored_status is not None
                    and sum(restored_status["workers"][state]
                            for state in ("fresh", "stale", "stopped")) == 0
                    and restored_status["reasons"] == ["worker_missing"],
                    "restored_worker_presence_incorrect")
            after, _ = completed_archive(client, run_id)
            require(before == after, "restored_archive_changed")
            (output / "after-restore.zip").write_bytes(after)
            require(business_digest(client) == baseline, "restored_business_changed")
            report.update(fresh_application_download_equal=True, business_unchanged=True,
                          old_session_denied=True, viewer_monitoring_denied=True)
            report["stage"] = "post_restore_execution"
            service("start", WORKER)
            wait_for(lambda: ops(client, ready=True), "restored_worker_not_ready")
            new_run = submit(client, writes, "AFTER-RESTORE")
            new_content, _ = completed_archive(client, new_run)
            (output / "post-restore-task.zip").write_bytes(new_content)
            require(business_digest(client) == baseline, "post_restore_business_changed")
            require(host_userns_limit.read_bytes() == initial_limit, "host_userns_limit_changed")
            report.update(post_restore_task_verified=True, host_userns_limit_unchanged=True)
        report.update(status="passed", stage="complete")
        return 0
    except Exception as exc:
        report.update(status="failed", error_code=(str(exc) if isinstance(exc, CheckFailure)
                                                  else type(exc).__name__))
        return 1
    finally:
        if owned_fixture:
            stopped = True
            for unit in (WORKER, API):
                try:
                    stopped &= subprocess.run(
                        ["sudo", "systemctl", "stop", unit], capture_output=True,
                        timeout=45, check=False,
                    ).returncode == 0
                except (OSError, subprocess.TimeoutExpired):
                    stopped = False
            removed = False
            if stopped:
                try:
                    removed = subprocess.run(
                        ["sudo", "-u", "browserops", str(PYTHON), "-I", "-c",
                         "import pathlib,shutil; "
                         "paths=[pathlib.Path('/var/lib/browserops/data'),"
                         "pathlib.Path('/var/lib/browserops/release-backup')]; "
                         "[shutil.rmtree(p) for p in paths if p.exists()]; "
                         "assert not any(p.exists() for p in paths)"],
                        capture_output=True, timeout=30, check=False,
                    ).returncode == 0
                except (OSError, subprocess.TimeoutExpired):
                    removed = False
            report["private_fixture_removed"] = removed
            if not removed:
                report.update(status="failed", error_code="private_fixture_cleanup_failed")
        write_json(output / "report.json", report)
        print(json.dumps(report, indent=2, sort_keys=True))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--wheel", type=Path, required=True)
    arguments = parser.parse_args()
    output, wheel = arguments.output.resolve(), arguments.wheel.resolve()
    require(os.getenv("GITHUB_ACTIONS") == "true", "fresh_github_runner_required")
    require(os.getenv("BROWSEROPS_RELEASE_FIXTURE") == "1", "release_fixture_opt_in_required")
    os.chdir(STATE)
    code = check(output, wheel)
    report = json.loads((output / "report.json").read_text())
    return code if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
