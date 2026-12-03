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

from browserops_browser import ControlledBrowserSession

from .contracts import AgentTask, RunLimits
from .fixture import FixtureGateway
from .gateway import GatewayConfig, GatewayError, ModelGateway, OpenAICompatibleGateway
from .grader import DemoReadOnlyGrader
from .runtime import ReadOnlyAgent
from .tools import ReadOnlyToolRegistry
from .trace import write_json

if TYPE_CHECKING:
    from browserops_demo.store import DemoStore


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
    origin = os.getenv("BROWSEROPS_AGENT_ORIGIN", "http://127.0.0.1:3100")
    limits = RunLimits(
        max_steps=int(os.getenv("BROWSEROPS_AGENT_MAX_STEPS", "8")),
        timeout_seconds=float(os.getenv("BROWSEROPS_AGENT_TIMEOUT_SECONDS", "90")),
    )
    gateway = _gateway(run["provider"])
    async with ControlledBrowserSession({origin}, artifact_dir) as session:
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
    # Only trusted task/provider data crosses stdin. Credentials remain environment
    # configuration, and lease capabilities never enter model context or artifacts.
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
                    "supervisor_pid": os.getpid(),
                    "shutdown_seconds": run.get("_shutdown_seconds", 10.0),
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
        except Exception:
            return "worker_heartbeat_failed"
        if current is None:
            return "worker_lease_lost"
        if current["cancel_requested_at"] is not None:
            return "cancel_requested"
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
    try:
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
        monitor = asyncio.create_task(_watch_lease(queue, run, settings, stop))
        spawner = asyncio.create_task(
            _spawn_attempt(
                {**run, "_shutdown_seconds": settings.shutdown_seconds},
                directory, str(Path(queue.db_path).resolve()),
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


def process_one_run(
    output_root: str | Path | None = None,
    run_id: str | None = None,
    *,
    queue: DemoStore | None = None,
    worker_id: str | None = None,
    settings: WorkerSettings | None = None,
) -> dict[str, Any] | None:
    return asyncio.run(
        process_one_run_async(
            output_root,
            run_id,
            queue=queue,
            worker_id=worker_id,
            settings=settings,
        )
    )


async def _serve(args: argparse.Namespace) -> int:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGTERM, signal.SIGINT):
        with suppress(NotImplementedError):
            loop.add_signal_handler(signum, stop.set)
    settings = WorkerSettings.from_env()
    worker_id = args.worker_id or f"worker-{uuid.uuid4().hex}"
    while not stop.is_set():
        result = await process_one_run_async(
            args.output_root,
            args.run_id,
            worker_id=worker_id,
            settings=settings,
            stop=stop,
        )
        if result is not None or not args.loop:
            print(json.dumps(result or {"status": "queue_empty"}, ensure_ascii=False), flush=True)
        if not args.loop:
            return (
                0
                if result is None
                or result["status"]
                in {
                    "verified",
                    "completed_unverified",
                    "cancelled",
                }
                else 1
            )
        if result is None:
            try:
                await asyncio.wait_for(stop.wait(), timeout=settings.poll_seconds)
            except TimeoutError:
                pass
    return 0


def add_worker_arguments(parser: argparse.ArgumentParser) -> None:
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--once", action="store_true", help="process at most one run (default)")
    mode.add_argument("--loop", action="store_true", help="keep polling; stop on SIGINT/SIGTERM")
    parser.add_argument("--run-id", help="claim only this run; incompatible with --loop")
    parser.add_argument("--worker-id", help="operator label; defaults to a unique worker identity")
    parser.add_argument("--output-root", type=Path)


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
