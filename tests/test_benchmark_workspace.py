"""Real HTTP and storage checks for the private benchmark fixture, without Chromium."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path

import httpx
import pytest

from browserops_agent.benchmarks.workspace import BenchmarkWorkspace, RequestGate
from browserops_agent.contracts import AgentTask
from browserops_agent.demo import DemoSandbox
from browserops_agent.grader import DemoReadOnlyGrader
from browserops_agent.worker import WorkerSettings


@pytest.mark.parametrize("ambient_mode", ["secure", "invalid-ambient-mode"])
def test_factory_imports_and_private_workspace_never_open_ambient_databases(
    tmp_path: Path, ambient_mode: str
) -> None:
    ambient_database = tmp_path / "ambient-demo" / "sentinel.sqlite3"
    ambient_data = tmp_path / "ambient-control"
    environment = dict(os.environ)
    environment.update(
        BROWSEROPS_AUTH_MODE=ambient_mode,
        BROWSEROPS_DEMO_DB_PATH=str(ambient_database),
        BROWSEROPS_DATA_DIR=str(ambient_data),
        BROWSEROPS_PUBLIC_ORIGIN="invalid-ambient-origin",
    )
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "\n".join(
                [
                    "import os",
                    "from pathlib import Path",
                    "from browserops_demo.store import DemoStore",
                    "from browserops_demo.app import create_app",
                    "from browserops_agent.benchmarks.workspace import BenchmarkWorkspace",
                    "database = Path(os.environ['BROWSEROPS_DEMO_DB_PATH'])",
                    "data = Path(os.environ['BROWSEROPS_DATA_DIR'])",
                    "assert not database.parent.exists() and not data.exists()",
                    "with BenchmarkWorkspace() as workspace:",
                    "    assert workspace.config.mode == 'secure'",
                    "    assert workspace.context.database_path.is_relative_to(workspace.root)",
                    "    assert workspace.business_sha256() == workspace.baseline_sha256",
                    "assert not workspace.root.exists()",
                    "assert not database.parent.exists() and not data.exists()",
                ]
            ),
        ],
        env=environment,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert not ambient_database.parent.exists()
    assert not ambient_data.exists()


def test_fresh_demo_sandbox_health_readiness_includes_a_seeded_grader_database(
    tmp_path: Path,
) -> None:
    # DemoSandbox starts a new interpreter and waits only for /health. The grader
    # must be able to capture all business tables before any API business read.
    with DemoSandbox(tmp_path / "fresh-demo") as demo:
        grader = DemoReadOnlyGrader(demo.database_path)
        baseline = grader.capture()
        customers = baseline.rows("customers")
        expected = next(row for row in customers if row["id"] == "CUST-0005")
        assert baseline.rows("tickets")
        assert baseline.rows("approvals") == baseline.rows("followups") == []
        with httpx.Client(base_url=demo.origin, trust_env=False, timeout=2) as client:
            response = client.get("/crm/customers/CUST-0005")
        assert response.status_code == 200
        assert response.json()["customer"] == expected
        assert grader.capture().sha256 == baseline.sha256


def _task() -> AgentTask:
    return AgentTask.model_validate(
        {
            "task_id": "BENCHMARK-WORKSPACE-001",
            "instruction": "Read the complete customer record for CUST-0005.",
            "goal": {"kind": "customer_lookup", "customer_id": "CUST-0005"},
        }
    )


def _headers(workspace: BenchmarkWorkspace) -> dict[str, str]:
    run_id = "RUN-CAPABILITY-" + uuid.uuid4().hex
    workspace.enqueue(_task(), run_id)
    run = workspace.context.store.claim_next_agent_run(
        run_id, worker_id="workspace-test", lease_seconds=30
    )
    assert run is not None
    token = workspace.identity.issue_service_token(
        workspace.context.id, workspace.actor["id"], context=workspace.context, run=run
    )
    return {"Authorization": "Bearer " + token, "X-Workspace-ID": workspace.context.id}


def test_workspace_is_private_ephemeral_and_worker_environment_cannot_select_paid_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("BROWSEROPS_AUTH_MODE", "demo")
    monkeypatch.setenv("BROWSEROPS_DATA_DIR", "/unrelated/existing/data")
    monkeypatch.setenv("BROWSEROPS_MODEL_API_KEY", "model-secret-canary")
    monkeypatch.setenv("BROWSEROPS_MODEL_BASE_URL", "https://outside.example")
    monkeypatch.setenv("OPENAI_API_KEY", "other-model-secret-canary")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://outside.example/v1")
    monkeypatch.setenv("AZURE_OPENAI_ENDPOINT", "https://outside.example/azure")
    monkeypatch.setenv("BROWSEROPS_AGENT_ALLOW_COMPATIBLE", "1")
    monkeypatch.setenv("BROWSEROPS_AGENT_ORIGIN", "https://unrelated.example")
    monkeypatch.setenv("BROWSEROPS_AGENT_ARTIFACT_DIR", "/unrelated/evidence")
    monkeypatch.setenv("https_proxy", "http://unrelated-proxy")
    monkeypatch.setenv("BROWSEROPS_CHROMIUM_EXECUTABLE", "/trusted/chrome-linux64/chrome")
    environment_before = hashlib.sha256(
        json.dumps(dict(os.environ), sort_keys=True).encode()
    ).digest()
    settings = WorkerSettings(
        lease_seconds=8,
        heartbeat_seconds=0.2,
        attempt_timeout_seconds=50,
        shutdown_seconds=2,
        poll_seconds=0.1,
    )
    with BenchmarkWorkspace() as workspace:
        root = workspace.root
        assert root.stat().st_mode & 0o777 == 0o700
        assert workspace.config.mode == "secure"
        assert workspace.context.database_path.is_relative_to(root)
        assert workspace.config.identity_path.is_relative_to(root)
        assert workspace.context.artifact_root.is_relative_to(root)
        environment = workspace.worker_environment(settings)
        assert environment["BROWSEROPS_AUTH_MODE"] == "secure"
        assert environment["BROWSEROPS_PUBLIC_ORIGIN"] == workspace.origin
        assert environment["BROWSEROPS_DATA_DIR"] == str(workspace.config.data_dir)
        assert environment["BROWSEROPS_ALLOW_INSECURE_HTTP"] == "1"
        assert environment["BROWSEROPS_AGENT_ALLOW_COMPATIBLE"] == "0"
        assert environment["BROWSEROPS_AGENT_TIMEOUT_SECONDS"] == "50"
        assert environment["BROWSEROPS_AGENT_LEASE_SECONDS"] == "8"
        assert environment["BROWSEROPS_AGENT_HEARTBEAT_SECONDS"] == "0.2"
        assert environment["BROWSEROPS_CHROMIUM_EXECUTABLE"] == "/trusted/chrome-linux64/chrome"
        assert environment.get("PATH") == os.environ.get("PATH")
        assert environment.get("HOME") == os.environ.get("HOME")
        for key in (
            "BROWSEROPS_MODEL_API_KEY",
            "BROWSEROPS_MODEL_BASE_URL",
            "OPENAI_API_KEY",
            "OPENAI_BASE_URL",
            "AZURE_OPENAI_ENDPOINT",
            "BROWSEROPS_AGENT_ORIGIN",
            "BROWSEROPS_AGENT_ARTIFACT_DIR",
            "https_proxy",
        ):
            assert key not in environment
        assert workspace.baseline_sha256 == workspace.business_sha256()
    assert not root.exists()
    assert hashlib.sha256(json.dumps(dict(os.environ), sort_keys=True).encode()).digest() == (
        environment_before
    )
    workspace.close()
    with pytest.raises(RuntimeError, match="not open"):
        workspace.worker_environment(settings)
    with pytest.raises(RuntimeError, match="cannot be reused"):
        workspace.__enter__()


def test_queue_provenance_is_real_and_fixture_only() -> None:
    with BenchmarkWorkspace() as workspace:
        record = workspace.enqueue(_task(), "RUN-BENCHMARK-001")
        assert record["status"] == "queued"
        assert record["provider"] == "fixture"
        assert record["workspace_id"] == workspace.context.id
        assert record["submitted_by"] == workspace.actor["id"]
        assert record["max_attempts"] == 3
        assert workspace.get_run(record["id"]) == record
        events = workspace.events(record["id"])
        assert len(events) == 1 and events[0]["kind"] == "queued"
        assert isinstance(events[0]["created_at"], float)
        assert workspace.business_sha256() == workspace.baseline_sha256
        with pytest.raises(ValueError, match="already been submitted"):
            workspace.enqueue(_task(), record["id"])
        with pytest.raises(ValueError, match="does not exist"):
            workspace.get_run("RUN-NOT-PRESENT")


async def test_real_secure_api_preserves_auth_binding_and_business_records() -> None:
    with BenchmarkWorkspace() as workspace:
        async with httpx.AsyncClient(
            base_url=workspace.origin, trust_env=False, timeout=2
        ) as client:
            denied = await client.get("/crm/customers/CUST-0005")
            assert denied.status_code == 401
            headers = _headers(workspace)
            binding = await client.get("/api/workspace", headers=headers)
            assert binding.status_code == 200
            assert binding.json()["id"] == workspace.context.id
            assert binding.json()["data_binding"] == workspace.context.data_binding
            response = await client.get("/crm/customers/CUST-0005", headers=headers)
            assert response.status_code == 200
            assert response.json()["customer"] == workspace.context.store.get_customer("CUST-0005")
        assert workspace.business_sha256() == workspace.baseline_sha256


async def test_gate_holds_only_selected_business_read_and_keeps_binding_responsive() -> None:
    with BenchmarkWorkspace() as workspace:
        reached = workspace.gate.arm("/crm/customers/CUST-0005")
        async with httpx.AsyncClient(
            base_url=workspace.origin, trust_env=False, timeout=3
        ) as client:
            headers = _headers(workspace)
            request = asyncio.create_task(client.get("/crm/customers/CUST-0005", headers=headers))
            try:
                assert await asyncio.to_thread(reached.wait, 2)
                assert not request.done()
                binding = await client.get("/api/workspace", headers=headers)
                other_customer = await client.get("/crm/customers/CUST-0006", headers=headers)
                assert binding.status_code == other_customer.status_code == 200
                token = headers["Authorization"].removeprefix("Bearer ")
                assert workspace.gate.take_service_token() == token
                assert workspace.gate.take_service_token() is None
                assert token not in repr(workspace.gate)
                assert not request.done()
            finally:
                workspace.gate.release()
            response = await asyncio.wait_for(request, timeout=2)
            assert response.status_code == 200
            assert not workspace.gate.timed_out.is_set()
        assert workspace.business_sha256() == workspace.baseline_sha256


async def test_gate_deadline_returns_explicit_failure_then_can_be_released() -> None:
    with BenchmarkWorkspace() as workspace:
        workspace.gate.arm("/crm/customers/CUST-0005", timeout_seconds=0.05)
        async with httpx.AsyncClient(
            base_url=workspace.origin, trust_env=False, timeout=2
        ) as client:
            headers = _headers(workspace)
            response = await client.get("/crm/customers/CUST-0005", headers=headers)
            assert response.status_code == 503
            assert response.json() == {"detail": "benchmark_gate_timeout"}
            assert workspace.gate.reached.is_set()
            assert workspace.gate.timed_out.is_set()
            workspace.gate.release()
            assert (
                await client.get("/crm/customers/CUST-0005", headers=headers)
            ).status_code == 200
        assert workspace.business_sha256() == workspace.baseline_sha256


async def test_close_releases_pending_http_read_and_removes_private_state() -> None:
    workspace = BenchmarkWorkspace().__enter__()
    root, thread = workspace.root, workspace._thread
    try:
        async with httpx.AsyncClient(
            base_url=workspace.origin, trust_env=False, timeout=5
        ) as client:
            reached = workspace.gate.arm("/crm/customers/CUST-0005")
            request = asyncio.create_task(
                client.get("/crm/customers/CUST-0005", headers=_headers(workspace))
            )
            assert await asyncio.to_thread(reached.wait, 2)
            started = time.monotonic()
            await asyncio.to_thread(workspace.close)
            assert time.monotonic() - started < 5
            assert (await request).status_code == 200
        assert thread is not None and not thread.is_alive()
        assert not root.exists()
    finally:
        workspace.close()


async def test_rearming_does_not_recapture_waiters_from_a_released_gate() -> None:
    gate = RequestGate()
    first_reached = gate.arm("/crm/customers/CUST-0005")

    async def send(_message):
        raise AssertionError("released gate must not send a response")

    first = asyncio.create_task(
        gate.wait({"type": "http", "method": "GET", "path": "/crm/customers/CUST-0005"}, send)
    )
    assert await asyncio.to_thread(first_reached.wait, 1)
    gate.release()
    second_reached = gate.arm("/tickets")
    try:
        assert await asyncio.wait_for(first, timeout=1)
        assert not second_reached.is_set()
    finally:
        gate.release()


@pytest.mark.parametrize(
    "path", ["/api/workspace", "/api/auth/session", "/", "/crm", "/tickets?x=1"]
)
def test_gate_rejects_identity_or_unreviewed_paths(path: str) -> None:
    with pytest.raises(ValueError, match="exact business-read path"):
        RequestGate().arm(path)


@pytest.mark.parametrize("timeout", [0, -1, True, float("nan"), float("inf"), 121])
def test_gate_rejects_unbounded_timeouts(timeout: float) -> None:
    with pytest.raises(ValueError, match="timeout"):
        RequestGate().arm("/tickets", timeout_seconds=timeout)


def test_partial_server_startup_failure_still_removes_private_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken_server(*_args, **_kwargs):
        raise RuntimeError("injected server startup failure")

    monkeypatch.setattr("browserops_agent.benchmarks.workspace.uvicorn.Server.run", broken_server)
    workspace = BenchmarkWorkspace()
    with pytest.raises(RuntimeError, match="failed to start"):
        workspace.__enter__()
    assert not workspace.root.exists()
    assert workspace._directory is None
    assert workspace._thread is None


def test_thread_creation_failure_still_closes_workspace_storage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken_start(_thread):
        raise RuntimeError("injected thread creation failure")

    monkeypatch.setattr(
        "browserops_agent.benchmarks.workspace.threading.Thread.start", broken_start
    )
    workspace = BenchmarkWorkspace()
    with pytest.raises(RuntimeError, match="thread creation failure"):
        workspace.__enter__()
    assert not workspace.root.exists()
    assert workspace._directory is None
    assert workspace._registry is None
    assert workspace._identity is None
