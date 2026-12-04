"""Standalone, stdlib-only Chromium launcher copied into a private host directory.

This file executes on the trusted host, before bubblewrap. It is never mounted
inside the browser. Chromium receives only the CDP pipes, a fixed read-only
runtime filesystem, and private writable temporary filesystems.
"""

from __future__ import annotations

import ctypes
import json
import os
import socket
import stat
import sys
from pathlib import Path
from typing import Any

PROFILE_VERSION = 1
PRIVATE_TMP_BYTES = 512 * 1024 * 1024
PRIVATE_SHM_BYTES = 64 * 1024 * 1024
LIMITS = {
    "cpu_seconds_per_process": 120,
    "open_files_per_process": 512,
    "processes_per_host_uid": 512,
    "file_bytes": 64 * 1024 * 1024,
    "core_bytes": 0,
}
LAUNCHER_ENV = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8"}


def profile_command(spec: dict[str, Any]) -> list[str]:
    """Build the same mandatory profile for preflight and Chromium.

    There is deliberately no user-controlled list of mounts, namespace flags,
    executable names, or fallback flags in the serialized launch specification.
    """
    command = [
        spec["bubblewrap"],
        "--unshare-user",
        "--unshare-pid",
        "--unshare-net",
        "--unshare-ipc",
        "--unshare-uts",
        "--disable-userns",
        "--assert-userns-disabled",
        "--uid", "65534",
        "--gid", "65534",
        "--hostname", "browserops",
        "--cap-drop", "ALL",
        "--new-session",
        "--die-with-parent",
        "--clearenv",
        "--setenv", "PATH", "/usr/bin:/bin",
        "--setenv", "LANG", "C.UTF-8",
        "--setenv", "LC_ALL", "C.UTF-8",
        "--setenv", "HOME", "/tmp/home",
        "--setenv", "TMPDIR", "/tmp",
        "--setenv", "XDG_CONFIG_HOME", "/tmp/home/config",
        "--setenv", "XDG_CACHE_HOME", "/tmp/home/cache",
        "--ro-bind", "/usr", "/usr",
    ]
    for destination in ("/bin", "/sbin", "/lib", "/lib64"):
        path = Path(destination)
        if path.is_symlink():
            command.extend(["--symlink", os.readlink(path), destination])
        elif path.exists():
            command.extend(["--ro-bind", destination, destination])
    command.extend(["--dir", "/etc"])
    for source in ("/etc/fonts", "/etc/ld.so.cache"):
        if Path(source).exists():
            command.extend(["--ro-bind", source, source])
    command.extend([
        "--dir", "/opt",
        "--ro-bind", spec["browser_bundle"], "/opt/browser",
        "--proc", "/proc",
        "--dev", "/dev",
        "--size", str(PRIVATE_SHM_BYTES), "--tmpfs", "/dev/shm",
        "--size", str(PRIVATE_TMP_BYTES), "--tmpfs", "/tmp",
        "--perms", "0700", "--dir", "/tmp/home",
        "--perms", "0700", "--dir", "/tmp/profile",
        "--chdir", "/tmp",
        "--remount-ro", "/",
    ])
    return command


def chromium_arguments(arguments: list[str]) -> list[str]:
    """Keep Playwright's fixed launch arguments, replacing its host profile path."""
    if len(arguments) > 256 or any(len(value) > 16_384 for value in arguments):
        raise ValueError("invalid Chromium launch arguments")
    if arguments.count("--remote-debugging-pipe") != 1:
        raise ValueError("Chromium must use private CDP pipes")
    blocked = (
        "--remote-debugging-port", "--remote-debugging-address", "--proxy-server",
        "--proxy-pac-url", "--load-extension", "--disable-extensions-except",
    )
    output: list[str] = []
    profiles = 0
    for argument in arguments:
        if any(argument == name or argument.startswith(name + "=") for name in blocked):
            raise ValueError("unsupported Chromium launch option")
        if argument.startswith("--user-data-dir="):
            profiles += 1
            output.append("--user-data-dir=/tmp/profile")
        elif argument.startswith("--crash-dumps-dir="):
            output.append("--crash-dumps-dir=/tmp/crashes")
        elif argument.startswith("--disk-cache-dir="):
            output.append("--disk-cache-dir=/tmp/cache")
        elif argument.startswith("--") or argument == "about:blank":
            output.append(argument)
        else:
            raise ValueError("unsupported Chromium launch argument")
    if profiles != 1:
        raise ValueError("Chromium requires one private profile")
    # The outer kernel namespace boundary is mandatory. Chromium's usual nested
    # user-namespace sandbox is incompatible with --disable-userns, and is not
    # counted as a second isolation boundary in this profile.
    if "--no-sandbox" not in output:
        output.append("--no-sandbox")
    if "--disable-setuid-sandbox" not in output:
        output.append("--disable-setuid-sandbox")
    return output


def apply_process_limits() -> None:
    """Inherited per-process/UID limits; these are not aggregate cgroup quotas."""
    import resource

    values = (
        (resource.RLIMIT_CPU, LIMITS["cpu_seconds_per_process"]),
        (resource.RLIMIT_NOFILE, LIMITS["open_files_per_process"]),
        (resource.RLIMIT_NPROC, LIMITS["processes_per_host_uid"]),
        (resource.RLIMIT_FSIZE, LIMITS["file_bytes"]),
        (resource.RLIMIT_CORE, LIMITS["core_bytes"]),
    )
    for kind, configured in values:
        _, hard = resource.getrlimit(kind)
        value = configured if hard == resource.RLIM_INFINITY else min(configured, hard)
        resource.setrlimit(kind, (value, value))
    libc = ctypes.CDLL(None, use_errno=True)
    # PR_SET_NO_NEW_PRIVS. Fail before exec if this host cannot enforce it.
    if libc.prctl(38, 1, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "cannot set no_new_privs")
    os.umask(0o077)


def preserve_cdp_descriptors() -> None:
    """Preserve stdio and Playwright FD 3/4 only, never inherited TCP sockets."""
    for descriptor in (3, 4):
        mode = os.fstat(descriptor).st_mode
        if stat.S_ISSOCK(mode):
            with socket.fromfd(descriptor, socket.AF_UNIX, socket.SOCK_STREAM) as connection:
                if connection.getsockopt(socket.SOL_SOCKET, socket.SO_DOMAIN) != socket.AF_UNIX:
                    raise ValueError("CDP transport must be a local anonymous pipe")
        elif not stat.S_ISFIFO(mode):
            raise ValueError("CDP transport must be a local anonymous pipe")
        os.set_inheritable(descriptor, True)
    for entry in os.listdir("/proc/self/fd"):
        descriptor = int(entry)
        if descriptor > 4:
            try:
                os.close(descriptor)
            except OSError:
                pass


def main() -> int:
    try:
        specification_path = Path(__file__).with_name("spec.json")
        spec = json.loads(specification_path.read_text(encoding="utf-8"))
        if set(spec) != {"profile_version", "bubblewrap", "browser_bundle", "browser_name"}:
            raise ValueError("invalid launch specification")
        if spec["profile_version"] != PROFILE_VERSION:
            raise ValueError("unsupported launch profile")
        arguments = chromium_arguments(sys.argv[1:])
        command = profile_command(spec)
        command.extend(["--", "/opt/browser/" + spec["browser_name"], *arguments])
        preserve_cdp_descriptors()
        apply_process_limits()
        # bubblewrap passes inherited descriptors to its sandbox child; its
        # monitor closes its own copies. Do not misuse --sync-fd for CDP.
        os.execve(spec["bubblewrap"], command, dict(LAUNCHER_ENV))
    except (OSError, ValueError, KeyError, TypeError):
        # Paths, environment values, and command lines can contain host secrets.
        # Emit a stable error instead of a traceback or raw bubblewrap command.
        print("browser_isolation_unavailable: sandbox launcher failed", file=sys.stderr)
        return 78
    return 78


if __name__ == "__main__":
    raise SystemExit(main())
