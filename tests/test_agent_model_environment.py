"""Offline checks at CLI subprocess launch boundaries."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from browserops_agent import __main__ as cli
from browserops_agent import demo, worker
from browserops_agent.fixture import FixtureGateway
from browserops_agent.gateway import OpenAICompatibleGateway
from browserops_browser import session

_KEY = "BROWSEROPS_MODEL_API_KEY"
_FAKE = "synthetic-model-credential"
_ORIGIN = "http://127.0.0.1:3100"


@pytest.fixture(autouse=True)
def offline_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in tuple(os.environ):
        if name.startswith("BROWSEROPS_MODEL_"):
            monkeypatch.delenv(name)
    monkeypatch.setenv(_KEY, _FAKE)
    monkeypatch.setenv("BROWSEROPS_MODEL_BASE_URL", "http://127.0.0.1:9/v1")
    monkeypatch.setenv("BROWSEROPS_MODEL_NAME", "offline")
    monkeypatch.setenv("BROWSEROPS_AGENT_ALLOW_COMPATIBLE", "1")
    monkeypatch.setenv("BROWSEROPS_AGENT_ORIGIN", _ORIGIN)
    monkeypatch.setenv("BROWSEROPS_TEST_MARKER", "preserved")


@pytest.mark.parametrize("command", ["demo", "eval"])
@pytest.mark.parametrize("provider", ["compatible", "fixture"])
def test_demo_process_and_cli_keep_key_only_in_gateway(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str, provider: str,
) -> None:
    if provider == "fixture":
        monkeypatch.delenv("BROWSEROPS_MODEL_NAME")
    server = Mock(return_value=Mock(poll=Mock(return_value=None)))
    monkeypatch.setattr(demo.subprocess, "Popen", server)
    health = Mock(return_value=SimpleNamespace(status_code=200))
    monkeypatch.setattr(demo.httpx.Client, "get", health)

    def check_gateway(gateway) -> None:
        if provider == "fixture":
            assert isinstance(gateway, FixtureGateway)
        else:
            assert isinstance(gateway, OpenAICompatibleGateway)
            assert gateway.config.api_key == _FAKE
        assert _KEY not in os.environ
        assert os.environ["BROWSEROPS_TEST_MARKER"] == "preserved"

    async def run_one(task, origin, output, gateway, database, limits):
        check_gateway(gateway)
        return 0

    async def evaluate(suite, gateway, **kwargs):
        check_gateway(gateway)
        return {"status": "passed"}

    monkeypatch.setattr(cli, "_run_one", run_one)
    monkeypatch.setattr(cli, "evaluate", evaluate)
    args = [command, "--provider", provider, "--output", str(tmp_path / "run")]
    assert cli.main(args) == 0
    assert os.environ[_KEY] == _FAKE
    child_env = server.call_args.kwargs["env"]
    assert _KEY not in child_env
    assert child_env["BROWSEROPS_TEST_MARKER"] == "preserved"
    assert child_env["BROWSEROPS_AUTH_MODE"] == "demo"


@pytest.mark.parametrize("command", ["run", "worker"])
@pytest.mark.parametrize("key", [_FAKE, "", None])
def test_driver_and_browser_exclude_key_and_failed_start_restores_parent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str, key: str | None,
) -> None:
    if key is None:
        monkeypatch.delenv(_KEY)
    else:
        monkeypatch.setenv(_KEY, key)
    observed: list[tuple[str, bool]] = []

    async def launch(*, env, **kwargs):
        observed.append(("chromium", _KEY in (os.environ if env is None else env)))
        raise OSError("offline launch failure")

    async def start():
        observed.append(("driver", _KEY in os.environ))
        return SimpleNamespace(chromium=SimpleNamespace(launch=launch), stop=AsyncMock())

    monkeypatch.setattr(session, "async_playwright", lambda: SimpleNamespace(start=start))
    monkeypatch.setattr(session, "ReadOnlyEgressBroker", lambda **_: AsyncMock())
    task_json = cli._task(None).model_dump_json()
    output = tmp_path / "run"
    if command == "run":
        task = tmp_path / "task.json"
        task.write_text(task_json, encoding="utf-8")
        assert cli.main([
            "run", "--provider", "compatible", "--task", str(task),
            "--origin", _ORIGIN, "--output", str(output),
        ]) == 2
    else:
        run = {"task_json": task_json, "provider": "compatible"}
        with pytest.raises(OSError, match="offline launch failure"):
            asyncio.run(worker._execute(run, output, str(tmp_path / "demo.sqlite3")))
    assert observed == [("driver", False), ("chromium", False)]
    assert os.getenv(_KEY) == key
    assert os.environ["BROWSEROPS_TEST_MARKER"] == "preserved"
