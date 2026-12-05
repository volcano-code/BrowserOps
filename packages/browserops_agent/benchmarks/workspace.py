"""Private synthetic secure workspace for runtime measurements and fault probes.

Only the benchmark controller owns this fixture. It neither changes the production
application nor changes the caller's environment. Its databases and credentials
live in an ephemeral directory outside the published measurement output.
"""

from __future__ import annotations

import asyncio
import math
import os
import re
import secrets
import socket
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

import uvicorn
from starlette.types import ASGIApp, Receive, Scope, Send

from browserops_agent.contracts import AgentTask
from browserops_agent.grader import DemoReadOnlyGrader
from browserops_agent.worker import WorkerSettings
from browserops_browser.policy import DEMO_READ_ONLY_POLICY
from browserops_demo.app import create_app
from browserops_demo.identity import IdentityStore
from browserops_demo.security import SecurityConfig
from browserops_demo.workspaces import WorkspaceContext, WorkspaceRegistry


class RequestGate:
    """Hold one exact reviewed business-read path without blocking the event loop.

    The reached event means the private test server received a matching request;
    application authentication and response handling still run after release.
    Binding/identity routes cannot be selected. Each held request has a deadline,
    and release wakes old waiters even if another gate is armed immediately.
    The first matching request's service credential is held only in controller
    memory for an actual HTTP authorization probe, never in reports or logs.
    """

    def __init__(self) -> None:
        self.reached = threading.Event()
        self.timed_out = threading.Event()
        self._lock = threading.Lock()
        self._release: threading.Event | None = None
        self._path: str | None = None
        self._timeout_seconds = 30.0
        self._service_token: str | None = None
        self._capture_complete = False

    def arm(self, path: str, *, timeout_seconds: float = 30.0) -> threading.Event:
        if (
            not isinstance(path, str)
            or re.fullmatch(r"/crm/customers(?:/CUST-[0-9]{4})?|/tickets", path) is None
        ):
            raise ValueError("benchmark gate requires an exact business-read path")
        DEMO_READ_ONLY_POLICY.assert_request("http://127.0.0.1" + path)
        if (
            isinstance(timeout_seconds, bool)
            or not isinstance(timeout_seconds, (int, float))
            or not math.isfinite(timeout_seconds)
            or not 0 < timeout_seconds <= 120
        ):
            raise ValueError("benchmark gate timeout must be finite and in (0, 120]")
        with self._lock:
            if self._release is not None and not self._release.is_set():
                raise RuntimeError("benchmark gate is already armed")
            self._path = path
            self._timeout_seconds = float(timeout_seconds)
            self._release = threading.Event()
            self.reached = threading.Event()
            self.timed_out = threading.Event()
            self._service_token = None
            self._capture_complete = False
            return self.reached

    def release(self) -> None:
        with self._lock:
            if self._release is not None:
                self._release.set()
            self._path = None
            self._service_token = None

    def take_service_token(self) -> str | None:
        """Transfer the first request credential to its private controller once.

        This is not exported evidence. A malformed or ambiguous header never
        becomes a credential, and later/replacement attempts cannot overwrite it.
        """
        with self._lock:
            token, self._service_token = self._service_token, None
            return token

    async def wait(self, scope: Scope, send: Send) -> bool:
        with self._lock:
            if (
                scope["type"] != "http"
                or scope.get("method") not in {"GET", "HEAD"}
                or self._path is None
                or scope.get("path") != self._path
            ):
                return True
            released, reached = self._release, self.reached
            timed_out, timeout = self.timed_out, self._timeout_seconds
            if not self._capture_complete:
                self._capture_complete = True
                headers = [
                    value
                    for name, value in scope.get("headers", [])
                    if name.lower() == b"authorization"
                ]
                if len(headers) == 1:
                    match = re.fullmatch(rb"Bearer (bow_[A-Za-z0-9_-]{43})", headers[0])
                    if match is not None:
                        self._service_token = match[1].decode("ascii")
        assert released is not None
        reached.set()
        deadline = time.monotonic() + timeout
        while not released.is_set():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timed_out.set()
                body = b'{"detail":"benchmark_gate_timeout"}'
                await send(
                    {
                        "type": "http.response.start",
                        "status": 503,
                        "headers": [
                            (b"content-type", b"application/json"),
                            (b"cache-control", b"no-store"),
                            (b"content-length", str(len(body)).encode("ascii")),
                        ],
                    }
                )
                await send(
                    {
                        "type": "http.response.body",
                        "body": b"" if scope.get("method") == "HEAD" else body,
                    }
                )
                return False
            await asyncio.sleep(min(0.01, remaining))
        return True


class _GatedApplication:
    def __init__(self, app: ASGIApp, gate: RequestGate) -> None:
        self.app, self.gate = app, gate

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if await self.gate.wait(scope, send):
            await self.app(scope, receive, send)


class BenchmarkWorkspace:
    """One fresh local application, private state directory and operator account.

    The controller must stop its worker processes before leaving this context and
    export only selected synthetic execution evidence while the context is open.
    Raw identity/business databases are never part of the published report.
    """

    config: SecurityConfig
    identity: IdentityStore
    registry: WorkspaceRegistry
    context: WorkspaceContext
    actor: dict[str, Any]
    root: Path
    origin: str
    baseline_sha256: str

    def __init__(self) -> None:
        self.gate = RequestGate()
        self._directory: tempfile.TemporaryDirectory[str] | None = None
        self._listener: socket.socket | None = None
        self._server: uvicorn.Server | None = None
        self._thread: threading.Thread | None = None
        self._server_error: BaseException | None = None
        self._identity: IdentityStore | None = None
        self._registry: WorkspaceRegistry | None = None
        self._entered = False
        self._used = False

    def __enter__(self) -> BenchmarkWorkspace:
        if self._used:
            raise RuntimeError("benchmark workspace cannot be reused")
        self._used = True
        try:
            self._directory = tempfile.TemporaryDirectory(prefix="browserops-benchmark-")
            self.root = Path(self._directory.name).resolve()
            self.root.chmod(0o700)
            self._listener = socket.socket()
            self._listener.bind(("127.0.0.1", 0))
            self.origin = f"http://127.0.0.1:{self._listener.getsockname()[1]}"
            self.config = SecurityConfig(
                mode="secure",
                data_dir=self.root / "data",
                public_origin=self.origin,
                allow_insecure_http=True,
            )
            self.identity = self._identity = IdentityStore(self.config.identity_path)
            self.registry = self._registry = WorkspaceRegistry(self.config, self.identity)
            self.context = self.registry.provision("benchmark", "Synthetic runtime benchmark")
            self.actor = self.identity.create_user("benchmark-operator", secrets.token_urlsafe(32))
            self.identity.set_membership(self.actor["id"], self.context.id, "operator")
            self.baseline_sha256 = DemoReadOnlyGrader(self.context.database_path).capture().sha256
            app = _GatedApplication(
                create_app(self.config, self.identity, self.registry), self.gate
            )
            self._server = uvicorn.Server(
                uvicorn.Config(
                    app,
                    log_level="error",
                    access_log=False,
                    timeout_graceful_shutdown=2,
                )
            )
            self._thread = threading.Thread(
                target=self._serve, name="browserops-benchmark-server", daemon=True
            )
            self._thread.start()
            deadline = time.monotonic() + 10
            while not self._server.started:
                if self._server_error is not None or not self._thread.is_alive():
                    raise RuntimeError("benchmark server failed to start")
                if time.monotonic() >= deadline:
                    raise TimeoutError("benchmark server startup timed out")
                time.sleep(0.01)
            self._entered = True
            return self
        except BaseException:
            self.close()
            raise

    def _serve(self) -> None:
        assert self._server is not None and self._listener is not None
        try:
            self._server.run(sockets=[self._listener])
        except BaseException as exc:
            self._server_error = exc

    def _require_open(self) -> None:
        if not self._entered:
            raise RuntimeError("benchmark workspace is not open")

    def worker_environment(self, settings: WorkerSettings) -> dict[str, str]:
        self._require_open()
        discarded = {
            "BROWSEROPS_AGENT_ORIGIN",
            "BROWSEROPS_AGENT_ARTIFACT_DIR",
            "BROWSEROPS_DEMO_DB_PATH",
            "GOOGLE_API_KEY",
            "GOOGLE_APPLICATION_CREDENTIALS",
            "NETRC",
            "HTTP_PROXY",
            "HTTPS_PROXY",
            "ALL_PROXY",
            "NO_PROXY",
            "SSL_CERT_FILE",
            "SSL_CERT_DIR",
        }
        model_prefixes = (
            "BROWSEROPS_MODEL_",
            "OPENAI_",
            "ANTHROPIC_",
            "AZURE_OPENAI_",
            "GEMINI_",
            "GOOGLE_GENAI_",
            "LITELLM_",
        )
        environment = {
            key: value
            for key, value in os.environ.items()
            if not key.upper().startswith(model_prefixes) and key.upper() not in discarded
        }
        environment.update(
            {
                "BROWSEROPS_AUTH_MODE": "secure",
                "BROWSEROPS_DATA_DIR": str(self.config.data_dir),
                "BROWSEROPS_PUBLIC_ORIGIN": self.origin,
                "BROWSEROPS_ALLOW_INSECURE_HTTP": "1",
                "BROWSEROPS_AGENT_ALLOW_COMPATIBLE": "0",
                "BROWSEROPS_AGENT_MAX_STEPS": "8",
                "BROWSEROPS_AGENT_TIMEOUT_SECONDS": str(
                    min(600.0, settings.attempt_timeout_seconds)
                ),
                "BROWSEROPS_AGENT_LEASE_SECONDS": str(settings.lease_seconds),
                "BROWSEROPS_AGENT_HEARTBEAT_SECONDS": str(settings.heartbeat_seconds),
                "BROWSEROPS_AGENT_ATTEMPT_TIMEOUT_SECONDS": str(settings.attempt_timeout_seconds),
                "BROWSEROPS_AGENT_SHUTDOWN_SECONDS": str(settings.shutdown_seconds),
                "BROWSEROPS_AGENT_POLL_SECONDS": str(settings.poll_seconds),
            }
        )
        return environment

    def enqueue(self, task: AgentTask, run_id: str, *, max_attempts: int = 3) -> dict[str, Any]:
        self._require_open()
        validated = AgentTask.model_validate(task.model_dump(mode="json"))
        run, created = self.context.store.create_agent_run(
            run_id=run_id,
            task_id=validated.task_id,
            task_json=validated.model_dump_json(),
            provider="fixture",
            idempotency_key="benchmark-" + run_id,
            max_attempts=max_attempts,
            submitted_by=self.actor["id"],
            workspace_id=self.context.id,
        )
        if not created:
            raise ValueError("benchmark run ID has already been submitted")
        return run

    def get_run(self, run_id: str) -> dict[str, Any]:
        self._require_open()
        run = self.context.store.get_agent_run(run_id)
        if run is None:
            raise ValueError("benchmark run does not exist")
        return run

    def events(self, run_id: str) -> list[dict[str, Any]]:
        self._require_open()
        return self.context.store.list_agent_run_events(run_id)

    def business_sha256(self) -> str:
        self._require_open()
        return DemoReadOnlyGrader(self.context.database_path).capture().sha256

    def close(self) -> None:
        self._entered = False
        self.gate.release()
        server, thread = self._server, self._thread
        if server is not None:
            server.should_exit = True
        if thread is not None and thread.ident is not None:
            thread.join(timeout=5)
            if thread.is_alive() and server is not None:
                server.force_exit = True
                thread.join(timeout=3)
        stuck = thread is not None and thread.is_alive()
        try:
            if self._listener is not None:
                self._listener.close()
        finally:
            try:
                if self._registry is not None:
                    self._registry.close()
                    self._registry = None
            finally:
                try:
                    if self._identity is not None:
                        self._identity.close()
                        self._identity = None
                finally:
                    if self._directory is not None:
                        self._directory.cleanup()
                        self._directory = None
        self._server = self._thread = self._listener = None
        if stuck:
            raise RuntimeError("benchmark server did not stop before cleanup deadline")

    def __exit__(self, *_: object) -> None:
        self.close()
