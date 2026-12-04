"""Owned-process cleanup and measurement deadlines without a Chromium dependency."""

from __future__ import annotations

import asyncio
import errno
import math
import os
import signal
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from browserops_agent.benchmarks import processes
from browserops_agent.benchmarks.common import BenchmarkFailure, wait_until
from browserops_agent.worker import WorkerSettings


def _stat(pid: int, *, comm: str = "worker", state: str = "S", start: int = 1234) -> str:
    # Linux stat fields 3..22: state, eighteen fields, then process start time.
    return f"{pid} ({comm}) {state} " + " ".join(["0"] * 18 + [str(start)]) + " 0 0\n"


def test_proc_identity_parses_spaces_and_closing_parentheses_in_comm(monkeypatch) -> None:
    monkeypatch.setattr(
        Path, "read_text", lambda self: _stat(42, comm="a ) child (worker)", start=98)
    )
    assert processes.process_identity(42) == (processes.ProcessIdentity(42, 98), "S")


@pytest.mark.parametrize("value", ["", "42 (short) S", "42 (bad) S " + "0 " * 18 + "bad"])
def test_truncated_or_invalid_proc_identity_is_unavailable(monkeypatch, value) -> None:
    monkeypatch.setattr(Path, "read_text", lambda self: value)
    assert processes.process_identity(42) is None


def test_disappeared_proc_entry_is_unavailable(monkeypatch) -> None:
    def vanished(_path):
        raise FileNotFoundError

    monkeypatch.setattr(Path, "read_text", vanished)
    assert processes.process_identity(42) is None


@pytest.mark.parametrize(
    ("start", "state", "expected"),
    [(98, "S", True), (98, "R", True), (98, "Z", False), (98, "X", False), (99, "S", False)],
)
def test_liveness_rejects_recycled_ids_and_zombies(monkeypatch, start, state, expected) -> None:
    monkeypatch.setattr(
        processes, "process_identity", lambda pid: (processes.ProcessIdentity(pid, start), state)
    )
    assert processes.is_running(processes.ProcessIdentity(42, 98)) is expected


def test_descendants_include_children_of_nonleader_threads_and_deduplicate(monkeypatch) -> None:
    threads = {1: [1, 11], 2: [2], 3: [3], 4: [4]}
    children = {
        "/proc/1/task/1/children": "2",
        "/proc/1/task/11/children": "3 2",
        "/proc/2/task/2/children": "4",
    }
    monkeypatch.setattr(
        processes,
        "_process_stat",
        lambda pid: (processes.ProcessIdentity(pid, pid * 10), "S", {2: 1, 3: 1, 4: 2}.get(pid, 0)),
    )
    monkeypatch.setattr(
        Path,
        "iterdir",
        lambda p: iter(
            Path(f"/proc/{p.parts[2]}/task/{tid}") for tid in threads.get(int(p.parts[2]), [])
        ),
    )
    monkeypatch.setattr(Path, "read_text", lambda p: children.get(str(p), ""))
    assert processes.descendants(1) == {
        processes.ProcessIdentity(2, 20),
        processes.ProcessIdentity(3, 30),
        processes.ProcessIdentity(4, 40),
    }
    assert processes.descendants(1, root_identity=processes.ProcessIdentity(1, 11)) == set()


def test_parent_reuse_during_thread_scan_does_not_adopt_its_children(monkeypatch) -> None:
    generation = {1: 10, 2: 20}
    monkeypatch.setattr(
        processes,
        "_process_stat",
        lambda pid: (processes.ProcessIdentity(pid, generation[pid]), "S", 1 if pid == 2 else 0),
    )
    monkeypatch.setattr(Path, "iterdir", lambda p: iter([p / p.parts[2]]))

    def replaced(_path):
        generation[1] = 11
        return "2"

    monkeypatch.setattr(Path, "read_text", replaced)
    assert processes.descendants(1, root_identity=processes.ProcessIdentity(1, 10)) == set()


@pytest.mark.parametrize("new_parent", [0, 9])
def test_reparented_or_reused_child_pid_is_not_adopted(monkeypatch, new_parent) -> None:
    monkeypatch.setattr(
        processes,
        "_process_stat",
        lambda pid: (processes.ProcessIdentity(pid, pid * 10), "S", new_parent if pid == 2 else 0),
    )
    monkeypatch.setattr(Path, "iterdir", lambda p: iter([p / p.parts[2]]))
    monkeypatch.setattr(Path, "read_text", lambda _p: "2")
    assert processes.descendants(1) == set()


def test_parent_reuse_after_child_stat_read_does_not_adopt_child(monkeypatch) -> None:
    generation = {1: 10}

    def snapshot(pid):
        if pid == 2:
            generation[1] = 11
            return processes.ProcessIdentity(2, 20), "S", 1
        return processes.ProcessIdentity(1, generation[1]), "S", 0

    monkeypatch.setattr(processes, "_process_stat", snapshot)
    monkeypatch.setattr(Path, "iterdir", lambda p: iter([p / p.parts[2]]))
    monkeypatch.setattr(Path, "read_text", lambda _p: "2")
    assert processes.descendants(1) == set()


def test_proc_stat_fallback_finds_only_verified_children_when_children_files_absent(
    monkeypatch,
) -> None:
    def directories(path):
        if path == Path("/proc"):
            return iter(Path(f"/proc/{pid}") for pid in (1, 2, 3))
        return iter([path / path.parts[2]])

    def missing(_path):
        raise FileNotFoundError

    monkeypatch.setattr(
        processes,
        "_process_stat",
        lambda pid: (processes.ProcessIdentity(pid, pid * 10), "S", {2: 1, 3: 9}.get(pid, 0)),
    )
    monkeypatch.setattr(Path, "iterdir", directories)
    monkeypatch.setattr(Path, "read_text", missing)
    assert processes.descendants(1) == {processes.ProcessIdentity(2, 20)}


def test_pidfd_rejects_reused_identity_and_always_closes_the_handle(monkeypatch) -> None:
    descriptor = os.open("/dev/null", os.O_RDONLY)
    sent = []
    monkeypatch.setattr(processes, "_open_pidfd", lambda pid: descriptor)
    monkeypatch.setattr(
        processes, "process_identity", lambda pid: (processes.ProcessIdentity(pid, 999), "S")
    )
    monkeypatch.setattr(signal, "pidfd_send_signal", lambda *args: sent.append(args))
    assert not processes._signal_identity(processes.ProcessIdentity(42, 98), signal.SIGKILL)
    assert sent == []
    with pytest.raises(OSError) as failure:
        os.fstat(descriptor)
    assert failure.value.errno == errno.EBADF


def test_pidfd_signal_never_falls_back_to_the_numeric_pid_after_verification(monkeypatch) -> None:
    descriptor = os.open("/dev/null", os.O_RDONLY)
    sent = []
    identity = processes.ProcessIdentity(42, 98)
    monkeypatch.setattr(processes, "_open_pidfd", lambda pid: descriptor)
    monkeypatch.setattr(processes, "process_identity", lambda pid: (identity, "S"))
    monkeypatch.setattr(signal, "pidfd_send_signal", lambda fd, signum: sent.append((fd, signum)))

    def forbidden_numeric_signal(*_args):
        raise AssertionError("a recycled numeric PID must never become the signal target")

    monkeypatch.setattr(os, "kill", forbidden_numeric_signal)
    assert processes._signal_identity(identity, signal.SIGKILL)
    assert sent == [(descriptor, signal.SIGKILL)]
    with pytest.raises(OSError):
        os.fstat(descriptor)


@pytest.mark.parametrize("state", ["Z", "X"])
async def test_cleanup_never_signals_reused_or_zombie_tracked_processes(monkeypatch, state) -> None:
    async def already_finished():
        return 0

    process = SimpleNamespace(pid=1, returncode=0, wait=already_finished)
    worker = processes.WorkerProcess(process, processes.ProcessIdentity(1, 10))
    worker.tracked.update({processes.ProcessIdentity(2, 20), processes.ProcessIdentity(3, 30)})
    identities = {
        1: None,
        2: (processes.ProcessIdentity(2, 21), "S"),
        3: (processes.ProcessIdentity(3, 30), state),
    }
    monkeypatch.setattr(processes, "process_identity", identities.get)
    monkeypatch.setattr(processes, "_open_pidfd", lambda pid: pytest.fail("must not signal"))
    await asyncio.wait_for(worker.close(0.1), timeout=0.5)
    with pytest.raises(RuntimeError, match="benchmark_supervisor_not_running"):
        # Gone supervisors are rejected, not silently reported as injected faults.
        monkeypatch.setattr(processes, "_open_pidfd", lambda pid: None)
        worker.kill_supervisor()


@asynccontextmanager
async def _child(script: str):
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-u",
        "-c",
        script,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        start_new_session=True,
    )
    descriptor = os.pidfd_open(process.pid)
    extra_descriptors: list[int] = []
    try:
        assert process.stdout is not None
        line = await asyncio.wait_for(process.stdout.readline(), timeout=5)
        assert line.startswith(b"READY"), line
        current = processes.process_identity(process.pid)
        assert current is not None
        worker = processes.WorkerProcess(process, current[0])
        yield worker, line, extra_descriptors
    finally:
        for handle in [descriptor, *extra_descriptors]:
            try:
                signal.pidfd_send_signal(handle, signal.SIGKILL)
            except ProcessLookupError:
                pass
            finally:
                os.close(handle)
        await asyncio.wait_for(process.wait(), timeout=5)


@pytest.mark.skipif(sys.platform != "linux", reason="requires Linux proc and pidfds")
async def test_real_owned_supervisor_sigkill_is_observed_and_cleanup_is_bounded() -> None:
    async with _child("import time; print('READY'); time.sleep(60)") as (worker, _, _handles):
        worker.kill_supervisor()
        assert await asyncio.wait_for(worker.process.wait(), timeout=3) == -signal.SIGKILL
        assert not processes.is_running(worker.identity)
        await asyncio.wait_for(worker.close(0.1), timeout=3)


@pytest.mark.skipif(sys.platform != "linux", reason="requires Linux proc and pidfds")
async def test_real_cleanup_escalates_a_term_ignoring_owned_child() -> None:
    script = (
        "import signal,time; signal.signal(signal.SIGTERM,signal.SIG_IGN); "
        "print('READY'); time.sleep(60)"
    )
    async with _child(script) as (worker, _, _handles):
        await asyncio.wait_for(worker.close(0.05), timeout=3)
        assert worker.process.returncode == -signal.SIGKILL
        assert not processes.is_running(worker.identity)


@pytest.mark.skipif(sys.platform != "linux", reason="requires Linux proc and pidfds")
async def test_real_nonleader_thread_child_is_tracked_and_cleaned_across_sessions() -> None:
    script = """
import subprocess, sys, threading, time
def spawn():
    child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'],
                             start_new_session=True, stdout=subprocess.DEVNULL)
    print('READY', child.pid, flush=True)
    time.sleep(60)
threading.Thread(target=spawn).start()
time.sleep(60)
"""
    async with _child(script) as (worker, line, handles):
        child_pid = int(line.split()[1])
        handles.append(os.pidfd_open(child_pid))
        child_identity = processes.process_identity(child_pid)
        assert child_identity is not None
        tracked = worker.observe_descendants()
        assert child_identity[0] in tracked
        tracked.clear()
        assert child_identity[0] in worker.tracked  # Caller cannot erase cleanup ownership.
        await asyncio.wait_for(worker.close(0.1), timeout=5)
        assert not processes.is_running(worker.identity)
        assert not processes.is_running(child_identity[0])


async def test_pidfd_unavailable_fails_before_spawning_any_worker(monkeypatch) -> None:
    monkeypatch.delattr(signal, "pidfd_send_signal")

    async def forbidden_spawn(*_args, **_kwargs):
        pytest.fail("unsupported hosts must fail before creating a child")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", forbidden_spawn)
    with pytest.raises(RuntimeError, match="benchmark_pidfd_unavailable"):
        await processes.start_worker(None, WorkerSettings(), "never-start")


@pytest.mark.skipif(sys.platform != "linux", reason="requires Linux proc and pidfds")
async def test_unreadable_new_child_identity_is_killed_with_a_bound(monkeypatch) -> None:
    original_spawn = asyncio.create_subprocess_exec
    children = []
    handles = []

    async def spawn(*_args, **_kwargs):
        process = await original_spawn(
            sys.executable,
            "-u",
            "-c",
            "import signal,time; signal.signal(signal.SIGTERM,signal.SIG_IGN); "
            "print('READY'); time.sleep(60)",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        children.append(process)
        handles.append(os.pidfd_open(process.pid))
        assert process.stdout is not None
        assert await asyncio.wait_for(process.stdout.readline(), timeout=3) == b"READY\n"
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    monkeypatch.setattr(processes, "process_identity", lambda _pid: None)
    workspace = SimpleNamespace(
        context=SimpleNamespace(id="fixture"), worker_environment=lambda _: {}
    )
    try:
        with pytest.raises(RuntimeError, match="benchmark_worker_start_failed"):
            await asyncio.wait_for(processes.start_worker(workspace, WorkerSettings(), "child"), 3)
        assert len(children) == 1
        assert children[0].returncode == -signal.SIGKILL
    finally:
        for handle in handles:
            try:
                signal.pidfd_send_signal(handle, signal.SIGKILL)
            except ProcessLookupError:
                pass
            finally:
                os.close(handle)
        for child in children:
            await asyncio.wait_for(child.wait(), timeout=3)


@pytest.mark.skipif(sys.platform != "linux", reason="requires Linux proc and pidfds")
async def test_pidfd_exhaustion_after_spawn_closes_gate_and_reaps_inert_bootstrap(
    monkeypatch,
) -> None:
    original_spawn = asyncio.create_subprocess_exec
    original_open = processes._open_pidfd
    children = []
    handles = []

    async def capture_spawn(*args, **kwargs):
        process = await original_spawn(*args, **kwargs)
        children.append(process)
        handles.append(os.pidfd_open(process.pid))
        return process

    def exhausted_after_preflight(pid):
        if pid == os.getpid():
            return original_open(pid)
        raise RuntimeError("benchmark_pidfd_unavailable")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", capture_spawn)
    monkeypatch.setattr(processes, "_open_pidfd", exhausted_after_preflight)
    workspace = SimpleNamespace(
        context=SimpleNamespace(id="fixture"), worker_environment=lambda _: {}
    )
    try:
        with pytest.raises(RuntimeError, match="benchmark_pidfd_unavailable"):
            await asyncio.wait_for(processes.start_worker(workspace, WorkerSettings(), "child"), 4)
        assert len(children) == 1
        # EOF exits the bootstrap before it imports or runs the actual worker.
        assert children[0].returncode == 70
    finally:
        for handle in handles:
            try:
                signal.pidfd_send_signal(handle, signal.SIGKILL)
            except ProcessLookupError:
                pass
            finally:
                os.close(handle)
        for child in children:
            await asyncio.wait_for(child.wait(), timeout=3)


async def test_wait_until_preserves_result_and_uses_a_bounded_poll() -> None:
    result = {"verified": True}
    calls = 0

    def predicate():
        nonlocal calls
        calls += 1
        return result if calls == 3 else None

    assert (
        await wait_until(predicate, timeout_seconds=0.5, poll_seconds=0.001, code="timeout")
        is result
    )
    assert calls == 3
    # A polling interval larger than the remaining budget must not add a second.
    with pytest.raises(BenchmarkFailure) as failure:
        await asyncio.wait_for(
            wait_until(lambda: False, timeout_seconds=0.02, poll_seconds=1, code="probe_timeout"),
            timeout=0.5,
        )
    assert failure.value.code == str(failure.value) == "probe_timeout"


@pytest.mark.parametrize("value", [0, -1, True, False, math.nan, math.inf, "1"])
@pytest.mark.parametrize("field", ["timeout_seconds", "poll_seconds"])
async def test_wait_until_rejects_unbounded_duration_inputs_before_polling(value, field) -> None:
    arguments = {"timeout_seconds": 1, "poll_seconds": 0.01, field: value}
    with pytest.raises(ValueError):
        await wait_until(
            lambda: pytest.fail("invalid duration must not poll"), code="timeout", **arguments
        )


async def test_wait_until_cancellation_and_predicate_errors_propagate() -> None:
    operation = asyncio.create_task(
        wait_until(lambda: False, timeout_seconds=10, poll_seconds=1, code="timeout")
    )
    await asyncio.sleep(0)
    operation.cancel()
    with pytest.raises(asyncio.CancelledError):
        await operation

    def invalid_observation():
        raise RuntimeError("observation failed")

    with pytest.raises(RuntimeError, match="observation failed"):
        await wait_until(invalid_observation, timeout_seconds=1, poll_seconds=0.01, code="timeout")


async def test_cleanup_observation_or_signal_failure_does_not_skip_known_children(
    monkeypatch,
) -> None:
    supervisor = processes.ProcessIdentity(41, 10)
    first, second = processes.ProcessIdentity(42, 20), processes.ProcessIdentity(43, 30)
    alive = {first, second}
    signalled = []

    async def waited():
        return 0

    process = SimpleNamespace(returncode=0, wait=waited)
    owned = processes.WorkerProcess(process, supervisor, {first, second})

    def broken_observation():
        raise RuntimeError("proc scan failed")

    def send(identity, signum):
        signalled.append((identity, signum))
        # A process may disappear even when a signalling call reports an error.
        alive.discard(identity)
        if identity == first:
            raise RuntimeError("signal failed")
        return True

    monkeypatch.setattr(owned, "observe_descendants", broken_observation)
    monkeypatch.setattr(processes, "is_running", lambda identity: identity in alive)
    monkeypatch.setattr(processes, "_signal_identity", send)
    with pytest.raises(RuntimeError, match="benchmark_cleanup_failed"):
        await owned.close(grace_seconds=0.1)
    assert set(signalled) == {(first, signal.SIGKILL), (second, signal.SIGKILL)}
    assert not alive
