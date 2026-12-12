"""Fail-closed rootless Linux isolation for the untrusted Chromium process tree.

The Python attempt, Playwright driver, egress broker, model gateway and grader
remain trusted host processes. Only anonymous CDP pipes cross this boundary.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from . import _sandbox_launcher
from ._sandbox_launcher import (
    LAUNCHER_ENV,
    LIMITS,
    PRIVATE_SHM_BYTES,
    PRIVATE_TMP_BYTES,
    PROFILE_VERSION,
    profile_command,
)

NAMESPACES = ("user", "pid", "net", "ipc", "uts", "mnt")
_PREFLIGHT = """
import json, os
from pathlib import Path
status = dict(line.split(':', 1) for line in Path('/proc/self/status').read_text().splitlines())
print(json.dumps({
    'namespaces': {name: os.readlink('/proc/self/ns/' + name)
                   for name in ('user', 'pid', 'net', 'ipc', 'uts', 'mnt')},
    'capabilities': int(status['CapEff'].strip(), 16),
    'no_new_privs': int(status['NoNewPrivs'].strip()),
    'uid': os.getuid(),
    'gid': os.getgid(),
}))
"""


class BrowserIsolationUnavailable(RuntimeError):
    """The mandatory kernel boundary could not be prepared; never fall back."""

    code = "browser_isolation_unavailable"

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(f"{self.code}: {reason}")


class BubblewrapBrowserLaunch:
    """Private executable wrapper suitable for Playwright's executable_path.

    Call prepare before launch and close after Chromium/Playwright shutdown.
    A prepared profile is not evidence that a browser actually launched; the
    session records that separately after a successful CDP connection.
    """

    def __init__(
        self,
        chromium_executable: str,
        *,
        protected_paths: Sequence[str | Path] = (),
    ) -> None:
        self.chromium_executable = chromium_executable
        self._protected_paths = tuple(Path(path) for path in protected_paths)
        self._directory: tempfile.TemporaryDirectory[str] | None = None
        self._executable_path: str | None = None
        self._spec: dict[str, Any] | None = None
        self._evidence: dict[str, Any] = {
            "backend": "bubblewrap",
            "profile_version": PROFILE_VERSION,
            "prepared": False,
            "enforced": False,
        }

    @property
    def executable_path(self) -> str:
        if self._executable_path is None:
            raise BrowserIsolationUnavailable("profile_not_prepared")
        return self._executable_path

    @property
    def env(self) -> dict[str, str]:
        return dict(LAUNCHER_ENV)

    @property
    def evidence(self) -> dict[str, Any]:
        # Evidence is JSON data; no mutable internals escape to callers.
        return json.loads(json.dumps(self._evidence))

    def _specification(self) -> dict[str, Any]:
        if sys.platform != "linux":
            raise BrowserIsolationUnavailable("linux_required")
        if os.geteuid() == 0 or os.getuid() != os.geteuid():
            raise BrowserIsolationUnavailable("unprivileged_user_required")
        executable = shutil.which("bwrap")
        if executable is None:
            raise BrowserIsolationUnavailable("bubblewrap_missing")
        bubblewrap = Path(executable).resolve(strict=True)
        if bubblewrap.stat().st_mode & (stat.S_ISUID | stat.S_ISGID):
            raise BrowserIsolationUnavailable("rootless_bubblewrap_required")
        browser = Path(self.chromium_executable).resolve(strict=True)
        if not browser.is_file() or not os.access(browser, os.X_OK):
            raise BrowserIsolationUnavailable("chromium_executable_missing")
        if browser.name not in {"chrome", "chromium", "headless_shell", "chrome-headless-shell"}:
            raise BrowserIsolationUnavailable("chromium_bundle_required")
        with browser.open("rb") as stream:
            if stream.read(4) != b"\x7fELF":
                raise BrowserIsolationUnavailable("chromium_elf_required")
        bundle = browser.parent
        # Only a browser distribution directory may be mounted at /opt/browser.
        # In particular, never mount an arbitrary executable's parent repository.
        if bundle.name not in {
            "chrome-linux64", "chrome-linux", "chrome-headless-shell-linux64",
            "chrome-headless-shell-linux", "chromium", "chrome",
        } or not (bundle / "icudtl.dat").is_file():
            raise BrowserIsolationUnavailable("chromium_bundle_required")
        if not Path("/usr/bin/python3").is_file():
            raise BrowserIsolationUnavailable("system_python_probe_required")
        self._check_protected_paths(bundle)
        return {
            "profile_version": PROFILE_VERSION,
            "bubblewrap": str(bubblewrap),
            "browser_bundle": str(bundle),
            "browser_name": browser.name,
        }

    def _check_protected_paths(self, browser_bundle: Path) -> None:
        mounts = [browser_bundle, Path("/usr")]
        mounts.extend(
            Path(path)
            for path in ("/bin", "/sbin", "/lib", "/lib64", "/etc/fonts", "/etc/ld.so.cache")
            if Path(path).exists()
        )
        resolved_mounts = tuple(path.resolve() for path in mounts)
        try:
            protected_paths = tuple(path.resolve() for path in self._protected_paths)
        except (OSError, RuntimeError) as error:
            raise BrowserIsolationUnavailable("protected_path_resolution_failed") from error
        for protected in protected_paths:
            for mounted in resolved_mounts:
                # Both directions matter: a protected directory must not have
                # even one mounted descendant, and a protected file must not
                # reside anywhere below a mounted runtime/bundle directory.
                if protected.is_relative_to(mounted) or mounted.is_relative_to(protected):
                    raise BrowserIsolationUnavailable("protected_path_mount_overlap")

    def _preflight(self, spec: dict[str, Any]) -> dict[str, bool]:
        parent = {name: os.readlink(f"/proc/self/ns/{name}") for name in NAMESPACES}
        command = profile_command(spec) + ["--", "/usr/bin/python3", "-I", "-c", _PREFLIGHT]
        try:
            result = subprocess.run(
                command,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=10,
                close_fds=True,
                env=self.env,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise BrowserIsolationUnavailable("kernel_preflight_failed") from error
        if result.returncode != 0:
            # Never forward stderr: it can contain private paths and environment data.
            for marker, category in (
                ("Can't mount proc on ", "proc_mount"),
                ("max_user_namespaces", "userns_limit"),
                ("Creating new namespace failed", "namespace"),
            ):
                if marker in (result.stderr or ""):
                    raise BrowserIsolationUnavailable(f"kernel_preflight_failed_{category}")
            raise BrowserIsolationUnavailable("kernel_preflight_failed")
        try:
            data = json.loads(result.stdout)
            checks = {
                name: isinstance(data["namespaces"][name], str)
                and data["namespaces"][name] != parent[name]
                for name in NAMESPACES
            }
            if not all(checks.values()) or not (
                data["capabilities"] == 0
                and data["no_new_privs"] == 1
                and data["uid"] == data["gid"] == 65534
            ):
                raise ValueError("namespace or privilege invariant failed")
        except (ValueError, KeyError, TypeError) as error:
            raise BrowserIsolationUnavailable("kernel_preflight_failed") from error
        return checks

    def prepare(self) -> BubblewrapBrowserLaunch:
        if self._directory is not None:
            return self
        try:
            spec = self._specification()
            checks = self._preflight(spec)
            interpreter = str(Path(sys.executable).resolve(strict=True))
            if any(char.isspace() for char in interpreter):
                raise BrowserIsolationUnavailable("unsupported_python_path")
            self._directory = tempfile.TemporaryDirectory(prefix="browserops-isolation-")
            root = Path(self._directory.name)
            root.chmod(0o700)
            specification_path = root / "spec.json"
            specification_path.write_text(json.dumps(spec), encoding="utf-8")
            specification_path.chmod(0o400)
            launcher = root / "chromium-launcher"
            source = Path(_sandbox_launcher.__file__).read_text(encoding="utf-8")
            launcher.write_text(f"#!{interpreter} -I\n{source}", encoding="utf-8")
            launcher.chmod(0o500)
            self._spec = spec
            self._executable_path = str(launcher)
            self._evidence.update({
                "prepared": True,
                "enforced": False,
                "namespace_checks": checks,
                "network": "private_namespace_without_bridge",
                "credential_environment": "empty",
                "cdp_transport": "anonymous_pipe",
                "capabilities": "none",
                "no_new_privileges": True,
                "nested_user_namespaces": "disabled",
                "chromium_nested_sandbox": False,
                "readonly_mounts": ["system_runtime", "fonts", "chromium_bundle"],
                "protected_path_checks": True,
                "protected_paths_checked": len(self._protected_paths),
                "protected_paths_exposed": False,
                "limits": dict(LIMITS),
                "private_tmp_bytes": PRIVATE_TMP_BYTES,
                "private_shm_bytes": PRIVATE_SHM_BYTES,
            })
            return self
        except BrowserIsolationUnavailable:
            self.close()
            raise
        except (OSError, ValueError) as error:
            self.close()
            raise BrowserIsolationUnavailable("profile_preparation_failed") from error

    def close(self) -> None:
        if self._directory is not None:
            self._directory.cleanup()
            self._directory = None
        self._executable_path = None
        self._spec = None

    def __enter__(self) -> BubblewrapBrowserLaunch:
        return self.prepare()

    def __exit__(self, *_: object) -> None:
        self.close()
