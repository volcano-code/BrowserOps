"""Real Chromium isolation boundaries and the secure worker's host-side verifier.

The hostile probes create a second, unguarded context in the same browser. They
therefore do not rely on ControlledBrowserSession's URL, HTTP or WebSocket hooks.
The matching unisolated Chromium control proves that each canary is reachable
when the kernel boundary is absent. No external service or paid model is used.
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import sqlite3
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
import uvicorn
from fastapi import FastAPI, Request, WebSocket
from fastapi.responses import HTMLResponse
from playwright.async_api import Browser, ConsoleMessage, Page, Route, async_playwright
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import WebSocket as PlaywrightWebSocket

from browserops_agent.grader import DemoReadOnlyGrader
from browserops_agent.trace import verify_journal
from browserops_agent.worker import WorkerSettings, process_one_run_async
from browserops_browser import BrowserAction, ControlledBrowserSession
from browserops_browser.policy import ReadEndpoint, ReadOnlyBrowserPolicy
from browserops_browser.sandbox import BrowserIsolationUnavailable, BubblewrapBrowserLaunch
from browserops_demo.app import create_app
from browserops_demo.identity import IdentityStore
from browserops_demo.security import SecurityConfig
from browserops_demo.workspaces import WorkspaceContext, WorkspaceRegistry

_HOST_SECRET = "isolation-host-only-secret-49b365c4"
_SERVICE_TOKEN = "fixture-service-capability-732bc60f"
_TASK = {
    "task_id": "ISOLATED-WORKER-001",
    "instruction": "Return the complete record for CUST-0005.",
    "goal": {"kind": "customer_lookup", "customer_id": "CUST-0005"},
}


def _save_fact(name: str, facts: dict[str, object]) -> None:
    directory = Path("artifacts/isolation")
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{name}.json").write_text(json.dumps(facts, indent=2, sort_keys=True) + "\n")


def _isolation_report(directory: Path, *, launched: bool) -> dict[str, Any]:
    report = json.loads((directory / "isolation-report.json").read_text())
    assert report["requested"] == "bubblewrap"
    assert report["enforced"] is launched
    assert report["status"] == ("launched" if launched else "failed")
    assert report["boundary"] == "chromium_process_tree"
    assert report["egress"] == "host_read_only_broker"
    return report


@contextmanager
def _serve(app: FastAPI, listener: socket.socket | None = None) -> Iterator[str]:
    listener = listener or socket.socket()
    if listener.getsockname()[1] == 0:
        listener.bind(("127.0.0.1", 0))
    origin = f"http://127.0.0.1:{listener.getsockname()[1]}"
    server = uvicorn.Server(uvicorn.Config(app, log_level="error", access_log=False))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 10
        while not server.started and thread.is_alive() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert server.started, "isolation canary server did not start"
        yield origin
    finally:
        server.should_exit = True
        thread.join(timeout=5)
        listener.close()


@pytest.fixture
async def isolation_executable() -> str:
    """Only known platform unavailability may skip, never an actual browser failure."""
    async with async_playwright() as playwright:
        executable = (
            os.environ.get("BROWSEROPS_CHROMIUM_EXECUTABLE")
            or playwright.chromium.executable_path
        )
    launch = BubblewrapBrowserLaunch(executable)
    try:
        launch.prepare()
    except BrowserIsolationUnavailable as exc:
        if os.environ.get("BROWSEROPS_REQUIRE_ISOLATION") == "1":
            pytest.fail(f"required browser isolation is unavailable: {exc}")
        pytest.skip(f"browser isolation is unavailable on this host: {exc}")
    finally:
        launch.close()
    return executable


@dataclass
class Canary:
    origin: str
    requests: list[dict[str, str]]


@pytest.fixture
def canary() -> Iterator[Canary]:
    app = FastAPI()
    requests: list[dict[str, str]] = []

    @app.get("/")
    def index(request: Request) -> HTMLResponse:
        requests.append({
            "method": request.method,
            "path": request.url.path,
            "authorization": request.headers.get("authorization", ""),
            "workspace": request.headers.get("x-workspace-id", ""),
            "cookie": request.headers.get("cookie", ""),
        })
        return HTMLResponse(
            '<!doctype html><link rel="icon" href="data:,"><body>'
            '<h1 id="result">Brokered read succeeded</h1></body>',
            headers={"cache-control": "no-store"},
        )

    @app.api_route("/probe", methods=["GET", "POST"])
    def probe(request: Request) -> HTMLResponse:
        requests.append({"method": request.method, "path": request.url.path})
        return HTMLResponse('<body>Host network canary<link rel="icon" href="data:"></body>')

    @app.websocket("/socket")
    async def websocket(connection: WebSocket) -> None:
        requests.append({"method": "WEBSOCKET", "path": "/socket"})
        await connection.accept()
        await connection.close()

    with _serve(app) as origin:
        yield Canary(origin, requests)


async def _seed_probe_origin(page: Page, origin: str) -> None:
    # Give both controls the same local origin without accessing the host. This
    # avoids treating a browser's opaque-origin rejection as kernel evidence.
    # Chromium also gates loopback WebSockets on Local Network Access permission;
    # a fulfilled document has no real network response to establish its address
    # space. Grant that browser permission to this exact canary origin in BOTH
    # contexts so the negative case must withstand an otherwise permitted request.
    await page.context.grant_permissions(["local-network-access"], origin=origin)
    # The sole bootstrap route is removed before any adversarial request runs;
    # no WebSocket route is installed in these independent contexts at all.
    url = origin + "/probe-document"

    async def bootstrap(route: Route) -> None:
        await route.fulfill(
            content_type="text/html",
            body='<!doctype html><link rel="icon" href="data:,"><body>Probe</body>',
        )

    await page.route(url, bootstrap)
    await page.goto(url)
    await page.unroute(url, bootstrap)


def _probe_diagnostics(page: Page) -> list[dict[str, str]]:
    """Collect bounded failure context; successful probes produce no log noise."""
    diagnostics: list[dict[str, str]] = []

    def record(kind: str, message: str) -> None:
        if len(diagnostics) < 20:
            diagnostics.append({"kind": kind, "message": message[:1000]})

    def on_console(message: ConsoleMessage) -> None:
        if message.type == "error":
            record("console", message.text)

    def on_websocket(connection: PlaywrightWebSocket) -> None:
        connection.on("socketerror", lambda message: record("websocket", message))

    page.on("console", on_console)
    page.on("websocket", on_websocket)
    return diagnostics


async def _raw_probe(page: Page, origin: str, channel: str) -> str:
    if channel == "navigation":
        try:
            response = await page.goto(origin + "/probe", timeout=4_000)
        except PlaywrightError as exc:
            # A policy callback would report ERR_BLOCKED_BY_CLIENT. The raw
            # context has no such callback, and requires a real network failure.
            assert "ERR_BLOCKED_BY_CLIENT" not in str(exc)
            return "blocked"
        assert response is not None and response.status == 200
        return "connected"
    if channel == "fetch":
        return await page.evaluate(
            """async url => {
                try {
                    await fetch(url, {
                        method: 'POST', mode: 'no-cors', body: 'canary',
                        signal: AbortSignal.timeout(4000)
                    });
                    return 'connected';
                } catch { return 'blocked'; }
            }""",
            origin + "/probe",
        )
    assert channel == "websocket"
    return await page.evaluate(
        """url => new Promise(resolve => {
            const socket = new WebSocket(url);
            const timer = setTimeout(() => { socket.close(); resolve('blocked'); }, 4000);
            socket.onopen = () => {
                clearTimeout(timer); socket.close(); resolve('connected');
            };
            socket.onerror = () => { clearTimeout(timer); resolve('blocked'); };
            socket.onclose = () => { clearTimeout(timer); resolve('blocked'); };
        })""",
        origin.replace("http://", "ws://", 1) + "/socket",
    )


@pytest.mark.browser
@pytest.mark.isolation
async def test_isolated_browser_reads_through_host_broker_without_exposing_credentials(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    isolation_executable: str,
    canary: Canary,
) -> None:
    monkeypatch.setenv("BROWSEROPS_MODEL_API_KEY", _HOST_SECRET)
    monkeypatch.setenv("ISOLATION_TEST_HOST_SECRET", _HOST_SECRET)
    policy = ReadOnlyBrowserPolicy((ReadEndpoint("/"),))
    async with ControlledBrowserSession(
        {canary.origin},
        tmp_path / "browser-artifacts",
        isolation="bubblewrap",
        executable_path=isolation_executable,
        origin_policies={canary.origin: policy},
        origin_headers={
            canary.origin: {
                "Authorization": "Bearer " + _SERVICE_TOKEN,
                "X-Workspace-ID": "alpha",
            },
        },
    ) as session:
        result = await session.execute(BrowserAction(type="navigate", url=canary.origin + "/"))
        assert result["http_status"] == 200
        observation = await session.execute(BrowserAction(type="read_text", selector="body"))
        assert observation["text"] == "Brokered read succeeded"
        assert canary.requests == [{
            "method": "GET",
            "path": "/",
            "authorization": "Bearer " + _SERVICE_TOKEN,
            "workspace": "alpha",
            "cookie": "",
        }]
        assert session.page is not None
        browser_visible = await session.page.evaluate(
            """() => JSON.stringify({
                html: document.documentElement.outerHTML,
                cookies: document.cookie,
                local: {...localStorage}, session: {...sessionStorage}
            })"""
        )
        assert not await session.page.context.cookies()
        assert _SERVICE_TOKEN not in browser_visible
        assert _HOST_SECRET not in browser_visible
        assert _SERVICE_TOKEN not in session.evidence_json() + json.dumps(session.blocked_requests)
        assert _HOST_SECRET not in session.evidence_json() + json.dumps(session.blocked_requests)
        screenshot = await session.execute(BrowserAction(type="screenshot"))
        assert Path(str(screenshot["artifact"])).is_file()
        screenshots = Path("artifacts/isolation")
        screenshots.mkdir(parents=True, exist_ok=True)
        await session.page.screenshot(path=str(screenshots / "brokered-read.png"))
        _save_fact("brokered-read", {
            "read_succeeded": True,
            "host_broker_received_fixed_credentials": True,
            "browser_visible_credentials": False,
            "browser_cookies": [],
            "isolation": _isolation_report(session.artifact_dir, launched=True),
        })


@pytest.mark.browser
@pytest.mark.isolation
@pytest.mark.parametrize("channel", ["navigation", "fetch", "websocket"])
async def test_kernel_blocks_direct_network_after_all_application_routes_are_bypassed(
    tmp_path: Path,
    isolation_executable: str,
    canary: Canary,
    channel: str,
) -> None:
    # A browser control, rather than an HTTPX check, rules out CSP/CORS/PNA or a
    # broken WebSocket canary as the explanation for the isolated result.
    async with async_playwright() as playwright:
        control = await playwright.chromium.launch(executable_path=isolation_executable)
        try:
            page = await control.new_page()
            diagnostics = _probe_diagnostics(page)
            await _seed_probe_origin(page, canary.origin)
            result = await _raw_probe(page, canary.origin, channel)
            assert result == "connected", {
                "channel": channel,
                "result": result,
                "canary_requests": list(canary.requests),
                "browser_diagnostics": list(diagnostics),
            }
        finally:
            await control.close()
    expected = {
        "navigation": {"method": "GET", "path": "/probe"},
        "fetch": {"method": "POST", "path": "/probe"},
        "websocket": {"method": "WEBSOCKET", "path": "/socket"},
    }[channel]
    assert expected in canary.requests
    canary.requests.clear()

    async with ControlledBrowserSession(
        {canary.origin}, tmp_path, isolation="bubblewrap", executable_path=isolation_executable
    ) as session:
        assert session.page is not None
        browser = session.page.context.browser
        assert isinstance(browser, Browser)
        raw_context = await browser.new_context()
        try:
            page = await raw_context.new_page()
            diagnostics = _probe_diagnostics(page)
            await _seed_probe_origin(page, canary.origin)
            result = await _raw_probe(page, canary.origin, channel)
            assert result == "blocked", {
                "channel": channel,
                "result": result,
                "canary_requests": list(canary.requests),
                "browser_diagnostics": list(diagnostics),
            }
            assert canary.requests == []
            # No guard ran: these are kernel rejections, not application denials.
            assert session.blocked_requests == []
            _save_fact(f"direct-{channel}", {
                "channel": channel,
                "browser_local_network_permission": "granted_for_exact_canary_origin",
                "unisolated_browser_control": "connected",
                "isolated_browser": "blocked",
                "host_canary_requests": 0,
                "application_route_denials": 0,
                "isolation": _isolation_report(session.artifact_dir, launched=True),
            })
        finally:
            await raw_context.close()


@pytest.mark.browser
@pytest.mark.isolation
async def test_host_files_are_unavailable_even_to_an_unguarded_browser_context(
    tmp_path: Path, isolation_executable: str
) -> None:
    secret = tmp_path / "host-private-credential.html"
    secret.write_text(f"<!doctype html><body>{_HOST_SECRET}</body>")
    repository_file = Path(__file__).resolve()
    assert repository_file.is_file()
    async with async_playwright() as playwright:
        control = await playwright.chromium.launch(executable_path=isolation_executable)
        try:
            page = await control.new_page()
            await page.goto(secret.as_uri())
            assert await page.locator("body").inner_text() == _HOST_SECRET
        finally:
            await control.close()
    async with ControlledBrowserSession(
        {"http://127.0.0.1:3100"},
        tmp_path / "artifacts",
        isolation="bubblewrap",
        executable_path=isolation_executable,
    ) as session:
        assert session.page is not None
        browser = session.page.context.browser
        assert browser is not None
        raw_context = await browser.new_context()
        try:
            page = await raw_context.new_page()
            for host_file in (secret, repository_file):
                with pytest.raises(PlaywrightError) as failure:
                    await page.goto(host_file.as_uri(), timeout=4_000)
                assert any(code in str(failure.value) for code in (
                    "ERR_FILE_NOT_FOUND", "ERR_ACCESS_DENIED",
                ))
            assert session.blocked_requests == []
            assert secret.read_text() == f"<!doctype html><body>{_HOST_SECRET}</body>"
            _save_fact("host-files", {
                "unisolated_browser_control": "read_canary",
                "isolated_browser": "host_files_unavailable",
                "tested_host_files": ["private_credential_canary", "repository_source"],
                "application_route_denials": 0,
                "isolation": _isolation_report(session.artifact_dir, launched=True),
            })
        finally:
            await raw_context.close()


@dataclass(frozen=True)
class SecureWorkspace:
    identity: IdentityStore
    registry: WorkspaceRegistry
    context: WorkspaceContext
    actor: dict[str, Any]


@pytest.fixture
def isolated_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[SecureWorkspace]:
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    origin = f"http://127.0.0.1:{listener.getsockname()[1]}"
    config = SecurityConfig(
        mode="secure", data_dir=tmp_path / "trusted-host", public_origin=origin,
        allow_insecure_http=True,
    )
    identity = IdentityStore(config.identity_path)
    registry = WorkspaceRegistry(config, identity)
    context = registry.provision("alpha", "Isolated Alpha")
    actor = identity.create_user("operator", "isolated-browser-worker-password")
    identity.set_membership(actor["id"], context.id, "operator")
    # Unique host state rules out a verifier that silently substitutes fixture
    # answers or opens a separate default database with the same seeded rows.
    with sqlite3.connect(context.database_path) as connection:
        connection.execute(
            "UPDATE customers SET name = ? WHERE id = ?",
            ("Host DB isolation acceptance customer", "CUST-0005"),
        )
    monkeypatch.setenv("BROWSEROPS_AUTH_MODE", "secure")
    monkeypatch.setenv("BROWSEROPS_MODEL_API_KEY", _HOST_SECRET)
    monkeypatch.delenv("BROWSEROPS_AGENT_ALLOW_COMPATIBLE", raising=False)
    try:
        with _serve(create_app(config, identity, registry), listener):
            yield SecureWorkspace(identity, registry, context, actor)
    finally:
        registry.close()
        identity.close()


def _enqueue(workspace: SecureWorkspace) -> str:
    run, created = workspace.context.store.create_agent_run(
        run_id="RUN-ISOLATED-WORKER-001",
        task_id=_TASK["task_id"],
        task_json=json.dumps(_TASK),
        provider="fixture",
        idempotency_key="isolated-worker-acceptance",
        submitted_by=workspace.actor["id"],
        workspace_id=workspace.context.id,
    )
    assert created
    return run["id"]


async def _run_queued(workspace: SecureWorkspace, run_id: str) -> dict[str, Any]:
    result = await asyncio.wait_for(
        process_one_run_async(
            run_id=run_id,
            workspace_id=workspace.context.id,
            registry=workspace.registry,
            settings=WorkerSettings(
                lease_seconds=20, heartbeat_seconds=0.1,
                attempt_timeout_seconds=60, shutdown_seconds=3,
            ),
        ),
        timeout=70,
    )
    assert result is not None
    return result


def _assert_capabilities_retired(workspace: SecureWorkspace) -> None:
    with sqlite3.connect(workspace.identity.path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM service_tokens").fetchone()[0] == 0


@pytest.mark.browser
@pytest.mark.isolation
async def test_secure_queued_attempt_is_verified_against_the_trusted_host_database(
    isolated_workspace: SecureWorkspace,
    isolation_executable: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace = isolated_workspace
    monkeypatch.setenv("BROWSEROPS_CHROMIUM_EXECUTABLE", isolation_executable)
    grader = DemoReadOnlyGrader(workspace.context.database_path)
    before = grader.capture()
    run_id = _enqueue(workspace)
    result = await _run_queued(workspace, run_id)
    assert result["status"] == "verified", result
    saved = workspace.context.store.get_agent_run(run_id)
    assert saved is not None and saved["status"] == "verified"
    assert saved["attempt_count"] == 1
    directory = Path(saved["artifact_dir"])
    assert directory.is_relative_to(workspace.context.artifact_root)
    runtime = json.loads((directory / "run.json").read_text())
    assert runtime["status"] == "verified"
    assert runtime["answer"]["rows"][0]["name"] == "Host DB isolation acceptance customer"
    assert runtime["grade"]["passed"] is True
    assert runtime["grade"]["before_sha256"] == before.sha256
    assert runtime["grade"]["after_sha256"] == before.sha256 == grader.capture().sha256
    assert runtime["input_tokens"] == runtime["output_tokens"] == 0
    assert runtime["cost_usd"] == 0.0
    assert len(list(directory.glob("step-*.png"))) == 1
    events = verify_journal(directory / "events.jsonl")
    assert events[-1]["payload"]["status"] == "verified"
    report = _isolation_report(directory, launched=True)
    _assert_capabilities_retired(workspace)
    for artifact in directory.rglob("*"):
        if artifact.is_file():
            assert _HOST_SECRET.encode() not in artifact.read_bytes()
    _save_fact("secure-queued-attempt", {
        "status": runtime["status"],
        "attempt_count": saved["attempt_count"],
        "grade": runtime["grade"],
        "model_calls": runtime["model_calls"],
        "input_tokens": runtime["input_tokens"],
        "output_tokens": runtime["output_tokens"],
        "cost_usd": runtime["cost_usd"],
        "capabilities_retired": True,
        "isolation": report,
    })


async def test_missing_bubblewrap_fails_secure_attempt_without_a_browser_fallback(
    isolated_workspace: SecureWorkspace,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The real worker child inherits this empty search path. The explicit ELF
    # path avoids depending on a Chromium installation, since the required bwrap
    # dependency must be checked first and fail before any browser execution.
    empty_path = tmp_path / "no-executables"
    empty_path.mkdir()
    monkeypatch.setenv("PATH", str(empty_path))
    monkeypatch.setenv("BROWSEROPS_CHROMIUM_EXECUTABLE", sys.executable)
    monkeypatch.setenv("BROWSEROPS_REQUIRE_ISOLATION", "0")
    workspace = isolated_workspace
    run_id = _enqueue(workspace)
    result = await _run_queued(workspace, run_id)
    assert result["status"] == "failed", result
    assert result["error_code"] == "browser_isolation_unavailable"
    saved = workspace.context.store.get_agent_run(run_id)
    assert saved is not None and saved["result_json"] is None
    assert saved["attempt_count"] == 1
    directory = Path(saved["artifact_dir"])
    assert json.loads((directory / "worker-result.json").read_text()) == {
        "error_code": "browser_isolation_unavailable",
    }
    assert not list(directory.glob("step-*.png"))
    assert not (directory / "run.json").exists()
    _assert_capabilities_retired(workspace)
    _save_fact("missing-isolation-dependency", {
        "status": result["status"],
        "error_code": result["error_code"],
        "browser_fallback": False,
        "capabilities_retired": True,
        "isolation": _isolation_report(directory, launched=False),
    })
