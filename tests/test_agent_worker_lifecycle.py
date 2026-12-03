"""Exercise worker supervision with real child processes and the SQLite queue."""

from __future__ import annotations

import asyncio
import json
import os
import signal
import sqlite3
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from browserops_agent import worker
from browserops_demo.store import DemoStore


@pytest.fixture(autouse=True)
def explicit_demo_worker_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BROWSEROPS_AUTH_MODE", "demo")

_SUCCESS_CHILD = """
import json, sys, time
from pathlib import Path
directory = Path(sys.argv[1])
(directory / "child-ready").write_text("ready")
time.sleep(float(sys.argv[2]))
(directory / "worker-result.json").write_text(json.dumps({
    "result": {"status": "verified", "error_code": None, "answer": {"rows": []}}
}))
"""

_SLEEPING_CHILD = """
import sys, time
from pathlib import Path
(Path(sys.argv[1]) / "child-ready").write_text("ready")
time.sleep(30)
"""

_STUBBORN_CHILD = """
import signal, sys, time
from pathlib import Path
signal.signal(signal.SIGTERM, signal.SIG_IGN)
(Path(sys.argv[1]) / "child-ready").write_text("ready")
time.sleep(30)
"""


@pytest.fixture
def queue(tmp_path: Path) -> Iterator[DemoStore]:
    instance = DemoStore(tmp_path / "worker.sqlite3")
    try:
        yield instance
    finally:
        instance.close()


@pytest.fixture
async def children():
    processes: list[asyncio.subprocess.Process] = []
    yield processes
    # Cleanup also runs after an assertion fails, so a regression cannot leave a
    # 30-second test child behind. Tests assert exit before reaching this fallback.
    for process in processes:
        if process.returncode is None:
            try:
                if os.name == "posix":
                    os.killpg(process.pid, signal.SIGKILL)
                else:
                    process.kill()
            except ProcessLookupError:
                pass
            await asyncio.wait_for(process.wait(), timeout=3)


def _enqueue(queue: DemoStore, provider: str = "fixture") -> str:
    task = {
        "task_id": "WORKER-LIFECYCLE-001",
        "instruction": "Find customer CUST-0005 and return its complete record.",
        "goal": {"kind": "customer_lookup", "customer_id": "CUST-0005"},
    }
    record, created = queue.create_agent_run(
        run_id="RUN-WORKER-LIFECYCLE-001", task_id=task["task_id"],
        task_json=json.dumps(task), provider=provider,
        idempotency_key="worker-lifecycle-key",
    )
    assert created
    return record["id"]


def _saved(queue: DemoStore, run_id: str) -> dict[str, Any]:
    record = queue.get_agent_run(run_id)
    assert record is not None
    return record


def _settings(**overrides: float) -> worker.WorkerSettings:
    values = {
        "lease_seconds": 2.0,
        "heartbeat_seconds": 0.05,
        "attempt_timeout_seconds": 4.0,
        "shutdown_seconds": 0.15,
        "poll_seconds": 0.05,
    }
    return worker.WorkerSettings(**(values | overrides))


def _install_child(
    monkeypatch: pytest.MonkeyPatch,
    children: list[asyncio.subprocess.Process],
    script: str,
    *arguments: str,
) -> None:
    async def spawn(run, artifact_dir: Path, database_path: str):
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-c", script, str(artifact_dir), *arguments,
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
            start_new_session=os.name == "posix",
        )
        children.append(process)
        return process

    monkeypatch.setattr(worker, "_spawn_attempt", spawn)


async def _wait_until(predicate: Callable[[], bool], timeout: float = 3.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() >= deadline:
            raise AssertionError("child did not reach the expected state before timeout")
        await asyncio.sleep(0.01)


def _ready(queue: DemoStore, run_id: str) -> bool:
    directory = _saved(queue, run_id)["artifact_dir"]
    return directory is not None and (Path(directory) / "child-ready").exists()


async def test_heartbeats_keep_a_real_child_owned_past_initial_lease(
    queue: DemoStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, children
) -> None:
    run_id = _enqueue(queue)
    _install_child(monkeypatch, children, _SUCCESS_CHILD, "1.1")
    operation = asyncio.create_task(worker.process_one_run_async(
        tmp_path / "runs", run_id, queue=queue,
        settings=_settings(lease_seconds=0.6),
    ))
    await _wait_until(lambda: _ready(queue, run_id))
    initial_expiry = _saved(queue, run_id)["lease_expires_at"]
    await _wait_until(lambda: time.time() > initial_expiry + 0.05)
    current = _saved(queue, run_id)
    assert current["status"] == "running"
    assert current["lease_expires_at"] > initial_expiry
    assert queue.recover_expired_agent_runs() == 0
    result = await asyncio.wait_for(operation, timeout=3)
    assert result is not None and result["status"] == "verified"
    assert children[0].returncode == 0
    assert _saved(queue, run_id)["attempt_count"] == 1


async def test_running_cancellation_stops_real_child_and_discards_success(
    queue: DemoStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, children
) -> None:
    run_id = _enqueue(queue)
    _install_child(monkeypatch, children, _SLEEPING_CHILD)
    operation = asyncio.create_task(worker.process_one_run_async(
        tmp_path / "runs", run_id, queue=queue, settings=_settings(),
    ))
    await _wait_until(lambda: _ready(queue, run_id))
    assert children[0].returncode is None
    queue.request_agent_run_cancel(run_id)
    result = await asyncio.wait_for(operation, timeout=3)
    assert result is not None and result["status"] == "cancelled"
    assert children[0].returncode is not None
    final = _saved(queue, run_id)
    assert final["status"] == "cancelled"
    assert final["result_json"] is None
    assert final["lease_token"] is None


@pytest.mark.skipif(os.name != "posix", reason="POSIX signal and process-group behavior")
async def test_deadline_kills_child_that_ignores_sigterm(
    queue: DemoStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, children
) -> None:
    run_id = _enqueue(queue)
    _install_child(monkeypatch, children, _STUBBORN_CHILD)
    operation = asyncio.create_task(worker.process_one_run_async(
        tmp_path / "runs", run_id, queue=queue,
        settings=_settings(attempt_timeout_seconds=0.7, shutdown_seconds=0.1),
    ))
    await _wait_until(lambda: _ready(queue, run_id))
    result = await asyncio.wait_for(operation, timeout=3)
    assert result is not None and result["status"] == "failed"
    assert result["error_code"] == "worker_deadline_exceeded"
    assert children[0].returncode == -signal.SIGKILL
    assert _saved(queue, run_id)["status"] == "failed"


async def test_lost_lease_stops_child_and_never_overwrites_new_attempt(
    queue: DemoStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, children
) -> None:
    clock = [1_000.0]
    monkeypatch.setattr(queue, "_queue_now", lambda: clock[0])
    run_id = _enqueue(queue)
    _install_child(monkeypatch, children, _SLEEPING_CHILD)
    operation = asyncio.create_task(worker.process_one_run_async(
        tmp_path / "runs", run_id, queue=queue,
        worker_id="old-worker", settings=_settings(),
    ))
    await _wait_until(lambda: _ready(queue, run_id))
    old = _saved(queue, run_id)
    clock[0] = old["lease_expires_at"]
    new = queue.claim_next_agent_run(run_id, worker_id="replacement-worker", lease_seconds=10.0)
    assert new is not None
    assert new["attempt_count"] == 2
    result = await asyncio.wait_for(operation, timeout=3)
    assert result is not None and result["status"] == "lease_lost"
    assert children[0].returncode is not None
    current = _saved(queue, run_id)
    assert current["worker_id"] == "replacement-worker"
    assert current["lease_token"] == new["lease_token"]
    assert current["status"] == "running"
    assert current["result_json"] is None


async def test_unexpected_process_exit_is_a_stable_secret_free_failure(
    queue: DemoStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, children
) -> None:
    run_id = _enqueue(queue)
    _install_child(
        monkeypatch, children,
        'import sys; print("provider-token-must-not-leak", file=sys.stderr); sys.exit(23)',
    )
    result = await worker.process_one_run_async(
        tmp_path / "runs", run_id, queue=queue, settings=_settings(),
    )
    assert result is not None and result["status"] == "failed"
    assert result["error_code"] == "worker_process_failed"
    assert children[0].returncode == 23
    assert "provider-token-must-not-leak" not in json.dumps(_saved(queue, run_id))


async def test_disabled_compatible_provider_never_launches_a_process(
    queue: DemoStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id = _enqueue(queue, provider="compatible")
    monkeypatch.delenv("BROWSEROPS_AGENT_ALLOW_COMPATIBLE", raising=False)
    spawned = False

    async def unexpected_spawn(*args):
        nonlocal spawned
        spawned = True
        raise AssertionError("disabled provider must not launch")

    monkeypatch.setattr(worker, "_spawn_attempt", unexpected_spawn)
    result = await worker.process_one_run_async(
        tmp_path / "runs", run_id, queue=queue, settings=_settings(),
    )
    assert spawned is False
    assert result is not None and result["status"] == "failed"
    assert result["error_code"] == "compatible_provider_disabled"
    assert _saved(queue, run_id)["artifact_dir"] is None


async def test_cancellation_before_artifact_registration_finishes_without_spawn(
    queue: DemoStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id = _enqueue(queue)
    original_register = queue.set_agent_run_artifact_dir
    spawned = False

    def concurrent_cancel(*args, **kwargs):
        queue.request_agent_run_cancel(run_id)
        return original_register(*args, **kwargs)

    async def unexpected_spawn(*args):
        nonlocal spawned
        spawned = True
        raise AssertionError("cancelled attempt must not launch")

    monkeypatch.setattr(queue, "set_agent_run_artifact_dir", concurrent_cancel)
    monkeypatch.setattr(worker, "_spawn_attempt", unexpected_spawn)
    result = await worker.process_one_run_async(
        tmp_path / "runs", run_id, queue=queue, settings=_settings(),
    )
    assert result is not None and result["status"] == "cancelled"
    assert spawned is False
    assert _saved(queue, run_id)["status"] == "cancelled"
    assert _saved(queue, run_id)["lease_token"] is None


async def test_attempt_deadline_includes_slow_process_launch(
    queue: DemoStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id = _enqueue(queue)
    launch_cancelled = asyncio.Event()

    async def slow_launch(*args):
        try:
            await asyncio.Event().wait()
        finally:
            launch_cancelled.set()

    monkeypatch.setattr(worker, "_spawn_attempt", slow_launch)
    result = await asyncio.wait_for(worker.process_one_run_async(
        tmp_path / "runs", run_id, queue=queue,
        settings=_settings(attempt_timeout_seconds=0.15),
    ), timeout=2)
    assert launch_cancelled.is_set()
    assert result is not None and result["status"] == "failed"
    assert result["error_code"] == "worker_deadline_exceeded"
    assert _saved(queue, run_id)["status"] == "failed"


@pytest.mark.parametrize("caller_cancel", [False, True])
async def test_child_returned_during_launch_cancellation_is_still_reaped(
    queue: DemoStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, children,
    caller_cancel: bool,
) -> None:
    run_id = _enqueue(queue)
    launched = asyncio.Event()

    async def racing_launch(run, artifact_dir: Path, database_path: str):
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-c", _SLEEPING_CHILD, str(artifact_dir),
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
            start_new_session=os.name == "posix",
        )
        children.append(process)
        launched.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            # Model a launch that completes concurrently with cancellation: the
            # awaiter receives the real Process instead of CancelledError.
            return process

    monkeypatch.setattr(worker, "_spawn_attempt", racing_launch)
    operation = asyncio.create_task(worker.process_one_run_async(
        tmp_path / "runs", run_id, queue=queue,
        settings=_settings(attempt_timeout_seconds=0.3),
    ))
    await asyncio.wait_for(launched.wait(), timeout=2)
    if caller_cancel:
        operation.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(operation, timeout=2)
    else:
        result = await asyncio.wait_for(operation, timeout=2)
        assert result is not None and result["error_code"] == "worker_deadline_exceeded"
    assert children[0].returncode is not None
    assert _saved(queue, run_id)["status"] == "failed"


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("BROWSEROPS_AGENT_LEASE_SECONDS", "nan"),
        ("BROWSEROPS_AGENT_HEARTBEAT_SECONDS", "30"),
        ("BROWSEROPS_AGENT_ATTEMPT_TIMEOUT_SECONDS", "-1"),
    ],
)
async def test_invalid_worker_configuration_is_rejected_before_claim(
    queue: DemoStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    run_id = _enqueue(queue)
    monkeypatch.setenv(name, value)
    with pytest.raises(ValueError):
        await worker.process_one_run_async(tmp_path / "runs", run_id, queue=queue)
    saved = _saved(queue, run_id)
    assert saved["status"] == "queued"
    assert saved["attempt_count"] == 0
    assert saved["artifact_dir"] is None


async def test_in_memory_queue_is_rejected_before_claim(tmp_path: Path) -> None:
    queue = DemoStore(":memory:")
    try:
        run_id = _enqueue(queue)
        with pytest.raises(ValueError, match="persistent SQLite database"):
            await worker.process_one_run_async(
                tmp_path / "runs", run_id, queue=queue, settings=_settings(),
            )
        saved = _saved(queue, run_id)
        assert saved["status"] == "queued"
        assert saved["attempt_count"] == 0
    finally:
        queue.close()


async def test_graceful_shutdown_stops_child_and_persists_interruption(
    queue: DemoStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, children
) -> None:
    run_id = _enqueue(queue)
    _install_child(monkeypatch, children, _SLEEPING_CHILD)
    stop = asyncio.Event()
    operation = asyncio.create_task(worker.process_one_run_async(
        tmp_path / "runs", run_id, queue=queue, settings=_settings(), stop=stop,
    ))
    await _wait_until(lambda: _ready(queue, run_id))
    stop.set()
    result = await asyncio.wait_for(operation, timeout=3)
    assert result is not None and result["status"] == "failed"
    assert result["error_code"] == "worker_shutdown"
    assert children[0].returncode is not None
    assert _saved(queue, run_id)["status"] == "failed"


async def test_async_caller_cancellation_cleans_up_child(
    queue: DemoStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, children
) -> None:
    run_id = _enqueue(queue)
    _install_child(monkeypatch, children, _SLEEPING_CHILD)
    operation = asyncio.create_task(worker.process_one_run_async(
        tmp_path / "runs", run_id, queue=queue, settings=_settings(),
    ))
    await _wait_until(lambda: _ready(queue, run_id))
    operation.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(operation, timeout=3)
    assert children[0].returncode is not None
    saved = _saved(queue, run_id)
    assert saved["status"] == "failed"
    assert saved["error_code"] == "worker_interrupted"


@pytest.mark.skipif(os.name != "posix", reason="POSIX SIGTERM handler")
async def test_cli_polling_worker_exits_cleanly_on_sigterm(tmp_path: Path, children) -> None:
    path = tmp_path / "cli-worker.sqlite3"
    environment = os.environ | {
        "BROWSEROPS_DEMO_DB_PATH": str(path),
        "BROWSEROPS_AGENT_POLL_SECONDS": "0.05",
        "BROWSEROPS_AGENT_LEASE_SECONDS": "2",
        "BROWSEROPS_AGENT_HEARTBEAT_SECONDS": "0.05",
    }
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "browserops_agent.worker", "--loop",
        "--output-root", str(tmp_path / "runs"),
        env=environment, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        start_new_session=True,
    )
    children.append(process)

    def initialized() -> bool:
        if not path.exists():
            return False
        try:
            with sqlite3.connect(path, timeout=0.1) as connection:
                return connection.execute(
                    "SELECT version FROM browserops_schema_meta WHERE name = 'agent_queue'"
                ).fetchone() is not None
        except sqlite3.OperationalError:
            return False

    await _wait_until(initialized)
    process.send_signal(signal.SIGTERM)
    stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=3)
    assert process.returncode == 0
    assert stderr == b""
    assert stdout in {b"", b'{"status": "queue_empty"}\n'}


def _process_is_running(pid: int) -> bool:
    # Linux CI can retain an adopted process as a zombie until PID 1 reaps it.
    # A zombie has exited and cannot continue browser/provider work.
    process_status = Path(f"/proc/{pid}/stat")
    if process_status.exists():
        try:
            return process_status.read_text().rsplit(")", 1)[1].split()[0] != "Z"
        except FileNotFoundError:
            return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False


@pytest.mark.skipif(os.name != "posix", reason="POSIX reparenting and process-group cleanup")
@pytest.mark.parametrize("stubborn", [False, True])
async def test_attempt_detects_killed_supervisor_and_stops_itself(
    tmp_path: Path, children, stubborn: bool,
) -> None:
    directory = tmp_path / "orphan-attempt"
    directory.mkdir()
    child_script = """
import asyncio, os, subprocess, sys
from pathlib import Path
from browserops_agent import worker

async def execute(run, artifact_dir, database_path):
    grandchild = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    (artifact_dir / "grandchild-pid").write_text(str(grandchild.pid))
    (artifact_dir / "child-ready").write_text(str(os.getpid()))
    try:
        while True:
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                if sys.argv[2] != "stubborn":
                    raise
    finally:
        (artifact_dir / "child-cleaned").write_text("cleaned")

worker._execute = execute
raise SystemExit(asyncio.run(worker._child_attempt(Path(sys.argv[1]), "unused.sqlite3")))
"""
    supervisor_script = """
import json, os, subprocess, sys, time
from pathlib import Path
directory = Path(sys.argv[1])
child = subprocess.Popen(
    [sys.executable, "-c", sys.argv[3], str(directory), sys.argv[2]],
    stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    start_new_session=True,
)
child.stdin.write(json.dumps({
    "task_json": "{}", "provider": "fixture",
    "supervisor_pid": os.getpid(), "shutdown_seconds": 0.15,
}).encode())
child.stdin.close()
(directory / "attempt-pid").write_text(str(child.pid))
while True:
    time.sleep(1)
"""
    supervisor = await asyncio.create_subprocess_exec(
        sys.executable, "-c", supervisor_script, str(directory),
        "stubborn" if stubborn else "cooperative", child_script,
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
        start_new_session=True,
    )
    children.append(supervisor)
    attempt_pid: int | None = None
    grandchild_pid: int | None = None
    try:
        await _wait_until(lambda: (directory / "child-ready").exists())
        attempt_pid = int((directory / "attempt-pid").read_text())
        grandchild_pid = int((directory / "grandchild-pid").read_text())
        assert _process_is_running(attempt_pid)
        assert _process_is_running(grandchild_pid)
        supervisor.kill()  # No parent finally/TERM handler can run after SIGKILL.
        await asyncio.wait_for(supervisor.wait(), timeout=2)
        assert supervisor.returncode == -signal.SIGKILL
        await _wait_until(lambda: not _process_is_running(attempt_pid), timeout=3)
        await _wait_until(lambda: not _process_is_running(grandchild_pid), timeout=3)
        outcome_path = directory / "worker-result.json"
        if stubborn:
            # The child guard must escalate when browser cleanup refuses cancellation.
            assert not outcome_path.exists()
        else:
            assert (directory / "child-cleaned").read_text() == "cleaned"
            assert json.loads(outcome_path.read_text()) == {"error_code": "worker_interrupted"}
    finally:
        if attempt_pid is None and (directory / "attempt-pid").exists():
            attempt_pid = int((directory / "attempt-pid").read_text())
        if attempt_pid is not None:
            try:
                os.killpg(attempt_pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
