"""Secure-worker boundaries, including revocation against a real child process."""

from __future__ import annotations

import asyncio
import json
import os
import signal
import sqlite3
import sys
from collections.abc import Callable, Iterator
from contextlib import suppress
from pathlib import Path
from typing import Any

import httpx
import pytest

from browserops_agent import worker
from browserops_agent.fixture import FixtureGateway
from browserops_agent.gateway import ModelReply, ModelRequest
from browserops_browser import BrowserAction
from browserops_demo.identity import IdentityStore
from browserops_demo.security import SecurityConfig
from browserops_demo.workspaces import WorkspaceContext, WorkspaceRegistry

SecureWorkspace = tuple[IdentityStore, WorkspaceRegistry, WorkspaceContext, dict[str, Any]]

TASK = {
    "task_id": "SECURE-WORKER-001",
    "instruction": "Read the complete record for CUST-0005.",
    "goal": {"kind": "customer_lookup", "customer_id": "CUST-0005"},
}

_SLEEPING_CHILD = """
import sys, time
from pathlib import Path
(Path(sys.argv[1]) / "child-ready").write_text("ready")
time.sleep(30)
"""

_SUCCESS_CHILD = """
import json, sys
from pathlib import Path
(Path(sys.argv[1]) / "worker-result.json").write_text(json.dumps({
    "result": {"status": "verified", "error_code": None, "answer": {"rows": []}}
}))
"""


@pytest.fixture
def secure_workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[SecureWorkspace]:
    # The trusted registry determines the mode. No global demo override is used.
    monkeypatch.delenv("BROWSEROPS_AGENT_ORIGIN", raising=False)
    config = SecurityConfig(
        data_dir=tmp_path / "server",
        public_origin="http://127.0.0.1:3100",
        allow_insecure_http=True,
    )
    identity = IdentityStore(config.identity_path)
    registry = WorkspaceRegistry(config, identity)
    context = registry.provision("alpha", "Alpha")
    actor = identity.create_user("operator", "secure-worker-password-42")
    identity.set_membership(actor["id"], context.id, "operator")
    try:
        yield identity, registry, context, actor
    finally:
        registry.close()
        identity.close()


@pytest.fixture
async def children():
    processes: list[asyncio.subprocess.Process] = []
    yield processes
    for process in processes:
        if process.returncode is None:
            with suppress(ProcessLookupError):
                if os.name == "posix":
                    os.killpg(process.pid, signal.SIGKILL)
                else:
                    process.kill()
            await asyncio.wait_for(process.wait(), timeout=3)


def _enqueue(
    context: WorkspaceContext,
    actor: dict[str, Any],
    *,
    legacy: bool = False,
    workspace_id: str | None = None,
    actor_id: str | None = None,
) -> str:
    record, created = context.store.create_agent_run(
        run_id="RUN-SECURE-WORKER-001",
        task_id=TASK["task_id"],
        task_json=json.dumps(TASK),
        provider="fixture",
        idempotency_key="secure-worker-key",
        submitted_by=None if legacy else actor_id or actor["id"],
        workspace_id=None if legacy else workspace_id or context.id,
    )
    assert created
    return record["id"]


def _saved(context: WorkspaceContext, run_id: str) -> dict[str, Any]:
    run = context.store.get_agent_run(run_id)
    assert run is not None
    return run


def _issue_capability(
    identity: IdentityStore, context: WorkspaceContext, actor: dict[str, Any]
) -> str:
    run_id = _enqueue(context, actor)
    run = context.store.claim_next_agent_run(
        run_id, worker_id="binding-test-worker", lease_seconds=60
    )
    assert run is not None
    return identity.issue_service_token(context.id, actor["id"], context=context, run=run)


def _settings() -> worker.WorkerSettings:
    return worker.WorkerSettings(
        lease_seconds=2,
        heartbeat_seconds=0.05,
        attempt_timeout_seconds=4,
        shutdown_seconds=0.15,
        poll_seconds=0.05,
    )


def _service_token_count(identity: IdentityStore) -> int:
    with sqlite3.connect(identity.path) as connection:
        return connection.execute("SELECT COUNT(*) FROM service_tokens").fetchone()[0]


async def _wait_until(predicate: Callable[[], bool], timeout: float = 3) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() >= deadline:
            raise AssertionError("child did not reach the required state")
        await asyncio.sleep(0.01)


async def test_secure_is_default_and_requires_workspace_before_opening_a_queue(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("BROWSEROPS_AUTH_MODE", raising=False)
    monkeypatch.setenv("BROWSEROPS_DATA_DIR", str(tmp_path / "not-opened"))
    monkeypatch.setenv("BROWSEROPS_PUBLIC_ORIGIN", "https://localhost:3100")
    monkeypatch.setattr(worker, "_default_queue", lambda: pytest.fail("legacy queue was opened"))
    with pytest.raises(ValueError, match="require --workspace"):
        await worker.process_one_run_async()
    assert not (tmp_path / "not-opened").exists()


async def test_secure_registry_cannot_be_downgraded_by_ambient_demo_mode(
    secure_workspace: SecureWorkspace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _identity, registry, _context, _actor = secure_workspace
    monkeypatch.setenv("BROWSEROPS_AUTH_MODE", "demo")
    with pytest.raises(ValueError, match="require --workspace"):
        await worker.process_one_run_async(registry=registry)


@pytest.mark.parametrize("override", ["queue", "output_root", "identity"])
async def test_secure_worker_rejects_untrusted_overrides_before_claim(
    secure_workspace: SecureWorkspace,
    tmp_path: Path,
    override: str,
) -> None:
    identity, registry, context, actor = secure_workspace
    run_id = _enqueue(context, actor)
    options: dict[str, Any] = {}
    other_identity: IdentityStore | None = None
    if override == "queue":
        options["queue"] = registry.provision("beta", "Beta").store
    elif override == "output_root":
        options["output_root"] = tmp_path / "untrusted-artifacts"
    else:
        other_identity = IdentityStore(identity.path)
        options["identity"] = other_identity
    try:
        with pytest.raises(ValueError):
            await worker.process_one_run_async(
                run_id=run_id,
                workspace_id=context.id,
                registry=registry,
                settings=_settings(),
                **options,
            )
    finally:
        if other_identity is not None:
            other_identity.close()
    saved = _saved(context, run_id)
    assert saved["status"] == "queued"
    assert saved["attempt_count"] == 0
    assert saved["artifact_dir"] is None
    assert _service_token_count(identity) == 0


@pytest.mark.parametrize(
    "invalid_actor", ["legacy", "wrong_workspace", "missing", "viewer", "disabled"]
)
async def test_ineligible_submissions_fail_before_capability_or_process_creation(
    secure_workspace: SecureWorkspace,
    monkeypatch: pytest.MonkeyPatch,
    invalid_actor: str,
) -> None:
    identity, registry, context, actor = secure_workspace
    run_id = _enqueue(
        context,
        actor,
        legacy=invalid_actor == "legacy",
        workspace_id="beta" if invalid_actor == "wrong_workspace" else None,
        actor_id="USR-missing" if invalid_actor == "missing" else None,
    )
    if invalid_actor == "viewer":
        identity.set_membership(actor["id"], context.id, "viewer")
    elif invalid_actor == "disabled":
        identity.set_user_active(actor["id"], False)
    launched: list[bool] = []

    async def forbidden_spawn(*_args):
        launched.append(True)
        raise AssertionError("unauthorized submission reached child creation")

    monkeypatch.setattr(worker, "_spawn_attempt", forbidden_spawn)
    result = await worker.process_one_run_async(
        run_id=run_id,
        workspace_id=context.id,
        registry=registry,
        settings=_settings(),
    )
    assert launched == []
    assert result is not None and result["status"] == "failed"
    assert result["error_code"] == "authorization_revoked"
    assert _saved(context, run_id)["artifact_dir"] is None
    assert _service_token_count(identity) == 0


async def test_symlinked_attempt_directory_cannot_escape_workspace(
    secure_workspace: SecureWorkspace,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    identity, registry, context, actor = secure_workspace
    run_id = _enqueue(context, actor)
    outside = tmp_path / "outside"
    outside.mkdir()
    (context.artifact_root / run_id).symlink_to(outside, target_is_directory=True)
    launched: list[bool] = []

    async def forbidden_spawn(*_args):
        launched.append(True)
        raise AssertionError("escaped artifact directory reached child creation")

    monkeypatch.setattr(worker, "_spawn_attempt", forbidden_spawn)
    result = await worker.process_one_run_async(
        run_id=run_id,
        workspace_id=context.id,
        registry=registry,
        settings=_settings(),
    )
    assert launched == []
    assert result is not None and result["error_code"] == "workspace_artifact_path_invalid"
    assert list(outside.iterdir()) == []
    assert _service_token_count(identity) == 0


@pytest.mark.parametrize(
    "revocation", ["demote", "remove", "disable", "password_reset", "token_revoke", "token_expiry"]
)
async def test_running_revocation_stops_real_process_and_retires_capability(
    secure_workspace: SecureWorkspace,
    monkeypatch: pytest.MonkeyPatch,
    children,
    revocation: str,
) -> None:
    identity, registry, context, actor = secure_workspace
    run_id = _enqueue(context, actor)
    capabilities: list[str] = []

    async def spawn(run, artifact_dir: Path, database_path: str):
        assert Path(database_path) == context.database_path
        assert artifact_dir.is_relative_to(context.artifact_root)
        capability = run["_security"]["service_token"]
        capabilities.append(capability)
        assert identity.authenticate_service_token(capability, context=context) is not None
        assert capability not in run["task_json"]
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            _SLEEPING_CHILD,
            str(artifact_dir),
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
            start_new_session=os.name == "posix",
        )
        children.append(process)
        return process

    monkeypatch.setattr(worker, "_spawn_attempt", spawn)
    operation = asyncio.create_task(
        worker.process_one_run_async(
            run_id=run_id,
            workspace_id=context.id,
            registry=registry,
            settings=_settings(),
        )
    )
    try:

        def ready() -> bool:
            directory = _saved(context, run_id)["artifact_dir"]
            return directory is not None and (Path(directory) / "child-ready").exists()

        await _wait_until(ready)
        assert len(children) == 1 and children[0].returncode is None
        if revocation == "demote":
            identity.set_membership(actor["id"], context.id, "viewer")
        elif revocation == "remove":
            identity.remove_membership(actor["id"], context.id)
        elif revocation == "disable":
            identity.set_user_active(actor["id"], False)
        elif revocation == "password_reset":
            identity.set_password(actor["username"], "replacement-worker-password-47")
        elif revocation == "token_revoke":
            identity.revoke_service_token(capabilities[0])
        else:
            expired = identity._now() + _settings().attempt_timeout_seconds + 61
            monkeypatch.setattr(identity, "_now", lambda: expired)
        result = await asyncio.wait_for(operation, timeout=3)
        assert result is not None and result["status"] == "failed"
        assert result["error_code"] == "authorization_revoked"
        assert children[0].returncode is not None
        assert len(capabilities) == 1
        assert identity.authenticate_service_token(capabilities[0], context=context) is None
        assert _service_token_count(identity) == 0
        saved = _saved(context, run_id)
        assert saved["result_json"] is None
        assert saved["lease_token"] is None
        assert capabilities[0] not in json.dumps(saved)
        for artifact in context.artifact_root.rglob("*"):
            if artifact.is_file():
                assert capabilities[0].encode() not in artifact.read_bytes()
    finally:
        if not operation.done():
            operation.cancel()
        with suppress(asyncio.CancelledError):
            await operation


@pytest.mark.parametrize("caller_cancels", [False, True])
async def test_worker_retires_capability_after_success_or_caller_cancellation(
    secure_workspace: SecureWorkspace,
    monkeypatch: pytest.MonkeyPatch,
    children,
    caller_cancels: bool,
) -> None:
    identity, registry, context, actor = secure_workspace
    run_id = _enqueue(context, actor)
    capabilities: list[str] = []
    launched = asyncio.Event()

    async def spawn(run, artifact_dir: Path, database_path: str):
        token = run["_security"]["service_token"]
        assert identity.authenticate_service_token(token, context=context) is not None
        capabilities.append(token)
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            _SLEEPING_CHILD if caller_cancels else _SUCCESS_CHILD,
            str(artifact_dir),
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
            start_new_session=os.name == "posix",
        )
        children.append(process)
        launched.set()
        return process

    monkeypatch.setattr(worker, "_spawn_attempt", spawn)
    operation = asyncio.create_task(
        worker.process_one_run_async(
            run_id=run_id,
            workspace_id=context.id,
            registry=registry,
            settings=_settings(),
        )
    )
    try:
        await asyncio.wait_for(launched.wait(), timeout=3)
        if caller_cancels:
            operation.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(operation, timeout=3)
        else:
            result = await asyncio.wait_for(operation, timeout=3)
            assert result is not None and result["status"] == "verified"
        # Both the terminal lease and cleanup deny access; zero stored rows below
        # additionally proves the worker retired the token instead of leaving TTL cleanup.
        assert identity.membership(actor["id"], context.id) == "operator"
        assert len(capabilities) == 1
        assert identity.authenticate_service_token(capabilities[0], context=context) is None
        assert _service_token_count(identity) == 0
        assert children[0].returncode is not None
    finally:
        if not operation.done():
            operation.cancel()
        with suppress(asyncio.CancelledError):
            await operation


@pytest.mark.parametrize("revocation", ["demote", "token_revoke", "password_reset"])
async def test_revoked_actor_cannot_commit_child_success_between_heartbeat_ticks(
    secure_workspace: SecureWorkspace,
    monkeypatch: pytest.MonkeyPatch,
    children,
    revocation: str,
) -> None:
    identity, registry, context, actor = secure_workspace
    run_id = _enqueue(context, actor)

    async def delayed_monitor(*_args, **_kwargs):
        # The post-process authorization check must work independently of the
        # periodic monitor, whose next tick can arrive after a fast child exits.
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    async def spawn(run, artifact_dir: Path, database_path: str):
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            _SUCCESS_CHILD,
            str(artifact_dir),
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
            start_new_session=os.name == "posix",
        )
        children.append(process)
        if revocation == "demote":
            identity.set_membership(actor["id"], context.id, "viewer")
        elif revocation == "token_revoke":
            identity.revoke_service_token(run["_security"]["service_token"])
        else:
            identity.set_password(actor["username"], "replacement-worker-password-47")
        return process

    monkeypatch.setattr(worker, "_watch_lease", delayed_monitor)
    monkeypatch.setattr(worker, "_spawn_attempt", spawn)
    result = await asyncio.wait_for(
        worker.process_one_run_async(
            run_id=run_id,
            workspace_id=context.id,
            registry=registry,
            settings=_settings(),
        ),
        timeout=3,
    )
    assert children[0].returncode == 0
    assert result is not None and result["error_code"] == "authorization_revoked"
    assert _saved(context, run_id)["result_json"] is None
    assert _service_token_count(identity) == 0


def _mock_binding_http(
    monkeypatch: pytest.MonkeyPatch,
    handler: Callable[[httpx.Request], httpx.Response],
) -> list[dict[str, Any]]:
    real_client = httpx.AsyncClient
    options: list[dict[str, Any]] = []

    def client(**kwargs):
        options.append(kwargs)
        return real_client(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(worker.httpx, "AsyncClient", client)
    return options


@pytest.mark.parametrize(
    "mismatch",
    [
        "workspace",
        "binding",
        "missing_binding",
        "redirect",
        "unauthorized",
        "invalid_json",
        "oversized",
    ],
)
async def test_http_binding_failure_precedes_browser_and_model_construction(
    secure_workspace: SecureWorkspace,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mismatch: str,
) -> None:
    identity, registry, context, actor = secure_workspace
    token = _issue_capability(identity, context, actor)
    requests: list[httpx.Request] = []

    def response(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        assert str(request.url) == registry.config.public_origin + "/api/workspace"
        assert request.headers["authorization"] == "Bearer " + token
        assert request.headers["x-workspace-id"] == context.id
        body = {"id": context.id, "data_binding": context.data_binding}
        if mismatch == "workspace":
            body["id"] = "beta"
        elif mismatch == "binding":
            body["data_binding"] = "a-different-database-instance"
        elif mismatch == "missing_binding":
            del body["data_binding"]
        elif mismatch == "redirect":
            return httpx.Response(
                307, headers={"location": "https://outside.example/api/workspace"}
            )
        elif mismatch == "unauthorized":
            return httpx.Response(401)
        elif mismatch == "invalid_json":
            return httpx.Response(200, text="this is not JSON")
        elif mismatch == "oversized":
            return httpx.Response(200, text=" " * 16_385 + json.dumps(body))
        return httpx.Response(200, json=body)

    client_options = _mock_binding_http(monkeypatch, response)
    constructed: list[str] = []

    def forbidden_gateway(*_args, **_kwargs):
        constructed.append("model")
        raise AssertionError("binding failure reached model construction")

    def forbidden_browser(*_args, **_kwargs):
        constructed.append("browser")
        raise AssertionError("binding failure reached browser construction")

    monkeypatch.setattr(worker, "_gateway", forbidden_gateway)
    monkeypatch.setattr(worker, "ControlledBrowserSession", forbidden_browser)
    artifact_dir = tmp_path / "never-started"
    with pytest.raises(worker.WorkspaceBindingError) as failure:
        await worker._execute(
            {
                "task_json": json.dumps(TASK),
                "provider": "fixture",
                "_security": {
                    "origin": registry.config.public_origin,
                    "workspace_id": context.id,
                    "data_binding": context.data_binding,
                    "service_token": token,
                },
            },
            artifact_dir,
            str(context.database_path),
        )
    assert str(failure.value) == ""
    assert constructed == []
    assert not artifact_dir.exists()
    assert len(requests) == 1
    assert client_options[0]["follow_redirects"] is False
    assert client_options[0]["trust_env"] is False


async def test_capability_reaches_browser_guard_but_never_model_task_or_artifacts(
    secure_workspace: SecureWorkspace,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    identity, registry, context, actor = secure_workspace
    token = _issue_capability(identity, context, actor)
    origin = registry.config.public_origin
    headers_seen: list[dict[str, dict[str, str]]] = []
    model_requests: list[ModelRequest] = []
    customer = context.store.get_customer("CUST-0005")
    assert customer is not None

    _mock_binding_http(
        monkeypatch,
        lambda _request: httpx.Response(
            200,
            json={
                "id": context.id,
                "data_binding": context.data_binding,
            },
        ),
    )

    class RecordingGateway:
        async def complete(self, request: ModelRequest) -> ModelReply:
            model_requests.append(request)
            return await FixtureGateway().complete(request)

    class BrowserFixture:
        def __init__(
            self, allowed_origins, artifact_dir, *, origin_headers, isolation, protected_paths,
            origin_policies=None,
        ):
            assert origin_policies is None
            assert isolation == "bubblewrap"
            assert str(context.database_path) in protected_paths
            self.allowed_origins = allowed_origins
            self.artifact_dir = Path(artifact_dir)
            self.blocked_requests: list[dict[str, str]] = []
            self.actions: list[dict[str, Any]] = []
            headers_seen.append(origin_headers)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def execute(self, action: BrowserAction) -> dict[str, object]:
            self.actions.append(action.model_dump(mode="json"))
            if action.type == "navigate":
                return {"url": action.url, "http_status": 200}
            if action.type == "read_text":
                return {"text": json.dumps({"customer": customer}), "truncated": False}
            if action.type == "screenshot":
                path = self.artifact_dir / "fixture-screenshot.txt"
                path.write_text("fixture screenshot; no browser required")
                return {"artifact": str(path)}
            raise AssertionError("unexpected browser operation")

        def evidence_json(self) -> str:
            return json.dumps(self.actions)

    monkeypatch.setattr(worker, "_gateway", lambda _provider: RecordingGateway())
    monkeypatch.setattr(worker, "ControlledBrowserSession", BrowserFixture)
    task_json = json.dumps(TASK)
    artifact_dir = tmp_path / "runtime-evidence"
    result = await worker._execute(
        {
            "task_json": task_json,
            "provider": "fixture",
            "_security": {
                "origin": origin,
                "workspace_id": context.id,
                "data_binding": context.data_binding,
                "service_token": token,
            },
        },
        artifact_dir,
        str(context.database_path),
    )
    assert result["status"] == "verified"
    assert len(model_requests) >= 2  # Validate the path that actually calls a model gateway.
    assert headers_seen == [
        {
            origin: {
                "Authorization": "Bearer " + token,
                "X-Workspace-ID": context.id,
            }
        }
    ]
    serialized = [task_json, json.dumps(result)]
    serialized.extend(
        json.dumps(
            {
                "messages": request.messages,
                "schema": request.response_schema,
            }
        )
        for request in model_requests
    )
    artifacts = list(artifact_dir.iterdir())
    assert {"events.jsonl", "run.json", "browser-evidence.json"} <= {p.name for p in artifacts}
    serialized.extend(path.read_text() for path in artifacts)
    assert all(token not in value and "service_token" not in value for value in serialized)


async def test_spawn_transmits_capability_only_over_private_stdin(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    token = "bow_" + "A" * 43
    calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
    payload = bytearray()

    class Pipe:
        def write(self, value: bytes) -> None:
            payload.extend(value)

        async def drain(self) -> None:
            return None

        def close(self) -> None:
            return None

    class Process:
        stdin = Pipe()

    async def create_process(*args, **kwargs):
        calls.append((args, kwargs))
        return Process()

    monkeypatch.setattr(worker.asyncio, "create_subprocess_exec", create_process)
    security = {
        "origin": "https://workbench.example",
        "workspace_id": "alpha",
        "data_binding": "instance-binding",
        "service_token": token,
    }
    run = {"task_json": json.dumps(TASK), "provider": "fixture", "_security": security}
    await worker._spawn_attempt(run, tmp_path / "artifacts", str(tmp_path / "data.sqlite3"))
    assert len(calls) == 1
    args, options = calls[0]
    assert token not in repr(args) + repr(options)
    assert "env" not in options  # No capability is introduced into inherited process env.
    assert options["stdout"] == asyncio.subprocess.DEVNULL
    assert options["stderr"] == asyncio.subprocess.DEVNULL
    sent = json.loads(payload)
    assert sent["_security"] == security
    assert json.loads(sent["task_json"]) == TASK
    assert token not in sent["task_json"]
