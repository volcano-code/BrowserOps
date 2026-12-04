"""Bounded, path-free resource diagnostics for trusted host processes.

These are non-atomic observations, not capacity guarantees. Browser limits are
prospective inheritance calculations; only the launcher applies those limits.
Call at phase boundaries or on failure, not inside a latency measurement loop.
"""

from __future__ import annotations

import os
import re
from pathlib import Path, PurePosixPath
from typing import Any

from ._sandbox_launcher import LIMITS

_PROC = Path("/proc")
_MAX_PROC_ENTRIES = 16_384
_MAX_CGROUP_ANCESTORS = 32


def _read(path: Path, maximum: int = 65_536) -> str:
    with path.open(encoding="utf-8") as stream:
        value = stream.read(maximum + 1)
    if len(value) > maximum:
        raise ValueError("diagnostic input exceeds bound")
    return value


def _integer(value: str) -> int:
    value = value.strip()
    if not value.isascii() or not value.isdecimal():
        raise ValueError("invalid resource count")
    return int(value)


def _same_uid_tasks() -> dict[str, Any]:
    uid = os.getuid()
    counts = {"process_count": 0, "thread_count": 0, "zombie_count": 0}
    examined = unreadable = vanished = 0
    truncated = False
    for index, entry in enumerate(_PROC.iterdir()):
        if index >= _MAX_PROC_ENTRIES:
            truncated = True
            break
        if not entry.name.isascii() or not entry.name.isdecimal():
            continue
        examined += 1
        try:
            fields = dict(
                line.split(":", 1) for line in _read(entry / "status").splitlines() if ":" in line
            )
            if _integer(fields["Uid"].split()[0]) != uid:
                continue
            threads = _integer(fields["Threads"])
            state = fields["State"].split()[0]
            if state not in {"R", "S", "D", "Z", "T", "t", "X", "x", "K", "W", "P", "I"}:
                raise ValueError("invalid process state")
        except FileNotFoundError:
            vanished += 1
            continue
        except (OSError, ValueError, KeyError, IndexError):
            unreadable += 1
            continue
        counts["process_count"] += 1
        counts["thread_count"] += threads
        counts["zombie_count"] += int(state == "Z")
    return {
        "status": "partial" if truncated or unreadable or vanished else "available",
        **counts,
        "processes_examined": examined,
        "unreadable_processes": unreadable,
        "vanished_processes": vanished,
        "scan_truncated": truncated,
        "scan_entry_limit": _MAX_PROC_ENTRIES,
        "atomic": False,
        "scope": "same_real_uid_visible_in_proc",
    }


def _process_limits() -> dict[str, Any]:
    import resource

    observed: dict[str, dict[str, int | str | None]] = {}
    effective: dict[str, int | None] = {}
    mapping = (
        ("cpu", resource.RLIMIT_CPU, "cpu_seconds_per_process"),
        ("nofile", resource.RLIMIT_NOFILE, "open_files_per_process"),
        ("nproc", resource.RLIMIT_NPROC, "processes_per_host_uid"),
        ("file_size", resource.RLIMIT_FSIZE, "file_bytes"),
        ("core", resource.RLIMIT_CORE, "core_bytes"),
    )
    for name, kind, configured in mapping:
        try:
            soft, hard = resource.getrlimit(kind)
            if any(
                type(value) is not int or value < resource.RLIM_INFINITY for value in (soft, hard)
            ):
                raise ValueError("invalid inherited limit")
            effective[configured] = (
                LIMITS[configured]
                if hard == resource.RLIM_INFINITY
                else min(LIMITS[configured], hard)
            )
            if name in {"nproc", "nofile"}:
                observed[name] = {
                    "soft": "unlimited" if soft == resource.RLIM_INFINITY else soft,
                    "hard": "unlimited" if hard == resource.RLIM_INFINITY else hard,
                }
        except (OSError, ValueError):
            effective[configured] = None
            if name in {"nproc", "nofile"}:
                observed[name] = {"soft": None, "hard": None}
    available = sum(value is not None for value in effective.values())
    return {
        "status": "available"
        if available == len(mapping)
        else "partial"
        if available
        else "unavailable",
        **observed,
        "browser_configured": dict(LIMITS),
        "browser_effective_if_spawned": effective,
        "scope": "current_process_limits_and_prospective_child_inheritance",
    }


def _absolute(value: str) -> PurePosixPath:
    path = PurePosixPath(value)
    if not path.is_absolute() or ".." in path.parts or "\x00" in value:
        raise ValueError("invalid cgroup location")
    return path


def _mount_path(value: str) -> PurePosixPath:
    return _absolute(re.sub(r"\\([0-7]{3})", lambda match: chr(int(match[1], 8)), value))


def _active_cgroup() -> tuple[int, Path, Path] | None:
    memberships: dict[int, PurePosixPath] = {}
    for line in _read(_PROC / "self/cgroup").splitlines():
        hierarchy, controllers, location = line.split(":", 2)
        if "pids" in controllers.split(","):
            memberships[1] = _absolute(location)
        elif hierarchy == "0" and not controllers:
            memberships[2] = _absolute(location)
    # A v1 pids hierarchy takes precedence on a hybrid host.
    version = 1 if 1 in memberships else 2
    if version not in memberships:
        return None
    location = memberships[version]
    candidates: list[tuple[int, Path, Path]] = []
    for line in _read(_PROC / "self/mountinfo", maximum=1_048_576).splitlines():
        left, right = line.split(" - ", 1)
        before, after = left.split(), right.split()
        if len(before) < 6 or len(after) < 3:
            raise ValueError("invalid mount record")
        if version == 2 and after[0] != "cgroup2":
            continue
        if version == 1 and (
            after[0] != "cgroup" or "pids" not in (before[5] + "," + after[2]).split(",")
        ):
            continue
        root, mount = _mount_path(before[3]), _mount_path(before[4])
        if location.is_relative_to(root):
            directory = Path(mount / location.relative_to(root))
            candidates.append((len(root.parts), directory, Path(mount)))
    if not candidates:
        return None
    # Prefer the view exposing the most ancestry, rather than a subtree bind.
    _, directory, mount = min(candidates, key=lambda item: item[0])
    return version, directory, mount


def _pids_values(directory: Path) -> dict[str, Any]:
    result: dict[str, Any] = {"current": None, "max": None, "peak": None, "events": None}
    for field in result:
        try:
            value = _read(directory / f"pids.{field}", maximum=4096).strip()
            if field == "max" and value == "max":
                result[field] = "unlimited"
            elif field == "events":
                # Publish known counter names only, never arbitrary file text.
                pairs = [line.split() for line in value.splitlines()]
                matches = [pair for pair in pairs if pair and pair[0] == "max"]
                if len(matches) != 1 or len(matches[0]) != 2:
                    raise ValueError("invalid pids event counter")
                result[field] = {"max": _integer(matches[0][1])}
            else:
                result[field] = _integer(value)
        except (OSError, ValueError):
            pass
    result["unavailable_fields"] = [field for field, value in result.items() if value is None]
    available = 4 - len(result["unavailable_fields"])
    result["status"] = "available" if available == 4 else "partial" if available else "unavailable"
    return result


def _cgroup_pids() -> dict[str, Any]:
    active = _active_cgroup()
    if active is None:
        return {"status": "unavailable", "reason": "active_pids_cgroup_not_visible"}
    version, directory, mount = active
    result = {"version": version, **_pids_values(directory)}
    ancestors = []
    for distance in range(1, _MAX_CGROUP_ANCESTORS + 1):
        if directory == mount:
            break
        directory = directory.parent
        ancestors.append({"distance": distance, **_pids_values(directory)})
    return {
        **result,
        "ancestors": ancestors,
        "ancestor_scan_truncated": directory != mount,
        "scope": "current_process_cgroup_and_visible_ancestors",
        "host_ancestors_may_be_hidden": True,
    }


def resource_snapshot() -> dict[str, Any]:
    """Return JSON-safe counters; diagnostic failures never replace a browser error."""
    result: dict[str, Any] = {"schema_version": 1}
    for name, collect in (
        ("same_uid_tasks", _same_uid_tasks),
        ("process_limits", _process_limits),
        ("cgroup_pids", _cgroup_pids),
    ):
        try:
            result[name] = collect()
        except Exception:
            # Exception messages and paths may contain host data. An unavailable
            # observation is not evidence of unlimited resources or spare capacity.
            result[name] = {"status": "unavailable", "reason": "collection_failed"}
    return result
