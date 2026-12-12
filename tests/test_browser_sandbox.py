from __future__ import annotations

import fcntl
import json
import os
import shutil
import socket
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

from browserops_browser._sandbox_launcher import (
    LAUNCHER_ENV,
    LIMITS,
    chromium_arguments,
    profile_command,
)
from browserops_browser.sandbox import (
    NAMESPACES,
    BrowserIsolationUnavailable,
    BubblewrapBrowserLaunch,
)


@pytest.fixture
def browser_bundle(tmp_path: Path) -> Path:
    """Only kernel tests use this inert ELF; real Chrome is tested separately."""
    directory = tmp_path / "chrome-linux64"
    directory.mkdir()
    binary = directory / "chrome"
    shutil.copyfile("/usr/bin/true", binary)
    binary.chmod(0o500)
    (directory / "icudtl.dat").write_bytes(b"probe only")
    return binary


def permit_host_user(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(os, "getuid", lambda: 1000)
    monkeypatch.setattr(os, "geteuid", lambda: 1000)


def prepare_without_kernel(
    monkeypatch: pytest.MonkeyPatch, browser_bundle: Path
) -> BubblewrapBrowserLaunch:
    permit_host_user(monkeypatch)
    monkeypatch.setattr(shutil, "which", lambda _: "/usr/bin/true")
    monkeypatch.setattr(
        BubblewrapBrowserLaunch,
        "_preflight",
        lambda *_: dict.fromkeys(NAMESPACES, True),
    )
    return BubblewrapBrowserLaunch(str(browser_bundle)).prepare()


def test_profile_has_mandatory_namespaces_and_no_host_data_mounts(browser_bundle: Path) -> None:
    spec = {
        "bubblewrap": "/usr/bin/bwrap",
        "browser_bundle": str(browser_bundle.parent),
        "browser_name": "chrome",
        "profile_version": 1,
    }
    command = profile_command(spec)
    for option in (
        "--unshare-user", "--unshare-pid", "--unshare-net", "--unshare-ipc",
        "--unshare-uts", "--disable-userns", "--assert-userns-disabled",
        "--new-session", "--die-with-parent", "--clearenv",
    ):
        assert option in command
    assert "--share-net" not in command
    assert "--not-a-security-boundary" not in command
    assert "--sync-fd" not in command
    assert "--bind" not in command
    sources = [command[index + 1] for index, value in enumerate(command) if value == "--ro-bind"]
    assert set(sources).issubset({
        "/usr", "/bin", "/sbin", "/lib", "/lib64", "/etc/fonts", "/etc/ld.so.cache",
        str(browser_bundle.parent),
    })
    assert not {"/", "/home", "/root", "/run", "/tmp", str(Path.cwd())}.intersection(sources)
    assert command[command.index("--cap-drop") + 1] == "ALL"


@pytest.mark.parametrize(
    "arguments",
    [
        [],
        ["--remote-debugging-pipe"],
        ["--remote-debugging-pipe", "--user-data-dir=/host", "--remote-debugging-port=9222"],
        ["--remote-debugging-pipe", "--user-data-dir=/host", "--proxy-server=http://host"],
        ["--remote-debugging-pipe", "--user-data-dir=/host", "--load-extension=/host/private"],
        ["--remote-debugging-pipe", "--user-data-dir=/host", "file:///host/private"],
        ["--remote-debugging-pipe", "--user-data-dir=/one", "--user-data-dir=/two"],
    ],
)
def test_launcher_rejects_network_debugging_and_unreviewed_launch_arguments(arguments) -> None:
    with pytest.raises(ValueError):
        chromium_arguments(arguments)


def test_launcher_uses_private_profile_without_host_paths() -> None:
    arguments = chromium_arguments([
        "--remote-debugging-pipe", "--user-data-dir=/host/secret-profile", "--headless",
        "--crash-dumps-dir=/host/crashes", "--disk-cache-dir=/host/cache",
    ])
    assert "--user-data-dir=/tmp/profile" in arguments
    assert "--crash-dumps-dir=/tmp/crashes" in arguments
    assert "--disk-cache-dir=/tmp/cache" in arguments
    assert "--no-sandbox" in arguments
    assert "/host/" not in " ".join(arguments)


def test_missing_bubblewrap_has_stable_failure_and_no_fallback(
    monkeypatch: pytest.MonkeyPatch, browser_bundle: Path
) -> None:
    permit_host_user(monkeypatch)
    monkeypatch.setattr(shutil, "which", lambda _: None)
    launch = BubblewrapBrowserLaunch(str(browser_bundle))
    with pytest.raises(BrowserIsolationUnavailable) as error:
        launch.prepare()
    assert error.value.code == "browser_isolation_unavailable"
    assert error.value.reason == "bubblewrap_missing"
    assert launch.evidence["prepared"] is False
    assert launch.evidence["enforced"] is False
    with pytest.raises(BrowserIsolationUnavailable):
        _ = launch.executable_path


def test_privileged_user_is_rejected(monkeypatch: pytest.MonkeyPatch, browser_bundle: Path) -> None:
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    with pytest.raises(BrowserIsolationUnavailable, match="unprivileged_user_required"):
        BubblewrapBrowserLaunch(str(browser_bundle)).prepare()


def test_arbitrary_executable_directory_cannot_be_mounted(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    permit_host_user(monkeypatch)
    monkeypatch.setattr(shutil, "which", lambda _: "/usr/bin/true")
    executable = tmp_path / "chrome"
    shutil.copyfile("/usr/bin/true", executable)
    executable.chmod(0o500)
    (tmp_path / "icudtl.dat").write_bytes(b"not a browser distribution")
    with pytest.raises(BrowserIsolationUnavailable, match="chromium_bundle_required"):
        BubblewrapBrowserLaunch(str(executable)).prepare()


def test_shell_browser_wrapper_is_rejected(
    monkeypatch: pytest.MonkeyPatch, browser_bundle: Path
) -> None:
    permit_host_user(monkeypatch)
    monkeypatch.setattr(shutil, "which", lambda _: "/usr/bin/true")
    browser_bundle.chmod(0o700)
    browser_bundle.write_text("#!/bin/sh\nexec /secret/browser\n")
    with pytest.raises(BrowserIsolationUnavailable, match="chromium_elf_required"):
        BubblewrapBrowserLaunch(str(browser_bundle)).prepare()


def test_preflight_kernel_denial_is_fail_closed_and_redacts_diagnostics(
    monkeypatch: pytest.MonkeyPatch, browser_bundle: Path
) -> None:
    permit_host_user(monkeypatch)
    monkeypatch.setattr(shutil, "which", lambda _: "/usr/bin/true")
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *_, **__: subprocess.CompletedProcess([], 1, "", "/private/token=secret"),
    )
    launch = BubblewrapBrowserLaunch(str(browser_bundle))
    with pytest.raises(BrowserIsolationUnavailable, match="kernel_preflight_failed") as error:
        launch.prepare()
    assert "secret" not in str(error.value)
    assert launch._directory is None
    assert launch.evidence["enforced"] is False


def test_preflight_rejects_unchanged_namespaces(
    monkeypatch: pytest.MonkeyPatch, browser_bundle: Path
) -> None:
    permit_host_user(monkeypatch)
    monkeypatch.setattr(shutil, "which", lambda _: "/usr/bin/true")
    response = {
        "namespaces": {name: os.readlink(f"/proc/self/ns/{name}") for name in NAMESPACES},
        "capabilities": 0, "no_new_privs": 1, "uid": 65534, "gid": 65534,
    }
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *_, **__: subprocess.CompletedProcess([], 0, json.dumps(response), ""),
    )
    with pytest.raises(BrowserIsolationUnavailable, match="kernel_preflight_failed"):
        BubblewrapBrowserLaunch(str(browser_bundle)).prepare()


@pytest.mark.parametrize("protected", ["/usr/private.db", "/usr/lib", "/usr", "/etc"])
def test_protected_paths_under_or_above_runtime_mounts_fail_closed(
    monkeypatch: pytest.MonkeyPatch, browser_bundle: Path, protected: str
) -> None:
    permit_host_user(monkeypatch)
    monkeypatch.setattr(shutil, "which", lambda _: "/usr/bin/true")
    with pytest.raises(BrowserIsolationUnavailable, match="protected_path_mount_overlap"):
        BubblewrapBrowserLaunch(str(browser_bundle), protected_paths=[protected]).prepare()


def test_protected_paths_cannot_overlap_browser_bundle_or_symlink_to_runtime(
    monkeypatch: pytest.MonkeyPatch, browser_bundle: Path, tmp_path: Path
) -> None:
    permit_host_user(monkeypatch)
    monkeypatch.setattr(shutil, "which", lambda _: "/usr/bin/true")
    link = tmp_path / "innocent-looking-data"
    link.symlink_to("/usr/private-data", target_is_directory=True)
    for protected in (browser_bundle.parent, browser_bundle.parent.parent, link / "workspace.db"):
        with pytest.raises(BrowserIsolationUnavailable, match="protected_path_mount_overlap"):
            BubblewrapBrowserLaunch(str(browser_bundle), protected_paths=[protected]).prepare()


def test_prepared_wrapper_is_private_and_environment_has_no_credentials(
    monkeypatch: pytest.MonkeyPatch, browser_bundle: Path
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "must-not-reach-chromium")
    monkeypatch.setenv("HTTPS_PROXY", "http://untrusted-proxy")
    launch = prepare_without_kernel(monkeypatch, browser_bundle)
    try:
        wrapper = Path(launch.executable_path)
        assert stat.S_IMODE(wrapper.parent.stat().st_mode) == 0o700
        assert stat.S_IMODE(wrapper.stat().st_mode) == 0o500
        assert stat.S_IMODE(wrapper.with_name("spec.json").stat().st_mode) == 0o400
        assert launch.env == LAUNCHER_ENV
        assert "OPENAI_API_KEY" not in launch.env
        assert "HTTPS_PROXY" not in launch.env
        assert launch.evidence["prepared"] is True
        assert launch.evidence["enforced"] is False
        evidence = launch.evidence
        evidence["enforced"] = True
        assert launch.evidence["enforced"] is False
    finally:
        directory = Path(launch.executable_path).parent
        launch.close()
    assert not directory.exists()
    launch.close()


def test_launcher_closes_inherited_host_descriptors_and_preserves_only_cdp(tmp_path: Path) -> None:
    pipe_read, pipe_write = os.pipe()
    canary = os.open(tmp_path / "inherited-secret", os.O_CREAT | os.O_RDWR, 0o600)
    descriptors = [
        fcntl.fcntl(fd, fcntl.F_DUPFD_CLOEXEC, 20) for fd in (pipe_read, pipe_write, canary)
    ]
    for descriptor in (pipe_read, pipe_write, canary):
        os.close(descriptor)
    script = """
import json, os, sys
from browserops_browser._sandbox_launcher import preserve_cdp_descriptors
for source, target in zip(map(int, sys.argv[1:]), (3, 4, 9)):
    os.dup2(source, target)
preserve_cdp_descriptors()
try:
    os.fstat(9)
    secret_closed = False
except OSError:
    secret_closed = True
print(json.dumps({'secret_closed': secret_closed,
                  'cdp_preserved': all(os.get_inheritable(fd) for fd in (3, 4))}))
"""
    try:
        result = subprocess.run(
            [sys.executable, "-c", script, *map(str, descriptors)], pass_fds=descriptors,
            capture_output=True, text=True, timeout=5, check=True,
        )
    finally:
        for descriptor in descriptors:
            os.close(descriptor)
    assert json.loads(result.stdout) == {"secret_closed": True, "cdp_preserved": True}


def test_launcher_limits_and_no_new_privileges_are_really_applied_in_child() -> None:
    script = """
import json, resource
from pathlib import Path
from browserops_browser._sandbox_launcher import apply_process_limits
apply_process_limits()
status = dict(line.split(':', 1) for line in Path('/proc/self/status').read_text().splitlines())
print(json.dumps({
    'no_new_privs': int(status['NoNewPrivs'].strip()),
    'cpu': resource.getrlimit(resource.RLIMIT_CPU),
    'files': resource.getrlimit(resource.RLIMIT_NOFILE),
    'processes': resource.getrlimit(resource.RLIMIT_NPROC),
    'file_bytes': resource.getrlimit(resource.RLIMIT_FSIZE),
    'core': resource.getrlimit(resource.RLIMIT_CORE),
}))
"""
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=5, check=True,
    )
    data = json.loads(result.stdout)
    assert data["no_new_privs"] == 1
    for key, upper_bound in {
        "cpu": LIMITS["cpu_seconds_per_process"],
        "files": LIMITS["open_files_per_process"],
        "processes": LIMITS["processes_per_host_uid"],
        "file_bytes": LIMITS["file_bytes"],
        "core": 0,
    }.items():
        assert 0 <= data[key][0] == data[key][1] <= upper_bound


def write_kernel_evidence(name: str, data: dict[str, object]) -> None:
    directory = Path("artifacts/isolation")
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"kernel-{name}.json").write_text(
        json.dumps({"verification": "actual_kernel", **data}, indent=2) + "\n",
        encoding="utf-8",
    )


@pytest.fixture
def kernel_launch(browser_bundle: Path):
    launch = BubblewrapBrowserLaunch(str(browser_bundle))
    try:
        launch.prepare()
    except BrowserIsolationUnavailable as error:
        if os.environ.get("BROWSEROPS_REQUIRE_ISOLATION") == "1":
            pytest.fail(f"mandatory kernel isolation is unavailable: {error.reason}")
        pytest.skip(f"kernel isolation unavailable on this host: {error.reason}")
    assert launch.evidence["namespace_checks"] == dict.fromkeys(NAMESPACES, True)
    write_kernel_evidence("namespace-privileges", launch.evidence)
    try:
        yield launch
    finally:
        launch.close()


@pytest.mark.isolation
def test_real_kernel_denies_network_host_files_and_secret_environment(
    kernel_launch: BubblewrapBrowserLaunch, tmp_path: Path
) -> None:
    secret = tmp_path / "host-model-credentials"
    secret.write_text("host-only-canary")
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    port = listener.getsockname()[1]
    script = r"""
import errno, json, os, socket, sys
from pathlib import Path
result = {}
for label, address in [('host_loopback', ('127.0.0.1', int(sys.argv[2]))),
                       ('external_ip', ('192.0.2.1', 443))]:
    with socket.socket() as connection:
        connection.settimeout(0.5)
        try:
            connection.connect(address)
            result[label] = False
        except OSError:
            result[label] = True
result['host_file_hidden'] = not Path(sys.argv[1]).exists()
result['host_file_hidden_through_proc'] = not Path('/proc/1/root' + sys.argv[1]).exists()
result['secret_env_hidden'] = 'OPENAI_API_KEY' not in os.environ and 'HTTPS_PROXY' not in os.environ
result['runtime_readonly'] = any(
    fields[4] == '/usr' and 'ro' in fields[5].split(',')
    for fields in (line.split() for line in Path('/proc/self/mountinfo').read_text().splitlines())
)
try:
    Path('/usr/browserops-must-not-write').write_text('blocked')
    result['runtime_write_denied'] = False
except OSError as error:
    result['runtime_write_denied'] = error.errno in (errno.EROFS, errno.EACCES)
Path('/tmp/private-write').write_text('private')
result['private_tmp_writable'] = Path('/tmp/private-write').read_text() == 'private'
result['home_private'] = os.environ['HOME'] == '/tmp/home'
print(json.dumps(result))
"""
    assert kernel_launch._spec is not None
    command = profile_command(kernel_launch._spec) + [
        "--", "/usr/bin/python3", "-I", "-c", script, str(secret), str(port),
    ]
    environment = {**LAUNCHER_ENV, "OPENAI_API_KEY": "secret-canary", "HTTPS_PROXY": "secret-proxy"}
    try:
        response = subprocess.run(
            command, capture_output=True, text=True, timeout=10, check=True, env=environment,
        )
    finally:
        listener.close()
    checks = json.loads(response.stdout)
    assert all(checks.values()), response.stdout
    assert not Path("/tmp/private-write").exists()
    assert secret.read_text() == "host-only-canary"
    write_kernel_evidence("network-filesystem-environment", {"checks": checks})


@pytest.mark.isolation
def test_real_kernel_preserves_cdp_pipe_descriptors(kernel_launch: BubblewrapBrowserLaunch) -> None:
    """Exercise actual bwrap forwarding, not a mocked child-process contract."""
    assert kernel_launch._spec is not None
    read_fd, write_fd = os.pipe()
    command = profile_command(kernel_launch._spec) + [
        "--", "/usr/bin/python3", "-I", "-c",
        "import os,sys; os.write(int(sys.argv[1]), b'cdp-pipe-survived')", str(write_fd),
    ]
    try:
        subprocess.run(command, pass_fds=(write_fd,), env=LAUNCHER_ENV, timeout=10, check=True)
        os.close(write_fd)
        write_fd = -1
        assert os.read(read_fd, 128) == b"cdp-pipe-survived"
        write_kernel_evidence("cdp-pipe", {"inherited_pipe_survived": True})
    finally:
        os.close(read_fd)
        if write_fd >= 0:
            os.close(write_fd)


@pytest.mark.isolation
def test_real_kernel_parent_death_reaps_namespace_descendants(
    kernel_launch: BubblewrapBrowserLaunch,
) -> None:
    assert kernel_launch._spec is not None
    # The intermediary becomes bwrap's parent; its abrupt exit must tear down
    # the namespaced grandchild even though that child has its own session.
    read_fd, write_fd = os.pipe()
    child_script = """
import os, sys, time
if os.fork() == 0:
    os.setsid()
    os.write(int(sys.argv[1]), b'alive')
time.sleep(60)
"""
    command = profile_command(kernel_launch._spec) + [
        "--", "/usr/bin/python3", "-I", "-c", child_script, str(write_fd),
    ]
    intermediary = """
import json, os, subprocess, sys, time
command = json.loads(sys.argv[1])
subprocess.Popen(command, pass_fds=(int(sys.argv[2]),), stdout=subprocess.DEVNULL,
                 stderr=subprocess.DEVNULL)
os.close(int(sys.argv[2]))
time.sleep(60)
"""
    parent = subprocess.Popen(
        [sys.executable, "-I", "-c", intermediary, json.dumps(command), str(write_fd)],
        pass_fds=(write_fd,), env=LAUNCHER_ENV,
    )
    os.close(write_fd)
    os.set_blocking(read_fd, False)
    try:
        deadline = time.monotonic() + 10
        ready = b""
        while time.monotonic() < deadline and not ready:
            try:
                ready = os.read(read_fd, 32)
                if ready == b"":
                    pytest.fail("sandbox exited before its descendant became ready")
            except BlockingIOError:
                time.sleep(0.02)
        assert ready == b"alive"
        parent.kill()
        parent.wait(timeout=5)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            try:
                assert os.read(read_fd, 32) == b""
                write_kernel_evidence(
                    "parent-death", {
                        "descendant_pipe_closed_after_parent_death": True,
                        "forked_new_session_descendant_terminated": True,
                    },
                )
                break
            except BlockingIOError:
                time.sleep(0.02)
        else:
            pytest.fail("sandbox descendant retained the CDP pipe after parent death")
    finally:
        if parent.poll() is None:
            parent.kill()
        parent.wait(timeout=5)
        os.close(read_fd)


@pytest.mark.parametrize(("diagnostic", "reason"), [
    ("bwrap: Can't mount proc on /newroot/proc: Operation not permitted",
     "kernel_preflight_failed_proc_mount"),
    ("bwrap: cannot open /proc/sys/user/max_user_namespaces: Read-only file system",
     "kernel_preflight_failed_userns_limit"),
    ("bwrap: Creating new namespace failed: Permission denied",
     "kernel_preflight_failed_namespace"),
])
def test_preflight_reports_only_allowlisted_kernel_categories(
    monkeypatch, browser_bundle, diagnostic, reason,
) -> None:
    permit_host_user(monkeypatch)
    monkeypatch.setattr(shutil, "which", lambda _: "/usr/bin/true")
    monkeypatch.setattr(
        subprocess, "run",
        lambda *_, **__: subprocess.CompletedProcess([], 1, "", diagnostic + " /private/token"),
    )
    launch = BubblewrapBrowserLaunch(str(browser_bundle))
    with pytest.raises(BrowserIsolationUnavailable) as error:
        launch.prepare()
    assert error.value.reason == reason
    assert "private" not in str(error.value)
    assert launch.evidence["enforced"] is False
