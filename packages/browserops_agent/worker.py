"""Leased read-only queue worker with a supervised process for each attempt.

SQLite workers share one local database. Process supervision permits bounded
shutdown; it is not an OS security sandbox or an exactly-once execution promise.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import re
import signal
import sys
import uuid
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx

from browserops_browser import ControlledBrowserSession
from browserops_browser.sandbox import BrowserIsolationUnavailable

from .contracts import AgentTask, RunLimits
from .fixture import FixtureGateway
from .gateway import (
    GatewayConfig,
    GatewayError,
    ModelGateway,
    OpenAICompatibleGateway,
    without_model_api_key,
)
from .grader import DemoReadOnlyGrader
from .runtime import ReadOnlyAgent
from .tools import ReadOnlyToolRegistry
from .trace import write_json

if TYPE_CHECKING:
    from browserops_demo.identity import IdentityStore
    from browserops_demo.store import DemoStore
    from browserops_demo.workspaces import WorkspaceContext, WorkspaceRegistry


class WorkspaceBindingError(Exception):
    """The HTTP data source does not match the worker's trusted workspace DB."""


async def _verify_workspace_binding(security: dict[str, str]) -> None:
    # This is a host-controlled handshake, never a tool exposed to a model.
    # A random DB-instance binding detects stale copies even when fixture rows
    # and logical workspace IDs are identical.
    try:
        async with httpx.AsyncClient(
            timeout=5.0, follow_redirects=False, trust_env=False
        ) as client:
            response = await client.get(
                security["origin"] + "/api/workspace",
                headers={
                    "Authorization": "Bearer " + security["service_token"],
                    "X-Workspace-ID": security["workspace_id"],
                },
            )
        if response.status_code != 200 or len(response.content) > 16_384:
            raise WorkspaceBindingError
        body = response.json()
        if (
            not isinstance(body, dict)
            or body.get("id") != security["workspace_id"]
            or body.get("data_binding") != security["data_binding"]
        ):
            raise WorkspaceBindingError
    except (httpx.HTTPError, ValueError, KeyError) as exc:
        raise WorkspaceBindingError from exc


def _submission_authorized(
    run: dict[str, Any], context: WorkspaceContext, identity: IdentityStore
) -> bool:
    from browserops_demo.security import allows

    if run.get("workspace_id") != context.id or not isinstance(run.get("submitted_by"), str):
        return False
    user = identity.get_user_by_id(run["submitted_by"])
    return bool(
        user
        and user["active"]
        and allows(identity.membership(user["id"], context.id), "agent.submit")
    )


@dataclass(frozen=True)
class WorkerSettings:
    lease_seconds: float = 30.0
    heartbeat_seconds: float = 5.0
    attempt_timeout_seconds: float = 150.0
    shutdown_seconds: float = 10.0
    poll_seconds: float = 1.0

    def __post_init__(self) -> None:
        for value in (
            self.lease_seconds,
            self.heartbeat_seconds,
            self.attempt_timeout_seconds,
            self.shutdown_seconds,
            self.poll_seconds,
        ):
            if isinstance(value, bool) or not math.isfinite(value) or not 0 < value <= 3600:
                raise ValueError("worker durations must be finite and in (0, 3600]")
        if self.heartbeat_seconds >= self.lease_seconds / 2:
            raise ValueError("heartbeat interval must be less than half the lease duration")

    @classmethod
    def from_env(cls) -> WorkerSettings:
        return cls(
            lease_seconds=float(os.getenv("BROWSEROPS_AGENT_LEASE_SECONDS", "30")),
            heartbeat_seconds=float(os.getenv("BROWSEROPS_AGENT_HEARTBEAT_SECONDS", "5")),
            attempt_timeout_seconds=float(
                os.getenv("BROWSEROPS_AGENT_ATTEMPT_TIMEOUT_SECONDS", "150")
            ),
            shutdown_seconds=float(os.getenv("BROWSEROPS_AGENT_SHUTDOWN_SECONDS", "10")),
            poll_seconds=float(os.getenv("BROWSEROPS_AGENT_POLL_SECONDS", "1")),
        )


def _default_queue() -> DemoStore:
    # Help/replay/provider-free evaluation must not open the workbench database.
    from browserops_demo.store import store

    return store


def _gateway(provider: str) -> ModelGateway:
    if provider == "fixture":
        return FixtureGateway()
    if provider == "compatible":
        if os.getenv("BROWSEROPS_AGENT_ALLOW_COMPATIBLE") != "1":
            raise GatewayError("compatible_provider_disabled")
        return OpenAICompatibleGateway(GatewayConfig.from_env())
    raise ValueError("unsupported provider")


async def _execute(run: dict[str, Any], artifact_dir: Path, database_path: str) -> dict[str, Any]:
    task = AgentTask.model_validate_json(run["task_json"])
    security = run.get("_security")
    origin = (
        security["origin"]
        if security
        else os.getenv("BROWSEROPS_AGENT_ORIGIN", "http://127.0.0.1:3100")
    )
    origin_headers = None
    if security:
        await _verify_workspace_binding(security)
        origin_headers = {
            origin: {
                "Authorization": "Bearer " + security["service_token"],
                "X-Workspace-ID": security["workspace_id"],
            }
        }
    limits = RunLimits(
        max_steps=int(os.getenv("BROWSEROPS_AGENT_MAX_STEPS", "8")),
        timeout_seconds=float(os.getenv("BROWSEROPS_AGENT_TIMEOUT_SECONDS", "90")),
    )
    pages = run.get("read_path", "api") == "pages"
    policies = None
    if pages:
        if not security:
            raise WorkspaceBindingError
        from .workbench_pages import page_policy

        policies = {origin: page_policy(run["provider"])}
    gateway = _gateway(run["provider"])
    with without_model_api_key():
        async with ControlledBrowserSession(
            {origin},
            artifact_dir,
            origin_headers=origin_headers,
            origin_policies=policies,
            isolation="bubblewrap" if security else "none",
            protected_paths=[database_path, *(security or {}).get("protected_paths", [])],
        ) as session:
            if pages:
                from .workbench_pages import run_pages

                return await run_pages(
                    task, gateway, limits, session, origin, artifact_dir, Path(database_path),
                )
            result = await ReadOnlyAgent(gateway, limits).run(
                task,
                ReadOnlyToolRegistry(session, origin),
                artifact_dir=artifact_dir,
                grader=DemoReadOnlyGrader(database_path),
            )
    return result.to_dict()


async def _watch_parent(supervisor_pid: int) -> None:
    while os.getppid() == supervisor_pid:
        await asyncio.sleep(0.5)


async def _child_attempt(artifact_dir: Path, database_path: str) -> int:
    # Trusted attempt capabilities cross a private stdin pipe, separately from
    # task_json. They never enter process arguments, model context or artifacts.
    payload = sys.stdin.buffer.read(65_537)
    if len(payload) > 65_536:
        return 2
    run = json.loads(payload)
    supervisor_pid = run.pop("supervisor_pid")
    grace = run.pop("shutdown_seconds")
    if type(supervisor_pid) is not int or supervisor_pid <= 0:
        return 2
    if not isinstance(grace, (float, int)) or not math.isfinite(grace) or not 0 < grace <= 3600:
        return 2
    task = asyncio.create_task(_execute(run, artifact_dir, database_path))
    parent_watch = asyncio.create_task(_watch_parent(supervisor_pid))
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGTERM, signal.SIGINT):
        with suppress(NotImplementedError):
            loop.add_signal_handler(signum, task.cancel)
    try:
        done, _ = await asyncio.wait({task, parent_watch}, return_when=asyncio.FIRST_COMPLETED)
        if parent_watch in done and not task.done():
            # A killed supervisor cannot clean up its separate attempt session.
            # Detect reparenting and give our browser lifecycle the same grace.
            task.cancel()
            stopped, _ = await asyncio.wait({task}, timeout=grace)
            if not stopped:
                if os.name == "posix" and os.getpgrp() == os.getpid():
                    os.killpg(os.getpid(), signal.SIGKILL)
                os._exit(1)
        result = await task
        outcome: dict[str, Any] = {"result": result}
    except asyncio.CancelledError:
        outcome = {"error_code": "worker_interrupted"}
    except GatewayError as exc:
        outcome = {"error_code": exc.code}
    except WorkspaceBindingError:
        outcome = {"error_code": "workspace_binding_failed"}
    except BrowserIsolationUnavailable as exc:
        outcome = {"error_code": exc.code}
    except Exception:
        outcome = {"error_code": "worker_execution_failed"}
    finally:
        parent_watch.cancel()
        with suppress(asyncio.CancelledError):
            await parent_watch
    write_json(artifact_dir / "worker-result.json", outcome)
    if os.getppid() != supervisor_pid and os.name == "posix" and os.getpgrp() == os.getpid():
        # There is no surviving supervisor to reap leftover browser descendants.
        # Evidence is closed on disk; terminate our isolated session as a whole.
        os.killpg(os.getpid(), signal.SIGKILL)
    return 0


async def _spawn_attempt(
    run: dict[str, Any], artifact_dir: Path, database_path: str
) -> asyncio.subprocess.Process:
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "browserops_agent.worker",
        "--execute-attempt",
        str(artifact_dir),
        "--database",
        database_path,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
        start_new_session=os.name == "posix",
    )
    try:
        assert process.stdin is not None
        process.stdin.write(
            json.dumps(
                {
                    "task_json": run["task_json"],
                    "provider": run["provider"],
                    "read_path": run.get("read_path", "api"),
                    "supervisor_pid": os.getpid(),
                    "shutdown_seconds": run.get("_shutdown_seconds", 10.0),
                    "_security": run.get("_security"),
                }
            ).encode("utf-8")
        )
        await process.stdin.drain()
        process.stdin.close()
    except BaseException:
        await _stop_attempt(process, 1.0)
        raise
    return process


def _kill_process_group(process: asyncio.subprocess.Process) -> None:
    if os.name == "posix":
        with suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
    elif process.returncode is None:
        with suppress(ProcessLookupError):
            process.kill()


async def _stop_attempt(process: asyncio.subprocess.Process, grace: float) -> None:
    if process.returncode is None:
        with suppress(ProcessLookupError):
            process.terminate()
        try:
            await asyncio.wait_for(process.wait(), timeout=grace)
        except TimeoutError:
            _kill_process_group(process)
            await process.wait()
    # A child may have crashed before closing its browser descendants. Each
    # attempt starts its own POSIX session, so these are only its descendants.
    _kill_process_group(process)


async def _watch_lease(
    queue: DemoStore,
    run: dict[str, Any],
    settings: WorkerSettings,
    stop: asyncio.Event | None,
    context: WorkspaceContext | None = None,
    identity: IdentityStore | None = None,
    service_token: str | None = None,
) -> str:
    while True:
        if stop is not None and stop.is_set():
            return "worker_shutdown"
        try:
            current = await asyncio.to_thread(
                queue.heartbeat_agent_run,
                run["id"],
                worker_id=run["worker_id"],
                lease_token=run["lease_token"],
                lease_seconds=settings.lease_seconds,
            )
            if current is None:
                return "worker_lease_lost"
            if current["cancel_requested_at"] is not None:
                return "cancel_requested"
            if context is not None and identity is not None:
                if not await asyncio.to_thread(_submission_authorized, run, context, identity):
                    return "authorization_revoked"
                if (
                    service_token is None
                    or await asyncio.to_thread(
                        identity.authenticate_service_token, service_token, context=context
                    )
                    is None
                ):
                    return "authorization_revoked"
        except Exception:
            return "worker_heartbeat_failed"
        if stop is None:
            await asyncio.sleep(settings.heartbeat_seconds)
        else:
            try:
                await asyncio.wait_for(stop.wait(), timeout=settings.heartbeat_seconds)
            except TimeoutError:
                pass


def _lost_result(run: dict[str, Any]) -> dict[str, Any]:
    return {
        "run_id": run["id"],
        "attempt_count": run["attempt_count"],
        "status": "lease_lost",
        "error_code": "worker_lease_lost",
    }


async def _finish(
    queue: DemoStore,
    run: dict[str, Any],
    status: str,
    result: dict[str, Any] | None = None,
    code: str | None = None,
) -> dict[str, Any]:
    committed = await asyncio.to_thread(
        queue.finish_agent_run,
        run["id"],
        status,
        json.dumps(result, ensure_ascii=False, sort_keys=True) if result else None,
        code,
        worker_id=run["worker_id"],
        lease_token=run["lease_token"],
    )
    if not committed:
        return _lost_result(run)
    current = await asyncio.to_thread(queue.get_agent_run, run["id"])
    assert current is not None
    return {
        "run_id": current["id"],
        "status": current["status"],
        "attempt_count": current["attempt_count"],
        "error_code": current["error_code"],
        "result": json.loads(current["result_json"]) if current["result_json"] else None,
        "artifacts": current["artifact_dir"],
    }


async def process_one_run_async(
    output_root: str | Path | None = None,
    run_id: str | None = None,
    *,
    queue: DemoStore | None = None,
    worker_id: str | None = None,
    settings: WorkerSettings | None = None,
    stop: asyncio.Event | None = None,
    workspace_id: str | None = None,
    registry: WorkspaceRegistry | None = None,
    identity: IdentityStore | None = None,
) -> dict[str, Any] | None:
    """Resolve one trusted workspace before touching its queue, grader or evidence."""
    from browserops_demo.identity import IdentityStore
    from browserops_demo.security import SecurityConfig, normalize_public_origin
    from browserops_demo.workspaces import WorkspaceRegistry

    config = registry.config if registry is not None else SecurityConfig.from_env()
    owned_identity = False
    owned_registry = False
    context = None
    origin = None
    try:
        if config.mode == "secure":
            if not workspace_id:
                raise ValueError("secure workers require --workspace")
            if registry is not None:
                if identity is not None and identity is not registry.identity:
                    raise ValueError("worker and registry must share the same identity store")
                identity = registry.identity
            if identity is None:
                identity = IdentityStore(config.identity_path)
                owned_identity = True
            if registry is None:
                registry = WorkspaceRegistry(config, identity)
                owned_registry = True
            context = registry.get(workspace_id)
            if queue is not None and queue is not context.store:
                raise ValueError("worker queue must be the trusted workspace store")
            if output_root is not None and Path(output_root).resolve() != context.artifact_root:
                raise ValueError("secure artifacts must remain in the workspace directory")
            queue = context.store
            output_root = context.artifact_root
            origin = normalize_public_origin(
                os.getenv("BROWSEROPS_AGENT_ORIGIN", config.public_origin),
                allow_insecure_http=config.allow_insecure_http,
            )
        elif workspace_id is not None or registry is not None or identity is not None:
            raise ValueError("demo workers cannot accept secure workspace configuration")
        result = await _process_one_run_async(
            output_root,
            run_id,
            queue=queue,
            worker_id=worker_id,
            settings=settings,
            stop=stop,
            context=context,
            identity=identity,
            origin=origin,
        )
        if result is not None and context is not None:
            try:
                result["evidence"] = await asyncio.to_thread(
                    context.store.get_evidence_status,
                    result["run_id"],
                    workspace_id=context.id,
                    data_binding=context.data_binding,
                )
            except Exception:
                # Evidence availability is independent from business success.
                # A storage outage must not invent or downgrade a terminal result.
                result["evidence"] = {
                    "status": "unavailable", "error_code": "evidence_storage_unavailable"
                }
        return result
    finally:
        if owned_registry and registry is not None:
            registry.close()
        if owned_identity and identity is not None:
            identity.close()


async def _process_one_run_async(
    output_root: str | Path | None,
    run_id: str | None,
    *,
    queue: DemoStore | None,
    worker_id: str | None,
    settings: WorkerSettings | None,
    stop: asyncio.Event | None,
    context: WorkspaceContext | None,
    identity: IdentityStore | None,
    origin: str | None,
) -> dict[str, Any] | None:
    """Recover expired read-only work, claim one attempt, and supervise its child."""
    settings = settings or WorkerSettings.from_env()
    queue = queue if queue is not None else _default_queue()
    if queue.db_path == ":memory:":
        raise ValueError("worker execution requires a persistent SQLite database")
    if stop is not None and stop.is_set():
        return None
    worker_id = worker_id or f"worker-{uuid.uuid4().hex}"
    run = await asyncio.to_thread(
        queue.claim_next_agent_run,
        run_id=run_id,
        worker_id=worker_id,
        lease_seconds=settings.lease_seconds,
    )
    if run is None:
        return None
    deadline = asyncio.get_running_loop().time() + settings.attempt_timeout_seconds
    process: asyncio.subprocess.Process | None = None
    monitor: asyncio.Task[str] | None = None
    waiter: asyncio.Task[int] | None = None
    spawner: asyncio.Task[asyncio.subprocess.Process] | None = None
    service_token: str | None = None
    try:
        security = None
        if context is not None and identity is not None:
            if not await asyncio.to_thread(_submission_authorized, run, context, identity):
                return await _finish(queue, run, "failed", code="authorization_revoked")
            service_token = await asyncio.to_thread(
                identity.issue_service_token,
                context.id,
                run["submitted_by"],
                ttl_seconds=min(3600, settings.attempt_timeout_seconds + 60),
                context=context,
                run=run,
            )
            security = {
                "origin": origin,
                "workspace_id": context.id,
                "data_binding": context.data_binding,
                "service_token": service_token,
                "protected_paths": [
                    str(Path(identity.path).resolve().parent),
                    str(context.database_path.parent),
                ],
            }
        if (
            run["provider"] == "compatible"
            and os.getenv("BROWSEROPS_AGENT_ALLOW_COMPATIBLE") != "1"
        ):
            return await _finish(queue, run, "failed", code="compatible_provider_disabled")
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", run["id"]):
            return await _finish(queue, run, "failed", code="invalid_run_id")
        root = Path(
            output_root or os.getenv("BROWSEROPS_AGENT_ARTIFACT_DIR", "artifacts/agent-runs")
        )
        directory = root.resolve() / run["id"] / f"attempt-{run['attempt_count']:03d}"
        if context is not None and not directory.resolve().is_relative_to(context.artifact_root):
            return await _finish(queue, run, "failed", code="workspace_artifact_path_invalid")
        directory.mkdir(parents=True, exist_ok=False)
        registered = await asyncio.to_thread(
            queue.set_agent_run_artifact_dir,
            run["id"],
            str(directory),
            worker_id=worker_id,
            lease_token=run["lease_token"],
        )
        if not registered:
            # Registration can race with cancellation while the lease is still
            # ours. Finish uses the fence again; never leave this live owner idle.
            current = await asyncio.to_thread(queue.get_agent_run, run["id"])
            if current is not None and current["cancel_requested_at"] is not None:
                return await _finish(queue, run, "cancelled", code="cancel_requested")
            return _lost_result(run)
        current = await asyncio.to_thread(
            queue.heartbeat_agent_run,
            run["id"],
            worker_id=worker_id,
            lease_token=run["lease_token"],
            lease_seconds=settings.lease_seconds,
        )
        if current is None:
            return _lost_result(run)
        if current["cancel_requested_at"] is not None:
            return await _finish(queue, run, "cancelled", code="cancel_requested")
        monitor = asyncio.create_task(
            _watch_lease(queue, run, settings, stop, context, identity, service_token)
        )
        spawner = asyncio.create_task(
            _spawn_attempt(
                {**run, "_shutdown_seconds": settings.shutdown_seconds, "_security": security},
                directory,
                str(Path(queue.db_path).resolve()),
            )
        )
        launched, _ = await asyncio.wait(
            {spawner, monitor},
            timeout=max(0, deadline - asyncio.get_running_loop().time()),
            return_when=asyncio.FIRST_COMPLETED,
        )
        if spawner not in launched:
            spawner.cancel()
            with suppress(asyncio.CancelledError):
                process = await spawner
            if process is not None:
                await _stop_attempt(process, settings.shutdown_seconds)
            reason = monitor.result() if monitor in launched else "worker_deadline_exceeded"
            if reason in {"worker_lease_lost", "worker_heartbeat_failed"}:
                return _lost_result(run)
            status = "cancelled" if reason == "cancel_requested" else "failed"
            return await _finish(queue, run, status, code=reason)
        process = spawner.result()
        waiter = asyncio.create_task(process.wait())
        done, _ = await asyncio.wait(
            {waiter, monitor},
            timeout=max(0, deadline - asyncio.get_running_loop().time()),
            return_when=asyncio.FIRST_COMPLETED,
        )
        if monitor in done:
            reason = monitor.result()
            await _stop_attempt(process, settings.shutdown_seconds)
            if reason in {"worker_lease_lost", "worker_heartbeat_failed"}:
                return _lost_result(run)
            status = "cancelled" if reason == "cancel_requested" else "failed"
            return await _finish(queue, run, status, code=reason)
        if waiter not in done:
            await _stop_attempt(process, settings.shutdown_seconds)
            return await _finish(queue, run, "failed", code="worker_deadline_exceeded")
        if waiter.result() != 0:
            return await _finish(queue, run, "failed", code="worker_process_failed")
        if context is not None and identity is not None:
            if (
                not await asyncio.to_thread(_submission_authorized, run, context, identity)
                or service_token is None
                or await asyncio.to_thread(
                    identity.authenticate_service_token, service_token, context=context
                )
                is None
            ):
                return await _finish(queue, run, "failed", code="authorization_revoked")
        result_file = directory / "worker-result.json"
        if result_file.stat().st_size > 2_000_000:
            return await _finish(queue, run, "failed", code="worker_result_too_large")
        outcome = json.loads(result_file.read_text(encoding="utf-8"))
        result = outcome.get("result")
        if not isinstance(result, dict):
            return await _finish(
                queue, run, "failed", code=outcome.get("error_code", "worker_execution_failed")
            )
        status = result.get("status")
        terminal = status if status in {"verified", "completed_unverified"} else "failed"
        return await _finish(queue, run, terminal, result, result.get("error_code"))
    except asyncio.CancelledError:
        if process is not None:
            await _stop_attempt(process, settings.shutdown_seconds)
        with suppress(Exception):
            await _finish(queue, run, "failed", code="worker_interrupted")
        raise
    except Exception:
        if process is not None:
            await _stop_attempt(process, settings.shutdown_seconds)
        try:
            return await _finish(queue, run, "failed", code="worker_execution_failed")
        except Exception:
            # Database unavailable: leave the lease to expire, never invent a
            # successful commit or persist provider/page/credential exception text.
            return _lost_result(run)
    finally:
        if spawner is not None:
            if not spawner.done():
                spawner.cancel()
            # A successful launch can race with cancellation/deadline delivery.
            # Retrieve its handle even if control never reached the assignment.
            with suppress(asyncio.CancelledError, Exception):
                spawned = await spawner
                if process is None:
                    process = spawned
        if monitor is not None:
            monitor.cancel()
            with suppress(asyncio.CancelledError):
                await monitor
        if process is not None:
            await _stop_attempt(process, settings.shutdown_seconds)
        if waiter is not None:
            with suppress(asyncio.CancelledError):
                await waiter
        if service_token is not None and identity is not None:
            try:
                identity.revoke_service_token(service_token)
            except Exception:
                # A committed terminal/cancelled/replaced lease denies this
                # capability independently of token-row cleanup. If storage also
                # prevented that transition, ordinary lease/TTL limits still
                # apply. Preserve any committed result and recover after exit.
                print(
                    json.dumps({
                        "run_id": run["id"],
                        "error_code": "service_token_cleanup_unavailable",
                    }),
                    file=sys.stderr,
                    flush=True,
                )
        if context is not None:
            # Capture only after all child shutdown paths have completed. The
            # terminal-attempt fence also prevents an old supervisor from sealing
            # a replacement worker's directory. Recovery after process death is a
            # host-only reconcile operation, never another browser execution.
            from browserops_demo.evidence_lifecycle import reconcile_terminal_evidence

            try:
                await asyncio.to_thread(
                    reconcile_terminal_evidence,
                    context,
                    run["id"],
                    expected_attempt=run["attempt_count"],
                )
            except Exception:
                # No raw path, credential or provider exception is printed. The
                # API exposes missing/failed evidence separately from run status.
                print(
                    json.dumps({
                        "run_id": run["id"],
                        "error_code": "evidence_capture_unavailable",
                    }),
                    file=sys.stderr,
                    flush=True,
                )


def process_one_run(
    output_root: str | Path | None = None,
    run_id: str | None = None,
    *,
    queue: DemoStore | None = None,
    worker_id: str | None = None,
    settings: WorkerSettings | None = None,
    workspace_id: str | None = None,
    registry: WorkspaceRegistry | None = None,
    identity: IdentityStore | None = None,
) -> dict[str, Any] | None:
    return asyncio.run(
        process_one_run_async(
            output_root,
            run_id,
            queue=queue,
            worker_id=worker_id,
            settings=settings,
            workspace_id=workspace_id,
            registry=registry,
            identity=identity,
        )
    )


async def _watch_presence(
    context: WorkspaceContext,
    instance_id: str,
    interval: float,
    finished: asyncio.Event,
    stop: asyncio.Event,
) -> bool:
    """Refresh process presence while idle, executing, or sealing evidence.

    This task does not renew task leases or authorize business reads. A failed
    presence write stops this supervisor through its existing bounded shutdown
    path; a hard kill naturally leaves an expired registration.
    """
    while not finished.is_set():
        try:
            await asyncio.wait_for(finished.wait(), timeout=interval)
        except TimeoutError:
            try:
                changed = await asyncio.to_thread(
                    context.store.heartbeat_worker_presence,
                    instance_id=instance_id,
                    workspace_id=context.id,
                    data_binding=context.data_binding,
                )
                if not changed:
                    raise ValueError("worker presence registration is unavailable")
            except Exception:
                print(
                    json.dumps({"error_code": "worker_presence_unavailable"}),
                    file=sys.stderr, flush=True,
                )
                stop.set()
                return True
    return False


async def _serve(args: argparse.Namespace) -> int:
    from browserops_demo.identity import IdentityStore
    from browserops_demo.monitoring import presence_interval_from_env
    from browserops_demo.security import SecurityConfig
    from browserops_demo.workspaces import WorkspaceRegistry

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGTERM, signal.SIGINT):
        with suppress(NotImplementedError):
            loop.add_signal_handler(signum, stop.set)
    settings = WorkerSettings.from_env()
    worker_id = args.worker_id or f"worker-{uuid.uuid4().hex}"
    config = SecurityConfig.from_env()
    identity = None
    registry = None
    context = None
    instance_id = uuid.uuid4().hex
    registered = False
    presence_finished = asyncio.Event()
    presence_task: asyncio.Task[bool] | None = None
    presence_failed = False
    exit_code = 0
    try:
        if config.mode == "secure":
            if not args.workspace:
                raise ValueError("secure workers require --workspace")
            interval = presence_interval_from_env()
            identity = IdentityStore(config.identity_path)
            registry = WorkspaceRegistry(config, identity)
            context = registry.get(args.workspace)
            if (
                args.output_root is not None
                and Path(args.output_root).resolve() != context.artifact_root
            ):
                raise ValueError("secure artifacts must remain in the workspace directory")
            await asyncio.to_thread(
                context.store.register_worker_presence,
                instance_id=instance_id, worker_id=worker_id,
                workspace_id=context.id, data_binding=context.data_binding,
                ttl_seconds=3 * interval,
            )
            registered = True
            presence_task = asyncio.create_task(
                _watch_presence(context, instance_id, interval, presence_finished, stop)
            )
        while not stop.is_set():
            result = await process_one_run_async(
                args.output_root,
                args.run_id,
                worker_id=worker_id,
                settings=settings,
                stop=stop,
                workspace_id=args.workspace,
                registry=registry,
                identity=identity,
            )
            if result is not None or not args.loop:
                print(
                    json.dumps(result or {"status": "queue_empty"}, ensure_ascii=False), flush=True
                )
            if not args.loop:
                exit_code = (
                    0 if result is None or result["status"] in {
                        "verified", "completed_unverified", "cancelled",
                    } else 1
                )
                break
            if result is None:
                try:
                    await asyncio.wait_for(stop.wait(), timeout=settings.poll_seconds)
                except TimeoutError:
                    pass
    finally:
        presence_finished.set()
        try:
            if presence_task is not None:
                presence_failed = await presence_task
            if registered and context is not None:
                try:
                    stopped = await asyncio.to_thread(
                        context.store.stop_worker_presence,
                        instance_id=instance_id,
                        workspace_id=context.id,
                        data_binding=context.data_binding,
                    )
                    if not stopped:
                        raise ValueError("worker presence registration is unavailable")
                except Exception:
                    presence_failed = True
                    print(
                        json.dumps({"error_code": "worker_presence_shutdown_unavailable"}),
                        file=sys.stderr, flush=True,
                    )
        finally:
            # The maintenance guard must cover idle polling as well as attempts.
            # Close the shared registry only after the heartbeat task has drained.
            try:
                if registry is not None:
                    registry.close()
            finally:
                if identity is not None:
                    identity.close()
    return 2 if presence_failed else exit_code


def add_worker_arguments(parser: argparse.ArgumentParser) -> None:
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--once", action="store_true", help="process at most one run (default)")
    mode.add_argument("--loop", action="store_true", help="keep polling; stop on SIGINT/SIGTERM")
    parser.add_argument("--run-id", help="claim only this run; incompatible with --loop")
    parser.add_argument("--worker-id", help="operator label; defaults to a unique worker identity")
    parser.add_argument("--output-root", type=Path)
    parser.add_argument("--workspace", help="trusted workspace ID; required in secure mode")


def run_worker_command(args: argparse.Namespace) -> int:
    if args.loop and args.run_id:
        raise ValueError("--run-id cannot be combined with --loop")
    return asyncio.run(_serve(args))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    add_worker_arguments(parser)
    parser.add_argument("--execute-attempt", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--database", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    try:
        if args.execute_attempt is not None:
            if args.database is None:
                return 2
            return asyncio.run(_child_attempt(args.execute_attempt, args.database))
        return run_worker_command(args)
    except (OSError, ValueError):
        print("Worker configuration or storage could not be opened.", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
