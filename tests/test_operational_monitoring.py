"""Operational snapshots use real SQLite state and live supervisor processes."""

from __future__ import annotations

import asyncio
import json
import os
import re
import signal
import sqlite3
import sys
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from threading import Event
from typing import Any

import pytest
from fastapi.testclient import TestClient

from browserops_agent import worker
from browserops_core.evidence import build_evidence_archive
from browserops_demo.app import create_app
from browserops_demo.identity import IdentityStore, SessionGrant
from browserops_demo.maintenance import MaintenanceError, MaintenanceLease
from browserops_demo.monitoring import presence_interval_from_env
from browserops_demo.operational_store import OperationalError
from browserops_demo.security import SecurityConfig
from browserops_demo.store import DemoStore
from browserops_demo.workspaces import WorkspaceContext, WorkspaceRegistry

ORIGIN = "http://127.0.0.1:3100"
PASSWORD = "operational-test-password-42"
ENDPOINTS = ("/api/ops/status", "/api/ops/ready", "/api/ops/metrics")
PRIVATE_TEXT = "PRIVATE-MONITORING-INSTRUCTION-DO-NOT-EXPORT"


@dataclass
class Environment:
    config: SecurityConfig
    identity: IdentityStore
    registry: WorkspaceRegistry
    alpha: WorkspaceContext
    beta: WorkspaceContext
    client: TestClient
    users: dict[str, dict[str, Any]]
    sessions: dict[str, SessionGrant] = field(default_factory=dict)

    def headers(self, actor: str = "admin", workspace: str = "alpha") -> dict[str, str]:
        if actor not in self.sessions:
            self.sessions[actor] = self.identity.login(actor, PASSWORD)
        return {
            "X-Workspace-ID": workspace,
            "Cookie": f"{self.config.cookie_name}={self.sessions[actor].token}",
        }

    def get(self, path: str = ENDPOINTS[0], actor: str = "admin", workspace: str = "alpha"):
        return self.client.get(path, headers=self.headers(actor, workspace))


@pytest.fixture
def environment(tmp_path: Path) -> Iterator[Environment]:
    config = SecurityConfig(data_dir=tmp_path / "control", public_origin=ORIGIN,
                            allow_insecure_http=True)
    identity = IdentityStore(config.identity_path)
    registry = WorkspaceRegistry(config, identity)
    alpha = registry.provision("alpha", "Alpha private workspace")
    beta = registry.provision("beta", "Beta private workspace")
    users = {}
    for actor, role in (
        ("admin", "admin"), ("backup_admin", "admin"),
        ("viewer", "viewer"), ("operator", "operator"), ("approver", "approver"),
    ):
        users[actor] = identity.create_user(actor, PASSWORD)
        for context in (alpha, beta):
            identity.set_membership(users[actor]["id"], context.id, role)
    try:
        with TestClient(create_app(config, identity, registry), base_url=ORIGIN) as client:
            yield Environment(config, identity, registry, alpha, beta, client, users)
    finally:
        registry.close()
        identity.close()


def _register(context: WorkspaceContext, worker_id: str = "private-supervisor-label") -> str:
    instance_id = uuid.uuid4().hex
    context.store.register_worker_presence(
        instance_id=instance_id, worker_id=worker_id,
        workspace_id=context.id, data_binding=context.data_binding, ttl_seconds=15,
    )
    return instance_id


def _enqueue(environment: Environment, number: int = 1, context=None) -> dict[str, Any]:
    context = context or environment.alpha
    task = {"task_id": f"MONITOR-{number}", "instruction": PRIVATE_TEXT,
            "goal": {"kind": "customer_lookup", "customer_id": "CUST-0005"}}
    return context.store.create_agent_run(
        run_id=f"RUN-MONITOR-{number}", task_id=task["task_id"], task_json=json.dumps(task),
        provider="fixture", idempotency_key=f"monitoring-{number}",
        workspace_id=context.id, submitted_by=environment.users["operator"]["id"],
    )[0]


def _terminal(environment: Environment, number: int) -> tuple[dict[str, Any], Path]:
    context = environment.alpha
    _enqueue(environment, number)
    record = context.store.claim_next_agent_run(
        f"RUN-MONITOR-{number}", worker_id="diagnostic-worker", lease_seconds=60,
    )
    assert record is not None
    directory = context.artifact_root / record["id"] / "attempt-001"
    directory.mkdir(parents=True)
    (directory / "worker-result.json").write_text('{"error_code":"worker_interrupted"}\n')
    assert context.store.set_agent_run_artifact_dir(
        record["id"], str(directory), worker_id=record["worker_id"],
        lease_token=record["lease_token"],
    )
    assert context.store.finish_agent_run(
        record["id"], "failed", None, "worker_interrupted",
        worker_id=record["worker_id"], lease_token=record["lease_token"],
    )
    current = context.store.get_agent_run(record["id"])
    assert current is not None
    return current, directory


def test_liveness_does_not_claim_workspace_or_worker_readiness(environment) -> None:
    assert environment.client.get("/health").json() == {
        "status": "ok", "service": "browserops-demo-saas",
    }
    response = environment.get("/api/ops/ready")
    assert response.status_code == 503
    assert response.json()["reasons"] == ["worker_missing"]
    assert response.json()["checks"]["browser_capability"] == "not_probed"
    assert environment.get().status_code == 200
    metrics = environment.get("/api/ops/metrics")
    assert metrics.status_code == 200
    assert "browserops_workspace_ready 0\n" in metrics.text


@pytest.mark.parametrize("endpoint", ENDPOINTS)
@pytest.mark.parametrize("actor", ("viewer", "operator", "approver"))
def test_only_workspace_administrators_read_operational_data(environment, endpoint, actor) -> None:
    response = environment.get(endpoint, actor)
    assert response.status_code == 403
    assert set(response.json()) == {"detail"}


@pytest.mark.parametrize("endpoint", ENDPOINTS)
def test_anonymous_requests_have_no_operational_access(environment, endpoint) -> None:
    response = environment.client.get(endpoint, headers={"X-Workspace-ID": "alpha"})
    assert response.status_code == 401


def test_worker_bearer_cannot_scrape_operational_data(environment) -> None:
    record = _enqueue(environment)
    context = environment.alpha
    run = context.store.claim_next_agent_run(
        record["id"], worker_id="monitor-bearer", lease_seconds=60,
    )
    token = environment.identity.issue_service_token(
        context.id, environment.users["operator"]["id"], context=context, run=run,
    )
    headers = {"Authorization": f"Bearer {token}", "X-Workspace-ID": context.id}
    assert environment.client.get("/api/workspace", headers=headers).status_code == 200
    for endpoint in ENDPOINTS:
        response = environment.client.get(endpoint, headers=headers)
        assert response.status_code == 403
        assert token not in response.text


def test_presence_survives_reopen_expires_and_stopped_instances_cannot_resume(
    environment, monkeypatch,
) -> None:
    context = environment.alpha
    instance_id = _register(context)
    second = DemoStore(context.database_path)
    try:
        assert second.operational_snapshot(
            workspace_id=context.id, data_binding=context.data_binding,
        )["workers"]["fresh"] == 1
        now = context.store._operations_now()
        monkeypatch.setattr(context.store, "_operations_now", lambda: now + 16)
        response = environment.get("/api/ops/ready")
        assert response.status_code == 503
        assert response.json()["reasons"] == ["worker_stale"]
        assert context.store.heartbeat_worker_presence(
            instance_id=instance_id, workspace_id=context.id, data_binding=context.data_binding,
        )
        assert environment.get("/api/ops/ready").status_code == 200
        assert context.store.stop_worker_presence(
            instance_id=instance_id, workspace_id=context.id, data_binding=context.data_binding,
        )
        assert not context.store.heartbeat_worker_presence(
            instance_id=instance_id, workspace_id=context.id, data_binding=context.data_binding,
        )
        assert environment.get("/api/ops/ready").json()["reasons"] == ["worker_stopped"]
        with pytest.raises(OperationalError, match="already_registered"):
            context.store.register_worker_presence(
                instance_id=instance_id, worker_id="same-worker",
                workspace_id=context.id, data_binding=context.data_binding, ttl_seconds=15,
            )
        _register(context)
        body = environment.get("/api/ops/ready").json()
        assert body["ready"] is True
        assert body["workers"]["fresh"] == body["workers"]["stopped"] == 1
    finally:
        second.close()


def test_metric_inventory_has_fixed_labels_and_selected_workspace_counts(environment) -> None:
    context = environment.alpha
    instance = _register(context)
    _register(context)  # Identical operator labels still represent two separate processes.
    _enqueue(environment)
    response = environment.get("/api/ops/metrics")
    assert response.headers["content-type"] == "text/plain; version=0.0.4; charset=utf-8"
    assert response.headers["cache-control"] == "no-store"
    assert response.text.endswith("\n")
    assert 'browserops_worker_processes{state="fresh"} 2\n' in response.text
    assert 'browserops_queue_runs{state="queued"} 1\n' in response.text
    for forbidden in (
        instance, "private-supervisor-label", "RUN-MONITOR", PRIVATE_TEXT,
        "Alpha private workspace", str(context.database_path),
        environment.sessions["admin"].token,
    ):
        assert forbidden not in response.text
    samples = [line for line in response.text.splitlines() if not line.startswith("#")]
    assert len(samples) <= 32
    assert len(samples) == len(set(line.split(" ")[0] for line in samples))
    assert all(re.fullmatch(
        r'browserops_[a-z_]+(?:\{state="[a-z_]+"\})? [0-9.e+]+', line
    ) for line in samples)
    beta = environment.get("/api/ops/metrics", workspace="beta")
    assert 'browserops_worker_processes{state="fresh"} 0\n' in beta.text
    assert 'browserops_queue_runs{state="queued"} 0\n' in beta.text


def test_queue_and_evidence_snapshot_matches_committed_lifecycle(environment, monkeypatch) -> None:
    context = environment.alpha
    store = context.store
    _register(context)
    for number in (1, 2):
        _enqueue(environment, number)
    claimed = store.claim_next_agent_run("RUN-MONITOR-2", worker_id="leased", lease_seconds=1)
    assert claimed is not None
    _terminal(environment, 3)
    failed, _ = _terminal(environment, 4)
    store.record_evidence_failure(
        run_id=failed["id"], attempt_count=1, workspace_id=context.id,
        data_binding=context.data_binding, code="evidence_capture_failed",
    )
    sealed, directory = _terminal(environment, 5)
    archive = build_evidence_archive(
        directory=directory, artifact_root=context.artifact_root, run=sealed,
        workspace_id=context.id, data_binding=context.data_binding,
    )
    store.put_evidence_archive(
        run_id=sealed["id"], attempt_count=1, artifact_dir=directory,
        workspace_id=context.id, data_binding=context.data_binding, archive=archive,
    )
    now = store._operations_now()
    monkeypatch.setattr(store, "_operations_now", lambda: now + 2)
    snapshot = environment.get().json()
    assert snapshot["queue"]["counts"]["queued"] == 1
    assert snapshot["queue"]["counts"]["running"] == 1
    assert snapshot["queue"]["expired_leases"] == 1
    assert snapshot["evidence"]["counts"] == {
        "ready": 1, "expired": 0, "failed": 1, "pruned": 0,
        "not_captured": 1, "not_available": 0,
    }
    assert snapshot["evidence"]["retained_bytes"] == len(archive.content)
    assert set(snapshot["warnings"]) == {
        "queue_expired_leases", "evidence_capture_failed", "evidence_not_captured",
    }
    later = now + 31 * 86400
    monkeypatch.setattr(store, "_operations_now", lambda: later)
    assert environment.get().json()["evidence"]["counts"]["expired"] == 1
    monkeypatch.setattr(store, "_evidence_now", lambda: later)
    store.prune_evidence(
        workspace_id=context.id, data_binding=context.data_binding,
        actor_id=environment.users["admin"]["id"], dry_run=False,
    )
    snapshot = environment.get().json()
    assert snapshot["evidence"]["counts"]["pruned"] == 1
    assert snapshot["evidence"]["retained_bytes"] == 0
    assert snapshot["queue"]["counts"]["failed"] == 3


def test_probe_updates_are_rolled_back_and_do_not_modify_business(environment) -> None:
    context = environment.alpha
    before = context.store.list_customers(), context.store.list_tickets()
    statements: list[str] = []
    context.store._connection.set_trace_callback(statements.append)
    try:
        assert environment.get().status_code == 200
    finally:
        context.store._connection.set_trace_callback(None)
    assert "UPDATE runtime_probe SET value=1-value WHERE singleton=1" in statements
    assert context.store._connection.execute("SELECT value FROM runtime_probe").fetchone()[0] == 0
    assert environment.identity._connection.execute(
        "SELECT value FROM identity_probe"
    ).fetchone()[0] == 0
    assert before == (context.store.list_customers(), context.store.list_tickets())
    assert not context.store._connection.in_transaction
    assert not environment.identity._connection.in_transaction


@pytest.mark.parametrize("database", ("identity", "workspace"))
@pytest.mark.parametrize("failure", ("readonly", "closed", "probe_missing", "trigger"))
def test_unavailable_or_unwritable_database_is_503_and_liveness_survives(
    environment, database, failure,
) -> None:
    headers = environment.headers()
    owner = environment.identity if database == "identity" else environment.alpha.store
    table = "identity_probe" if database == "identity" else "runtime_probe"
    connection = owner._connection
    if failure == "readonly":
        connection.execute("PRAGMA query_only=ON")
    elif failure == "closed":
        connection.close()
    elif failure == "probe_missing":
        with connection:
            connection.execute("DELETE FROM " + table)
    else:
        connection.execute(
            "CREATE TRIGGER rejected_probe BEFORE UPDATE ON " + table
            + " BEGIN SELECT RAISE(ABORT,'PRIVATE-CREDENTIAL-AND-PATH'); END"
        )
    try:
        for endpoint in ENDPOINTS:
            response = environment.client.get(endpoint, headers=headers)
            assert response.status_code == 503, response.text
            assert set(response.json()) == {"detail"}
            assert "PRIVATE" not in response.text
            assert str(environment.config.data_dir) not in response.text
        assert environment.client.get("/health").status_code == 200
        assert environment.client.get("/api/health").status_code == 200
    finally:
        if failure == "readonly":
            connection.execute("PRAGMA query_only=OFF")


@pytest.mark.parametrize("schema,version", (
    ("agent_queue", 4), ("approved_operations", 2), ("evidence_vault", 2),
))
def test_cold_incompatible_workspace_schema_is_503_and_failed_connections_close(
    environment, monkeypatch, schema, version,
) -> None:
    headers = environment.headers()
    path = environment.alpha.database_path
    environment.registry.close()
    with sqlite3.connect(path) as database:
        database.execute(
            "UPDATE browserops_schema_meta SET version=? WHERE name=?", (version, schema),
        )
    original_connect = sqlite3.connect
    opened: list[sqlite3.Connection] = []

    def tracked_connect(*args, **kwargs):
        connection = original_connect(*args, **kwargs)
        if args and str(args[0]) == str(path):
            opened.append(connection)
        return connection

    monkeypatch.setattr(sqlite3, "connect", tracked_connect)
    for endpoint in ENDPOINTS:
        response = environment.client.get(endpoint, headers=headers)
        assert response.status_code == 503, response.text
        assert response.json() == {"detail": "operations_workspace_unavailable"}
        assert "alpha" not in environment.registry._contexts
    assert len(opened) == len(ENDPOINTS)
    for connection in opened:
        with pytest.raises(sqlite3.ProgrammingError, match="closed"):
            connection.execute("SELECT 1")
    assert environment.client.get("/health").status_code == 200


@pytest.mark.parametrize("transition", ("logout", "demote", "remove", "password"))
def test_authority_is_rechecked_after_workspace_dependency(environment, monkeypatch, transition):
    headers = environment.headers()
    original = environment.registry.get

    def revoke_after_resolution(workspace_id):
        context = original(workspace_id)
        identity = environment.identity
        actor = environment.users["admin"]["id"]
        if transition == "logout":
            identity.logout(environment.sessions["admin"].token)
        elif transition == "demote":
            identity.set_membership(actor, workspace_id, "viewer")
        elif transition == "remove":
            identity.remove_membership(actor, workspace_id)
        else:
            identity.set_password("admin", PASSWORD + "-changed")
        return context

    monkeypatch.setattr(environment.registry, "get", revoke_after_resolution)
    response = environment.client.get("/api/ops/status", headers=headers)
    assert response.status_code == (401 if transition in {"logout", "password"} else 403)
    assert set(response.json()) == {"detail"}


def test_cross_connection_revocation_serializes_with_snapshot(environment, monkeypatch) -> None:
    entered, release, started, revoked = Event(), Event(), Event(), Event()
    original = environment.alpha.store.operational_snapshot
    headers = environment.headers()

    def paused(**kwargs):
        entered.set()
        assert release.wait(5)
        return original(**kwargs)

    monkeypatch.setattr(environment.alpha.store, "operational_snapshot", paused)
    independent = IdentityStore(environment.config.identity_path)

    def revoke():
        started.set()
        independent.set_membership(environment.users["admin"]["id"], "alpha", "viewer")
        revoked.set()

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            read = executor.submit(environment.client.get, ENDPOINTS[0], headers=headers)
            assert entered.wait(5)
            change = executor.submit(revoke)
            assert started.wait(5)
            try:
                assert not revoked.wait(0.1)
            finally:
                release.set()
            assert read.result(timeout=5).status_code == 200
            change.result(timeout=5)
        assert environment.client.get(ENDPOINTS[0], headers=headers).status_code == 403
    finally:
        release.set()
        independent.close()


def test_worker_inventory_capacity_is_serialized_across_connections(environment, monkeypatch):
    import browserops_demo.operational_store as operational_store

    monkeypatch.setattr(operational_store, "MAX_WORKER_REGISTRATIONS", 2)
    context = environment.alpha
    stores = [DemoStore(context.database_path) for _ in range(3)]

    def register(store):
        try:
            store.register_worker_presence(
                instance_id=uuid.uuid4().hex, worker_id="capacity-worker",
                workspace_id=context.id, data_binding=context.data_binding, ttl_seconds=15,
            )
            return "registered"
        except OperationalError as exception:
            return exception.code

    try:
        with ThreadPoolExecutor(max_workers=3) as executor:
            outcomes = list(executor.map(register, stores))
        assert sorted(outcomes) == [
            "registered", "registered", "worker_presence_capacity_exceeded",
        ]
        now = stores[0]._operations_now()
        monkeypatch.setattr(stores[0], "_operations_now", lambda: now + 16)
        assert register(stores[0]) == "registered"
        assert stores[0]._connection.execute(
            "SELECT count(*) FROM runtime_workers"
        ).fetchone()[0] == 2
    finally:
        for store in stores:
            store.close()


@pytest.mark.parametrize("value", ("nan", "inf", "-1", "0", "0.09", "61", "true"))
def test_presence_interval_is_finite_and_bounded(monkeypatch, value) -> None:
    monkeypatch.setenv("BROWSEROPS_WORKER_PRESENCE_INTERVAL_SECONDS", value)
    with pytest.raises(OperationalError, match="worker_presence_interval_invalid"):
        presence_interval_from_env()


def test_demo_mode_cannot_publish_authenticated_operational_metrics(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("BROWSEROPS_DEMO_DB_PATH", str(tmp_path / "demo.sqlite3"))
    with TestClient(create_app(SecurityConfig(mode="demo"))) as client:
        for endpoint in ENDPOINTS:
            assert client.get(endpoint).status_code == 403


async def _wait_until(predicate, timeout: float = 8) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() >= deadline:
            raise AssertionError("worker did not reach the expected monitoring state")
        await asyncio.sleep(0.02)


@pytest.mark.skipif(os.name != "posix", reason="POSIX supervisor signal behavior")
@pytest.mark.parametrize("termination", ("sigterm", "sigkill"))
async def test_real_idle_supervisor_heartbeats_then_stops_or_expires(environment, termination):
    context = environment.alpha
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "browserops_agent.worker", "--loop", "--workspace", context.id,
        "--worker-id", "operational-idle-worker",
        env=os.environ | {
            "BROWSEROPS_AUTH_MODE": "secure",
            "BROWSEROPS_DATA_DIR": str(environment.config.data_dir),
            "BROWSEROPS_PUBLIC_ORIGIN": ORIGIN,
            "BROWSEROPS_ALLOW_INSECURE_HTTP": "1",
            "BROWSEROPS_AGENT_POLL_SECONDS": "0.05",
            "BROWSEROPS_WORKER_PRESENCE_INTERVAL_SECONDS": "0.2",
        },
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        start_new_session=True,
    )

    def heartbeating() -> bool:
        with context.store._lock:
            row = context.store._connection.execute(
                "SELECT heartbeat_at-started_at FROM runtime_workers WHERE stopped_at IS NULL"
            ).fetchone()
            return row is not None and row[0] >= 0.35

    try:
        await _wait_until(heartbeating)
        assert environment.get("/api/ops/ready").status_code == 200
        process.send_signal(signal.SIGTERM if termination == "sigterm" else signal.SIGKILL)
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=5)
        assert stdout == b"" and stderr == b""
        if termination == "sigterm":
            assert process.returncode == 0
            response = environment.get("/api/ops/ready")
            assert response.status_code == 503
            assert response.json()["reasons"] == ["worker_stopped"]
        else:
            assert process.returncode == -signal.SIGKILL
            await _wait_until(
                lambda: environment.get("/api/ops/ready").json()["reasons"] == ["worker_stale"]
            )
        assert environment.get().json()["queue"]["counts"]["running"] == 0
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()


async def test_presence_failure_requests_bounded_worker_shutdown(environment, monkeypatch) -> None:
    context = environment.alpha
    instance_id = _register(context)
    stopped = asyncio.Event()
    finished = asyncio.Event()
    monkeypatch.setattr(context.store, "heartbeat_worker_presence", lambda **_: False)
    failed = await asyncio.wait_for(
        worker._watch_presence(context, instance_id, 0.1, finished, stopped), timeout=2,
    )
    assert failed is True and stopped.is_set()


def test_factory_closes_only_resources_it_owns(tmp_path) -> None:
    config = SecurityConfig(data_dir=tmp_path / "owned")
    application = create_app(config)
    with TestClient(application) as client:
        assert client.get("/health").status_code == 200
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        application.state.identity._connection.execute("SELECT 1")


@pytest.mark.parametrize("injected", (False, True))
@pytest.mark.parametrize("failure", ("registry", "static"))
def test_failed_factory_releases_owned_lease_even_with_retained_traceback(
    tmp_path, monkeypatch, injected, failure,
) -> None:
    import browserops_demo.app as app_module

    config = SecurityConfig(data_dir=tmp_path / "failed-factory")
    config.data_dir.mkdir()
    if failure == "registry":
        other = tmp_path / "untrusted-workspaces"
        other.mkdir()
        (config.data_dir / "workspaces").symlink_to(other, target_is_directory=True)
    else:
        def fail_static(**_kwargs):
            raise RuntimeError("static assets unavailable")

        monkeypatch.setattr(app_module, "StaticFiles", fail_static)
    identity = IdentityStore(config.identity_path) if injected else None
    held_exception = None
    try:
        try:
            create_app(config, identity=identity)
        except (ValueError, RuntimeError) as exception:
            held_exception = exception
        assert held_exception is not None and held_exception.__traceback__ is not None
        if identity is not None:
            assert identity._connection.execute("SELECT 1").fetchone()[0] == 1
            with pytest.raises(MaintenanceError, match="maintenance_busy"):
                MaintenanceLease(config.data_dir, exclusive=True, create=False)
            identity.close()
        with MaintenanceLease(config.data_dir, exclusive=True, create=False):
            assert held_exception.__traceback__ is not None
    finally:
        if identity is not None:
            identity.close()
