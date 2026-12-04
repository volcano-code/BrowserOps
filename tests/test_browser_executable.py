"""Exact headless selection must never guess, install, or silently fall back."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from browserops_browser import executable as executable_module
from browserops_browser.executable import resolve_chromium_executable
from browserops_browser.sandbox import BrowserIsolationUnavailable


def _payload(path: Path) -> bytes:
    return json.dumps(
        {
            "schema_version": 1,
            "name": "chromium-headless-shell",
            "browserName": "chromium",
            "path": str(path),
        }
    ).encode()


@pytest.fixture
def shell_binary(tmp_path: Path) -> Path:
    selected = tmp_path / "exact-pinned-shell"
    selected.write_bytes(b"\x7fELFsynthetic-not-executed")
    selected.chmod(0o755)
    return selected


@pytest.mark.parametrize(
    ("headless", "explicit", "expected"),
    [
        (True, "/configured/browser", "/configured/browser"),
        (False, "/configured/browser", "/configured/browser"),
        (False, None, "/playwright/regular-chromium"),
    ],
)
def test_override_and_headed_selection_do_not_consult_registry(
    monkeypatch: pytest.MonkeyPatch, headless: bool, explicit: str | None, expected: str
) -> None:
    def unexpected_lookup() -> bytes:
        raise AssertionError("explicit/headed selection must not query the registry")

    monkeypatch.setattr(executable_module, "_registry_payload", unexpected_lookup)
    assert (
        resolve_chromium_executable(
            "/playwright/regular-chromium", headless=headless, explicit_path=explicit
        )
        == expected
    )


def test_headless_uses_exact_registry_result_without_deriving_cache_layout(
    monkeypatch: pytest.MonkeyPatch, shell_binary: Path
) -> None:
    monkeypatch.setattr(executable_module, "_registry_payload", lambda: _payload(shell_binary))
    assert resolve_chromium_executable("/different/regular-chromium") == str(shell_binary)


@pytest.mark.parametrize(
    "change",
    [
        "missing_name",
        "wrong_name",
        "wrong_browser",
        "wrong_schema",
        "relative",
        "path_type",
        "extra",
    ],
)
def test_incompatible_registry_shapes_fail_closed(
    monkeypatch: pytest.MonkeyPatch, shell_binary: Path, change: str
) -> None:
    data = json.loads(_payload(shell_binary))
    if change == "missing_name":
        data.pop("name")
    elif change == "wrong_name":
        data["name"] = "chromium"
    elif change == "wrong_browser":
        data["browserName"] = "firefox"
    elif change == "wrong_schema":
        data["schema_version"] = True
    elif change == "relative":
        data["path"] = "guessed-cache/old-shell"
    elif change == "path_type":
        data["path"] = [str(shell_binary)]
    else:
        data["private"] = "/private/credential"
    monkeypatch.setattr(executable_module, "_registry_payload", lambda: json.dumps(data).encode())
    with pytest.raises(BrowserIsolationUnavailable) as captured:
        resolve_chromium_executable(str(shell_binary))
    assert captured.value.reason == "registry_unavailable"
    assert "/private" not in str(captured.value)


@pytest.mark.parametrize("payload", [b"[]", b"not json", b"x" * 8193, b'{"name":1,"name":2}'])
def test_malformed_or_unbounded_registry_payload_is_not_accepted(
    monkeypatch: pytest.MonkeyPatch, payload: bytes
) -> None:
    monkeypatch.setattr(executable_module, "_registry_payload", lambda: payload)
    with pytest.raises(BrowserIsolationUnavailable) as captured:
        resolve_chromium_executable("/regular-chromium")
    assert captured.value.reason == "registry_unavailable"


@pytest.mark.parametrize("state", ["missing", "directory", "not_executable"])
def test_unusable_shell_never_falls_back_to_an_existing_regular_browser(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, shell_binary: Path, state: str
) -> None:
    selected = tmp_path / "selected-shell"
    if state == "directory":
        selected.mkdir()
    elif state == "not_executable":
        selected.write_bytes(b"not executable")
        selected.chmod(0o600)
    monkeypatch.setattr(executable_module, "_registry_payload", lambda: _payload(selected))
    with pytest.raises(BrowserIsolationUnavailable) as captured:
        resolve_chromium_executable(str(shell_binary))
    assert captured.value.reason == "headless_shell_missing"
    assert str(tmp_path) not in str(captured.value)


def test_registry_adapter_uses_bundled_driver_and_preserves_cache_configuration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from playwright._impl import _driver

    seen: dict[str, Any] = {}

    def query(command: list[str], environment: dict[str, str]) -> bytes:
        seen.update(command=command, environment=environment)
        return b"{}"

    monkeypatch.setattr(
        _driver, "compute_driver_executable", lambda: ("/bundled/node", "/pkg/cli.js")
    )
    monkeypatch.setattr(executable_module, "_bounded_query", query)
    monkeypatch.setenv("NODE_OPTIONS", "--require=/private/preload.js")
    monkeypatch.setenv("NODE_PATH", "/private/node-modules")
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", "/configured/playwright-cache")
    monkeypatch.setenv("XDG_CACHE_HOME", "/configured/xdg-cache")
    monkeypatch.setenv("INIT_CWD", "/configured/initial-directory")
    assert executable_module._registry_payload() == b"{}"
    assert seen["command"] == [
        "/bundled/node",
        "-e",
        executable_module._REGISTRY_SCRIPT,
        "/pkg/lib/coreBundle.js",
    ]
    assert "NODE_OPTIONS" not in seen["environment"]
    assert "NODE_PATH" not in seen["environment"]
    assert seen["environment"]["PLAYWRIGHT_BROWSERS_PATH"] == "/configured/playwright-cache"
    assert seen["environment"]["XDG_CACHE_HOME"] == "/configured/xdg-cache"
    assert seen["environment"]["INIT_CWD"] == "/configured/initial-directory"


def test_bounded_subprocess_discards_stderr_and_reads_only_its_response(capfd) -> None:
    result = executable_module._bounded_query(
        [sys.executable, "-c", "import sys; print('{}'); print('private-error', file=sys.stderr)"],
        dict(os.environ),
    )
    assert result == b"{}\n"
    assert "private-error" not in capfd.readouterr().err


@pytest.mark.parametrize("failure", ["oversize", "timeout", "exit"])
def test_query_failure_is_bounded_sanitized_and_reaps_its_child(
    monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    original_popen = subprocess.Popen
    children = []

    def capture(*args: Any, **kwargs: Any):
        child = original_popen(*args, **kwargs)
        children.append(child)
        return child

    monkeypatch.setattr(executable_module.subprocess, "Popen", capture)
    monkeypatch.setattr(executable_module, "_QUERY_TIMEOUT_SECONDS", 0.2)
    script = {
        "oversize": "import sys; sys.stdout.write('x' * 1000000)",
        "timeout": "import threading; threading.Event().wait()",
        "exit": "import sys; print('/private/secret', file=sys.stderr); sys.exit(2)",
    }[failure]
    with pytest.raises(BrowserIsolationUnavailable) as captured:
        executable_module._bounded_query([sys.executable, "-c", script], dict(os.environ))
    assert captured.value.reason == "registry_unavailable"
    assert "/private" not in str(captured.value)
    assert len(children) == 1 and children[0].poll() is not None


def test_real_pinned_registry_lookup_is_read_only_when_its_shell_is_missing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Exercise the installed driver's actual registry. A nonexistent explicit
    # cache proves no runtime install or fallback to another installed revision.
    cache = tmp_path / "uninstalled-browser-cache"
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(cache))
    monkeypatch.setenv("NODE_OPTIONS", "--require=/private/must-not-be-loaded.js")
    with pytest.raises(BrowserIsolationUnavailable) as captured:
        resolve_chromium_executable("/unrelated/regular-chromium")
    assert captured.value.reason == "headless_shell_missing"
    assert not cache.exists()
    assert str(tmp_path) not in str(captured.value)
