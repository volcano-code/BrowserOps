"""Owned Linux worker processes and PID-reuse-safe fault observations."""

from __future__ import annotations

import asyncio
import math
import os
import signal
import sys
from dataclasses import dataclass, field
from pathlib import Path

from browserops_agent.worker import WorkerSettings

from .workspace import BenchmarkWorkspace


@dataclass(frozen=True)
class ProcessIdentity:
    pid: int
    start_ticks: int


def _process_stat(pid: int) -> tuple[ProcessIdentity, str, int] | None:
    try:
        # The comm field may contain spaces or closing parentheses.
        value = Path(f"/proc/{pid}/stat").read_text()
        fields = value[value.rfind(")") + 2 :].split()
        return ProcessIdentity(pid, int(fields[19])), fields[0], int(fields[1])
    except (OSError, ValueError, IndexError):
        return None


def process_identity(pid: int) -> tuple[ProcessIdentity, str] | None:
    current = _process_stat(pid)
    return (current[0], current[1]) if current is not None else None


def is_running(identity: ProcessIdentity) -> bool:
    current = process_identity(identity.pid)
    return current is not None and current[0] == identity and current[1] not in {"Z", "X"}


def descendants(pid: int, *, root_identity: ProcessIdentity | None = None) -> set[ProcessIdentity]:
    """Snapshot descendants; this is an observation, not a claim about future forks."""
    current = process_identity(pid)
    if current is None or root_identity is not None and current[0] != root_identity:
        return set()
    root = current[0]
    pending, visited, identities = [root], set(), set()
    while pending:
        parent = pending.pop()
        if parent in visited:
            continue
        visited.add(parent)
        if len(visited) > 1024:
            raise RuntimeError("benchmark_process_tree_limit")
        if not is_running(parent):
            continue
        try:
            # Children are attached to the thread that forked them, not
            # necessarily the thread-group leader. Inspect every current thread.
            threads = list(Path(f"/proc/{parent.pid}/task").iterdir())
        except OSError:
            continue
        if len(threads) > 1024:
            raise RuntimeError("benchmark_process_thread_limit")
        children: set[int] = set()
        missing_children_file = False
        for thread in threads:
            try:
                children.update(int(raw) for raw in (thread / "children").read_text().split())
            except (OSError, ValueError):
                missing_children_file = True
        if missing_children_file:
            # Some Linux containers omit the per-thread children files. A PPID
            # snapshot still discovers nonleader forks and separate sessions.
            try:
                for index, entry in enumerate(Path("/proc").iterdir()):
                    if index >= 65536:
                        raise RuntimeError("benchmark_process_scan_limit")
                    if entry.name.isdecimal():
                        child_stat = _process_stat(int(entry.name))
                        if child_stat is not None and child_stat[2] == parent.pid:
                            children.add(child_stat[0].pid)
            except OSError:
                raise RuntimeError("benchmark_process_observation_failed") from None
        # Do not attach a replacement process's children to the owned tree.
        if not is_running(parent):
            continue
        for child in children:
            child_stat = _process_stat(child)
            # Identity and PPID must come from one stat read. A child PID can be
            # recycled between the children listing and this observation.
            if (
                child_stat is not None
                and child_stat[2] == parent.pid
                and child_stat[0] != root
                and is_running(parent)
            ):
                identities.add(child_stat[0])
                pending.append(child_stat[0])
    return identities


def _open_pidfd(pid: int) -> int | None:
    if (
        sys.platform != "linux"
        or not hasattr(os, "pidfd_open")
        or not hasattr(signal, "pidfd_send_signal")
    ):
        raise RuntimeError("benchmark_pidfd_unavailable")
    try:
        return os.pidfd_open(pid)
    except ProcessLookupError:
        return None
    except OSError:
        raise RuntimeError("benchmark_pidfd_unavailable") from None


def _send_pidfd(descriptor: int, signum: int) -> bool:
    try:
        signal.pidfd_send_signal(descriptor, signum)
        return True
    except ProcessLookupError:
        return False
    except OSError:
        raise RuntimeError("benchmark_process_signal_failed") from None


def _signal_identity(identity: ProcessIdentity, signum: int) -> bool:
    # Opening first pins the signal target. Verification after open rejects a
    # reused PID; exit/reuse after verification cannot redirect the pidfd signal.
    descriptor = _open_pidfd(identity.pid)
    if descriptor is None:
        return False
    try:
        return is_running(identity) and _send_pidfd(descriptor, signum)
    finally:
        os.close(descriptor)


def _require_pidfds() -> None:
    # Fail before creating any worker on an unsupported or restricted host.
    descriptor = _open_pidfd(os.getpid())
    if descriptor is None:
        raise RuntimeError("benchmark_pidfd_unavailable")
    try:
        _send_pidfd(descriptor, 0)
    finally:
        os.close(descriptor)


async def _wait_or_kill_owned(
    process: asyncio.subprocess.Process, descriptor: int, grace_seconds: float
) -> None:
    """Bound cleanup for a just-spawned child whose identity cannot be read."""
    _send_pidfd(descriptor, signal.SIGTERM)
    try:
        await asyncio.wait_for(process.wait(), timeout=grace_seconds)
    except TimeoutError:
        _send_pidfd(descriptor, signal.SIGKILL)
        try:
            await asyncio.wait_for(process.wait(), timeout=3)
        except TimeoutError:
            raise RuntimeError("benchmark_cleanup_failed") from None


@dataclass
class WorkerProcess:
    process: asyncio.subprocess.Process
    identity: ProcessIdentity
    tracked: set[ProcessIdentity] = field(default_factory=set)

    def observe_descendants(self) -> set[ProcessIdentity]:
        if is_running(self.identity):
            self.tracked.update(descendants(self.process.pid, root_identity=self.identity))
        return set(self.tracked)

    def kill_supervisor(self) -> None:
        """Fault injection kills this owned supervisor only; no child rescue here."""
        if not _signal_identity(self.identity, signal.SIGKILL):
            raise RuntimeError("benchmark_supervisor_not_running")

    async def close(self, grace_seconds: float = 5.0) -> None:
        """Cleanup after measurements; forced fallback never counts as probe success."""
        if (
            isinstance(grace_seconds, bool)
            or not isinstance(grace_seconds, (int, float))
            or not math.isfinite(grace_seconds)
            or grace_seconds <= 0
        ):
            raise ValueError("cleanup grace must be finite and positive")
        errors = []

        def observe() -> None:
            try:
                self.observe_descendants()
            except Exception as exc:
                errors.append(type(exc).__name__)

        def send(identity: ProcessIdentity, signum: int) -> None:
            try:
                _signal_identity(identity, signum)
            except Exception as exc:
                errors.append(type(exc).__name__)

        observe()
        if self.process.returncode is None:
            send(self.identity, signal.SIGTERM)
        try:
            await asyncio.wait_for(self.process.wait(), timeout=grace_seconds)
        except TimeoutError:
            observe()
            send(self.identity, signal.SIGKILL)
            try:
                await asyncio.wait_for(self.process.wait(), timeout=3)
            except TimeoutError:
                errors.append("supervisor_wait_timeout")
            except Exception as exc:
                errors.append(type(exc).__name__)
        except Exception as exc:
            errors.append(type(exc).__name__)
        # Rootless Chromium runs in another session; do not assume killpg reaches
        # it. Verified pidfds prevent signals from following a recycled PID.
        remaining = [identity for identity in self.tracked if is_running(identity)]
        for identity in remaining:
            send(identity, signal.SIGKILL)
        deadline = asyncio.get_running_loop().time() + 3
        while any(is_running(identity) for identity in remaining):
            if asyncio.get_running_loop().time() >= deadline:
                errors.append("descendant_wait_timeout")
                break
            await asyncio.sleep(0.02)
        if errors:
            raise RuntimeError("benchmark_cleanup_failed")


async def start_worker(
    workspace: BenchmarkWorkspace,
    settings: WorkerSettings,
    worker_id: str,
    *,
    run_id: str | None = None,
) -> WorkerProcess:
    _require_pidfds()
    # The trusted bootstrap keeps the worker inert until the controller owns a
    # pidfd and has observed its identity. If startup fails, closing stdin sends
    # EOF and exits the bootstrap without needing an unsafe numeric-PID signal.
    bootstrap = (
        "import os, sys; "
        "token = sys.stdin.buffer.read(1); "
        "token == b'1' or sys.exit(70); "
        "os.execv(sys.executable, [sys.executable, '-m', 'browserops_agent.worker', *sys.argv[1:]])"
    )
    arguments = [
        sys.executable,
        "-c",
        bootstrap,
        "--workspace",
        workspace.context.id,
        "--worker-id",
        worker_id,
    ]
    arguments.extend(["--once", "--run-id", run_id] if run_id else ["--loop"])
    process = await asyncio.create_subprocess_exec(
        *arguments,
        env=workspace.worker_environment(settings),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
        start_new_session=True,
    )
    descriptor: int | None = None
    try:
        descriptor = _open_pidfd(process.pid)
        if descriptor is None:
            raise RuntimeError("benchmark_worker_start_failed")
        current = process_identity(process.pid)
        if current is None or current[1] in {"Z", "X"}:
            raise RuntimeError("benchmark_worker_start_failed")
        assert process.stdin is not None
        process.stdin.write(b"1")
        await process.stdin.drain()
        process.stdin.close()
        return WorkerProcess(process, current[0])
    except BaseException:
        if process.stdin is not None:
            process.stdin.close()
        if descriptor is not None:
            await _wait_or_kill_owned(process, descriptor, grace_seconds=0.5)
        else:
            try:
                await asyncio.wait_for(process.wait(), timeout=3)
            except TimeoutError:
                raise RuntimeError("benchmark_cleanup_failed") from None
        raise
    finally:
        if descriptor is not None:
            os.close(descriptor)
