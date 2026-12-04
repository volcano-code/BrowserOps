"""Sanitized resource observations, using synthetic proc and cgroup files."""

from __future__ import annotations

import json
import resource
import sys
from pathlib import Path

import pytest

from browserops_browser import resources
from browserops_browser._sandbox_launcher import LIMITS


@pytest.fixture
def proc(tmp_path, monkeypatch):
    directory = tmp_path / "proc"
    (directory / "self").mkdir(parents=True)
    monkeypatch.setattr(resources, "_PROC", directory)
    monkeypatch.setattr(resources.os, "getuid", lambda: 1001)
    return directory


def _status(proc, pid, *, real=1001, effective=1001, threads=1, state="S"):
    directory = proc / str(pid)
    directory.mkdir()
    (directory / "status").write_text(
        "Name:\tsecret-worker-command\n"
        f"State:\t{state} (description)\n"
        f"Uid:\t{real}\t{effective}\t{effective}\t{effective}\n"
        f"Threads:\t{threads}\n"
    )


def _mount(root, directory, *, version=2, controllers="pids"):
    def escape(value):
        return str(value).replace("\\", r"\134").replace(" ", r"\040")

    filesystem = "cgroup2" if version == 2 else "cgroup"
    options = "rw" if version == 2 else f"rw,{controllers}"
    return f"42 30 0:28 {escape(root)} {escape(directory)} rw - {filesystem} cgroup {options}\n"


def _pids(directory, *, current=7, maximum=512, peak=9, events=0):
    directory.mkdir(parents=True, exist_ok=True)
    for field, value in (
        ("current", current),
        ("max", maximum),
        ("peak", peak),
        ("events", f"max {events}\nunknown-secret-field 123"),
    ):
        (directory / f"pids.{field}").write_text(str(value) + "\n")


def test_counts_real_uid_threads_and_zombies_without_publishing_identity(proc):
    _status(proc, 101, real=1001, effective=7, threads=5)
    _status(proc, 102, threads=1, state="Z")
    _status(proc, 103, real=7, effective=1001, threads=40)
    snapshot = resources.resource_snapshot()
    counts = snapshot["same_uid_tasks"]
    assert counts["status"] == "available"
    assert counts["process_count"] == 2
    assert counts["thread_count"] == 6
    assert counts["zombie_count"] == 1
    assert counts["processes_examined"] == 3
    assert counts["atomic"] is False
    encoded = json.dumps(snapshot, allow_nan=False)
    assert str(proc) not in encoded
    assert "secret-worker-command" not in encoded
    assert not {"pid", "pids", "name", "cmdline", "environment"}.intersection(counts)


def test_disappearing_and_malformed_processes_produce_partial_counts(proc):
    _status(proc, 101, threads=3)
    (proc / "102").mkdir()
    _status(proc, 103, threads=-1)
    counts = resources.resource_snapshot()["same_uid_tasks"]
    assert counts["status"] == "partial"
    assert counts["thread_count"] == 3
    assert counts["vanished_processes"] == 1
    assert counts["unreadable_processes"] == 1


def test_proc_scan_is_bounded_and_reports_truncation(proc, monkeypatch):
    for pid in range(101, 106):
        _status(proc, pid)
    original = Path.iterdir
    monkeypatch.setattr(resources, "_MAX_PROC_ENTRIES", 2)
    monkeypatch.setattr(
        Path,
        "iterdir",
        lambda path: (
            iter(proc / str(pid) for pid in range(101, 106)) if path == proc else original(path)
        ),
    )
    counts = resources.resource_snapshot()["same_uid_tasks"]
    assert counts["process_count"] == counts["processes_examined"] == 2
    assert counts["status"] == "partial"
    assert counts["scan_truncated"] is True


def test_limits_use_inherited_hard_limit_and_preserve_actual_soft_limit(proc, monkeypatch):
    inherited = {
        resource.RLIMIT_NPROC: (16, 128),
        resource.RLIMIT_NOFILE: (32, 2048),
        resource.RLIMIT_CPU: (10, 60),
        resource.RLIMIT_FSIZE: (1024, resource.RLIM_INFINITY),
        resource.RLIMIT_CORE: (0, resource.RLIM_INFINITY),
    }
    monkeypatch.setattr(resource, "getrlimit", inherited.__getitem__)
    limits = resources.resource_snapshot()["process_limits"]
    assert limits["status"] == "available"
    assert limits["nproc"] == {"soft": 16, "hard": 128}
    assert limits["nofile"] == {"soft": 32, "hard": 2048}
    assert limits["browser_configured"] == LIMITS
    assert limits["browser_effective_if_spawned"] == {
        "processes_per_host_uid": 128,
        "open_files_per_process": 512,
        "cpu_seconds_per_process": 60,
        "file_bytes": LIMITS["file_bytes"],
        "core_bytes": 0,
    }


def test_unlimited_inherited_limit_is_distinct_from_unavailable(proc, monkeypatch):
    def limits(kind):
        if kind == resource.RLIMIT_NOFILE:
            raise OSError("secret limit error")
        return resource.RLIM_INFINITY, resource.RLIM_INFINITY

    monkeypatch.setattr(resource, "getrlimit", limits)
    snapshot = resources.resource_snapshot()
    observed = snapshot["process_limits"]
    assert observed["status"] == "partial"
    assert observed["nproc"] == {"soft": "unlimited", "hard": "unlimited"}
    assert observed["nofile"] == {"soft": None, "hard": None}
    assert observed["browser_effective_if_spawned"]["open_files_per_process"] is None
    assert observed["browser_effective_if_spawned"]["processes_per_host_uid"] == 512
    assert "secret limit error" not in json.dumps(snapshot)


def test_cgroup_v2_maps_subtree_mount_and_escaped_path_with_ancestor_limits(proc, tmp_path):
    mount = tmp_path / "secret cgroup mount"
    _pids(mount, current=90, maximum=256, peak=120)
    _pids(mount / "team", current=39, maximum=64, peak=50, events=1)
    _pids(mount / "team/job", current=14, maximum=128, peak=20, events=2)
    (proc / "self/cgroup").write_text("0::/delegated/team/job\n")
    (proc / "self/mountinfo").write_text(_mount("/delegated", mount))
    snapshot = resources.resource_snapshot()
    pids = snapshot["cgroup_pids"]
    assert pids["version"] == 2
    assert pids["status"] == "available"
    assert (pids["current"], pids["max"], pids["peak"], pids["events"]) == (14, 128, 20, {"max": 2})
    assert [(item["distance"], item["max"]) for item in pids["ancestors"]] == [(1, 64), (2, 256)]
    assert pids["ancestor_scan_truncated"] is False
    assert pids["host_ancestors_may_be_hidden"] is True
    encoded = json.dumps(snapshot, allow_nan=False)
    assert str(tmp_path) not in encoded
    assert "delegated" not in encoded and "secret" not in encoded


def test_hybrid_host_selects_v1_pids_controller_and_not_unified_or_cpu(proc, tmp_path):
    mount = tmp_path / "pids"
    _pids(mount / "batch/job", current=19, maximum="max", peak=25, events=3)
    _pids(tmp_path / "unified/batch/job", current=999, maximum=999)
    _pids(tmp_path / "cpu/batch/job", current=888, maximum=888)
    (proc / "self/cgroup").write_text("0::/batch/job\n4:cpu:/batch/job\n7:pids:/batch/job\n")
    (proc / "self/mountinfo").write_text(
        _mount("/", tmp_path / "unified")
        + _mount("/", tmp_path / "cpu", version=1, controllers="cpu")
        + _mount("/batch", mount, version=1)
    )
    # The mount root has already consumed /batch from membership.
    _pids(mount / "job", current=11, maximum="max", peak=17, events=4)
    pids = resources.resource_snapshot()["cgroup_pids"]
    assert pids["version"] == 1
    assert pids["current"] == 11
    assert pids["max"] == "unlimited"
    assert pids["peak"] == 17
    assert pids["events"] == {"max": 4}


def test_absent_pids_files_are_unavailable_never_unlimited(proc, tmp_path):
    mount = tmp_path / "empty"
    mount.mkdir()
    (proc / "self/cgroup").write_text("0::/job\n")
    (proc / "self/mountinfo").write_text(_mount("/job", mount))
    pids = resources.resource_snapshot()["cgroup_pids"]
    assert pids["status"] == "unavailable"
    assert all(pids[field] is None for field in ("current", "max", "peak", "events"))
    assert set(pids["unavailable_fields"]) == {"current", "max", "peak", "events"}
    assert "unlimited" not in json.dumps(pids)


@pytest.mark.parametrize("location", ["/outside", "/group/../outside", "relative"])
def test_unmapped_or_unsafe_membership_does_not_read_an_unrelated_cgroup(proc, tmp_path, location):
    mount = tmp_path / "group"
    _pids(mount, current=77, maximum=77)
    (proc / "self/cgroup").write_text(f"0::{location}\n")
    (proc / "self/mountinfo").write_text(_mount("/group", mount))
    pids = resources.resource_snapshot()["cgroup_pids"]
    assert pids["status"] == "unavailable"
    assert "current" not in pids


def test_malformed_counter_is_missing_and_unknown_event_names_are_not_published(proc, tmp_path):
    mount = tmp_path / "group"
    _pids(mount, current=-1, maximum="wrong", peak=8, events=2)
    (proc / "self/cgroup").write_text("0::/\n")
    (proc / "self/mountinfo").write_text(_mount("/", mount))
    pids = resources.resource_snapshot()["cgroup_pids"]
    assert pids["status"] == "partial"
    assert pids["current"] is pids["max"] is None
    assert pids["peak"] == 8
    assert pids["events"] == {"max": 2}
    assert pids["unavailable_fields"] == ["current", "max"]
    assert "unknown-secret-field" not in json.dumps(pids)


def test_visible_ancestor_scan_has_an_explicit_bound(proc, tmp_path, monkeypatch):
    mount = tmp_path / "group"
    _pids(mount / "a/b/c", current=2)
    (proc / "self/cgroup").write_text("0::/a/b/c\n")
    (proc / "self/mountinfo").write_text(_mount("/", mount))
    monkeypatch.setattr(resources, "_MAX_CGROUP_ANCESTORS", 2)
    pids = resources.resource_snapshot()["cgroup_pids"]
    assert len(pids["ancestors"]) == 2
    assert pids["ancestor_scan_truncated"] is True


def test_missing_platform_apis_and_resource_module_do_not_break_snapshot(proc, monkeypatch):
    monkeypatch.delattr(resources.os, "getuid")
    monkeypatch.setitem(sys.modules, "resource", None)
    snapshot = resources.resource_snapshot()
    assert snapshot["same_uid_tasks"]["status"] == "unavailable"
    assert snapshot["process_limits"]["status"] == "unavailable"
    assert snapshot["cgroup_pids"]["status"] == "unavailable"
    json.dumps(snapshot, allow_nan=False)


def test_unexpected_collection_errors_cannot_escape_or_disclose_messages(proc, monkeypatch):
    def failed():
        raise RuntimeError("secret host path and credential")

    monkeypatch.setattr(resources, "_same_uid_tasks", failed)
    snapshot = resources.resource_snapshot()
    assert snapshot["same_uid_tasks"] == {"status": "unavailable", "reason": "collection_failed"}
    assert snapshot["process_limits"]["status"] == "available"
    assert "secret" not in json.dumps(snapshot)
