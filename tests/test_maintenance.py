"""Real process exclusion, failure cleanup and lifetime of the deployment lease."""

from __future__ import annotations

import gc
import os
import select
import subprocess
import sys
from pathlib import Path

import pytest

from browserops_demo import identity
from browserops_demo.identity import IdentityStore
from browserops_demo.maintenance import (
    INCOMPLETE_NAME,
    LOCK_NAME,
    MaintenanceError,
    MaintenanceLease,
)


def test_all_shared_identity_instances_must_close_before_maintenance(tmp_path: Path) -> None:
    first = IdentityStore(tmp_path / "identity.sqlite3")
    second = IdentityStore(tmp_path / "identity.sqlite3")
    with pytest.raises(MaintenanceError, match="maintenance_busy"):
        MaintenanceLease(tmp_path, exclusive=True)
    first.close()
    first.close()
    with pytest.raises(MaintenanceError, match="maintenance_busy"):
        MaintenanceLease(tmp_path, exclusive=True)
    second.close()
    with MaintenanceLease(tmp_path, exclusive=True):
        with pytest.raises(MaintenanceError, match="maintenance_busy"):
            IdentityStore(tmp_path / "identity.sqlite3")
    reopened = IdentityStore(tmp_path / "identity.sqlite3")
    reopened.close()


@pytest.mark.parametrize("stage", ["connect", "wal", "schema", "password_warmup"])
def test_constructor_failure_releases_runtime_lease(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stage: str
) -> None:
    def fail(*_args, **_kwargs):
        raise RuntimeError("injected initialization failure")

    if stage == "connect":
        monkeypatch.setattr(identity.sqlite3, "connect", fail)
    elif stage == "wal":
        monkeypatch.setattr(identity, "enable_wal", fail)
    elif stage == "schema":
        monkeypatch.setattr(IdentityStore, "_init_schema", fail)
    else:
        monkeypatch.setattr(identity, "_dummy_password_hash", fail)
    with pytest.raises(RuntimeError, match="injected"):
        IdentityStore(tmp_path / "identity.sqlite3")
    with MaintenanceLease(tmp_path, exclusive=True):
        pass


def test_forgotten_identity_releases_lease_when_collected(tmp_path: Path) -> None:
    store = IdentityStore(tmp_path / "identity.sqlite3")
    del store
    gc.collect()
    with MaintenanceLease(tmp_path, exclusive=True):
        pass


@pytest.mark.parametrize("held_exclusive", [False, True])
def test_exclusion_is_enforced_across_processes(tmp_path: Path, held_exclusive: bool) -> None:
    script = """
import sys
from pathlib import Path
from browserops_demo.identity import IdentityStore
from browserops_demo.maintenance import MaintenanceLease, MaintenanceError
try:
    if sys.argv[2] == 'reader':
        handle = IdentityStore(Path(sys.argv[1]) / 'identity.sqlite3')
    else:
        handle = MaintenanceLease(Path(sys.argv[1]), exclusive=True)
except MaintenanceError as error:
    print(error.code)
    sys.exit(3)
handle.close()
sys.exit(0)
"""
    with MaintenanceLease(tmp_path, exclusive=held_exclusive):
        result = subprocess.run(
            [sys.executable, "-c", script, str(tmp_path), "reader" if held_exclusive else "writer"],
            capture_output=True,
            text=True,
            timeout=10,
        )
    assert result.returncode == 3
    assert result.stdout.strip() == "maintenance_busy"
    assert result.stderr == ""


def _ready(child: subprocess.Popen[str]) -> None:
    assert child.stdout is not None
    ready, _, _ = select.select([child.stdout], [], [], 10)
    assert ready, "child did not reach its bounded handshake"
    assert child.stdout.readline().strip() == "ready"


def test_exec_child_does_not_inherit_and_prolong_runtime_lease(tmp_path: Path) -> None:
    store = IdentityStore(tmp_path / "identity.sqlite3")
    child = subprocess.Popen(
        [sys.executable, "-c", "import sys;print('ready',flush=True);sys.stdin.read(1)"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        close_fds=False,
    )
    try:
        _ready(child)
        store.close()
        with MaintenanceLease(tmp_path, exclusive=True):
            assert child.poll() is None
    finally:
        child.communicate("x", timeout=10)
        store.close()
    assert child.returncode == 0


def test_process_death_releases_lease_without_stale_lock_cleanup(tmp_path: Path) -> None:
    script = """
import sys
from pathlib import Path
from browserops_demo.identity import IdentityStore
store = IdentityStore(Path(sys.argv[1]) / 'identity.sqlite3')
print('ready', flush=True)
sys.stdin.read(1)
"""
    child = subprocess.Popen(
        [sys.executable, "-c", script, str(tmp_path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        _ready(child)
        with pytest.raises(MaintenanceError, match="maintenance_busy"):
            MaintenanceLease(tmp_path, exclusive=True)
        child.kill()
        child.communicate(timeout=10)
        with MaintenanceLease(tmp_path, exclusive=True):
            assert (tmp_path / LOCK_NAME).is_file()
    finally:
        if child.poll() is None:
            child.kill()
            child.communicate(timeout=10)


@pytest.mark.parametrize("kind", ["symlink", "hardlink", "fifo", "directory", "public"])
def test_unsafe_lock_file_is_rejected_without_blocking(tmp_path: Path, kind: str) -> None:
    root = tmp_path / "deployment"
    root.mkdir()
    target = tmp_path / "outside"
    target.write_text("unchanged")
    target.chmod(0o600)
    lock = root / LOCK_NAME
    if kind == "symlink":
        lock.symlink_to(target)
    elif kind == "hardlink":
        os.link(target, lock)
    elif kind == "fifo":
        os.mkfifo(lock, 0o600)
    elif kind == "directory":
        lock.mkdir()
    else:
        lock.write_text("")
        lock.chmod(0o644)
    with pytest.raises(MaintenanceError):
        MaintenanceLease(root)
    assert target.read_text() == "unchanged"


def test_symbolic_directory_and_incomplete_restore_cannot_start(tmp_path: Path) -> None:
    target = tmp_path / "private"
    target.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(target, target_is_directory=True)
    with pytest.raises(MaintenanceError, match="maintenance_lock_invalid"):
        MaintenanceLease(alias / "nested")
    assert not (target / "nested").exists()
    (target / INCOMPLETE_NAME).write_text("incomplete")
    with pytest.raises(MaintenanceError, match="maintenance_incomplete_restore"):
        IdentityStore(target / "identity.sqlite3")
    assert not (target / "identity.sqlite3").exists()
    (target / INCOMPLETE_NAME).unlink()
    with MaintenanceLease(target, exclusive=True):
        pass
