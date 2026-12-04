"""Startup diagnostics preserve failures and expose only fixed, bounded facts."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from browserops_browser import session as session_module
from browserops_browser.sandbox import BrowserIsolationUnavailable
from browserops_browser.session import ControlledBrowserSession

_PRIVATE = "bow_" + "s" * 43 + " /private/customer-profile OPENAI_API_KEY=private-value"


def _harness(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> tuple[ControlledBrowserSession, dict[str, Any], list[str]]:
    operations: list[str] = []
    page = SimpleNamespace(set_default_timeout=Mock())
    context = SimpleNamespace(
        route=AsyncMock(),
        route_web_socket=AsyncMock(),
        new_page=AsyncMock(return_value=page),
        close=AsyncMock(side_effect=lambda: operations.append("context_close")),
    )
    browser = SimpleNamespace(
        new_context=AsyncMock(return_value=context),
        is_connected=Mock(return_value=True),
        close=AsyncMock(side_effect=lambda: operations.append("browser_close")),
    )
    driver = SimpleNamespace(
        chromium=SimpleNamespace(
            executable_path="/synthetic/chrome",
            launch=AsyncMock(return_value=browser),
        ),
        stop=AsyncMock(side_effect=lambda: operations.append("driver_stop")),
    )
    manager = SimpleNamespace(start=AsyncMock(return_value=driver))
    broker = SimpleNamespace(
        __aenter__=AsyncMock(),
        __aexit__=AsyncMock(side_effect=lambda *_: operations.append("broker_close")),
    )
    profile = SimpleNamespace(
        prepare=Mock(),
        executable_path="/synthetic/chromium-launcher",
        env={"PATH": "/usr/bin:/bin"},
        evidence={"backend": "bubblewrap", "prepared": True},
        close=Mock(side_effect=lambda: operations.append("profile_close")),
    )

    def snapshot() -> dict[str, object]:
        operations.append("resource_snapshot")
        return {"status": "available", "host_uid_threads": 510}

    monkeypatch.setattr(session_module, "ReadOnlyEgressBroker", lambda **_: broker)
    monkeypatch.setattr(session_module, "async_playwright", lambda: manager)
    monkeypatch.setattr(session_module, "BubblewrapBrowserLaunch", lambda **_: profile)
    resolver = Mock(return_value="/synthetic/chrome-headless-shell")
    monkeypatch.setattr(session_module, "resolve_chromium_executable", resolver)
    monkeypatch.setattr(session_module, "resource_snapshot", snapshot)
    session = ControlledBrowserSession({"http://127.0.0.1"}, tmp_path, isolation="bubblewrap")
    stages = {
        "broker_start": broker.__aenter__,
        "driver_start": manager.start,
        "browser_executable_resolve": resolver,
        "profile_prepare": profile.prepare,
        "browser_launch": driver.chromium.launch,
        "context_create": browser.new_context,
        "http_route_install": context.route,
        "websocket_route_install": context.route_web_socket,
        "page_create": context.new_page,
        "page_timeout_configure": page.set_default_timeout,
    }
    return session, {"stages": stages, "browser": browser, "driver": driver}, operations


def _report(directory: Path) -> dict[str, Any]:
    return json.loads((directory / "isolation-report.json").read_text())


@pytest.mark.parametrize(
    "stage",
    [
        "broker_start",
        "driver_start",
        "browser_executable_resolve",
        "profile_prepare",
        "browser_launch",
        "context_create",
        "http_route_install",
        "websocket_route_install",
        "page_create",
        "page_timeout_configure",
    ],
)
async def test_failure_stages_preserve_error_and_capture_resources_before_cleanup(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, stage: str
) -> None:
    session, harness, operations = _harness(monkeypatch, tmp_path)
    failure = RuntimeError(_PRIVATE)
    harness["stages"][stage].side_effect = failure

    with pytest.raises(RuntimeError) as captured:
        await session.__aenter__()
    assert captured.value is failure
    report = _report(tmp_path)
    facts = report["failure_diagnostics"]
    assert report["status"] == "failed"
    assert report["error_code"] == "browser_session_start_failed"
    launched = stage in {
        "context_create",
        "http_route_install",
        "websocket_route_install",
        "page_create",
        "page_timeout_configure",
    }
    assert report["enforced"] is launched
    assert facts["startup_stage"] == stage
    assert facts["exception_type"] == "RuntimeError"
    assert facts["exception_category"] == "runtime"
    assert facts["browser_connected"] is launched
    assert facts["browser_connection_observed"] is True
    assert facts["resource_snapshot"]["host_uid_threads"] == 510
    assert operations[0] == "resource_snapshot"
    assert "broker_close" in operations
    assert _PRIVATE not in json.dumps(report)
    assert "private-value" not in json.dumps(report)
    assert "bow_" not in json.dumps(report)
    assert session.page is None
    assert session._browser is None
    assert session._egress is None


async def test_wrapped_launch_failure_keeps_code_and_only_fixed_underlying_markers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    session, harness, _ = _harness(monkeypatch, tmp_path)
    harness["stages"]["browser_launch"].side_effect = PlaywrightError(
        "pthread_create: Resource temporarily unavailable (11) " + _PRIVATE
    )
    with pytest.raises(BrowserIsolationUnavailable) as captured:
        await session.__aenter__()
    assert captured.value.reason == "chromium_launch_failed"
    report = _report(tmp_path)
    assert report["error_code"] == "browser_isolation_unavailable"
    assert report["enforced"] is False
    facts = report["failure_diagnostics"]
    assert facts["exception_type"] == "BrowserIsolationUnavailable"
    assert facts["exception_category"] == "isolation"
    assert facts["error_markers"] == [
        "resource_temporarily_unavailable",
        "thread_creation_failed",
    ]
    assert _PRIVATE not in json.dumps(report)


@pytest.mark.parametrize(
    ("message", "markers"),
    [
        ("EMFILE: too many open files", ["too_many_open_files"]),
        ("renderer out of memory; oom-kill", ["out_of_memory"]),
        ("Target page, context or browser has been closed", ["target_closed"]),
        ("Page crashed", ["page_crashed"]),
        ("Unclassified private message", []),
    ],
)
async def test_error_text_is_reduced_to_fixed_marker_values(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, message: str, markers: list[str]
) -> None:
    session, harness, _ = _harness(monkeypatch, tmp_path)
    failure = PlaywrightError(message + " " + _PRIVATE)
    harness["stages"]["page_create"].side_effect = failure
    with pytest.raises(PlaywrightError) as captured:
        await session.__aenter__()
    assert captured.value is failure
    report = _report(tmp_path)
    facts = report["failure_diagnostics"]
    assert facts["exception_type"] == "PlaywrightError"
    assert facts["error_markers"] == markers
    assert report["status"] == "failed" and report["enforced"] is True
    assert message not in json.dumps(report)
    assert "private-value" not in json.dumps(report)


@pytest.mark.parametrize(
    ("failure", "expected_type", "category"),
    [
        (PlaywrightTimeoutError(_PRIVATE), "PlaywrightTimeoutError", "timeout"),
        (asyncio.CancelledError(_PRIVATE), "CancelledError", "cancelled"),
        (type("PrivateClassName", (Exception,), {})(_PRIVATE), "OtherException", "other"),
    ],
)
async def test_exception_classification_is_allowlisted_and_does_not_replace_failure(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    failure: BaseException,
    expected_type: str,
    category: str,
) -> None:
    session, harness, _ = _harness(monkeypatch, tmp_path)
    harness["stages"]["page_create"].side_effect = failure
    with pytest.raises(type(failure)) as captured:
        await session.__aenter__()
    assert captured.value is failure
    facts = _report(tmp_path)["failure_diagnostics"]
    assert facts["exception_type"] == expected_type
    assert facts["exception_category"] == category
    assert "PrivateClassName" not in json.dumps(facts)
    assert "private-value" not in json.dumps(facts)


async def test_diagnostic_collection_failure_cannot_mask_startup_error_or_cleanup(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    session, harness, operations = _harness(monkeypatch, tmp_path)
    failure = RuntimeError("original startup failure " + _PRIVATE)
    harness["stages"]["page_create"].side_effect = failure
    harness["browser"].is_connected.side_effect = RuntimeError(_PRIVATE)
    monkeypatch.setattr(session_module, "resource_snapshot", Mock(side_effect=OSError(_PRIVATE)))
    with pytest.raises(RuntimeError) as captured:
        await session.__aenter__()
    assert captured.value is failure
    facts = _report(tmp_path)["failure_diagnostics"]
    assert facts["browser_connected"] is False
    assert facts["browser_connection_observed"] is False
    assert facts["resource_snapshot"] == {"status": "unavailable", "reason": "collection_failed"}
    assert "context_close" in operations and "browser_close" in operations
    assert "private-value" not in json.dumps(facts)


async def test_success_keeps_launch_configuration_and_does_not_collect_failure_snapshot(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    session, harness, operations = _harness(monkeypatch, tmp_path)
    async with session:
        report = _report(tmp_path)
        assert report["enforced"] is True
        assert report["status"] == "launched"
        assert "failure_diagnostics" not in report
        assert "resource_snapshot" not in operations
        harness["driver"].chromium.launch.assert_awaited_once_with(
            headless=True,
            executable_path="/synthetic/chromium-launcher",
            env={"PATH": "/usr/bin:/bin"},
        )


async def test_session_passes_explicit_environment_override_to_binary_selector(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("BROWSEROPS_CHROMIUM_EXECUTABLE", "/configured/browser")
    session, harness, _ = _harness(monkeypatch, tmp_path)
    async with session:
        harness["stages"]["browser_executable_resolve"].assert_called_once_with(
            "/synthetic/chrome", headless=True, explicit_path="/configured/browser"
        )
