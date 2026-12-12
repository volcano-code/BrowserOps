"""Installed command behavior and resources, without starting a model or server."""

from __future__ import annotations

from pathlib import Path

import pytest

from browserops_agent import __main__ as agent_command
from browserops_agent.evaluation import load_suite
from browserops_demo import __main__ as api_command


def test_api_command_preserves_environment_and_loopback_default(monkeypatch) -> None:
    observed = []
    monkeypatch.setattr(api_command.uvicorn, "run", lambda *a, **kw: observed.append((a, kw)))
    for key in ("BROWSEROPS_DEMO_HOST", "BROWSEROPS_DEMO_PORT", "BROWSEROPS_DEMO_RELOAD"):
        monkeypatch.delenv(key, raising=False)
    assert api_command.main([]) == 0
    assert observed == [(("browserops_demo.app:app",), {
        "host": "127.0.0.1", "port": 3100, "reload": False,
    })]

    monkeypatch.setenv("BROWSEROPS_DEMO_HOST", "::1")
    monkeypatch.setenv("BROWSEROPS_DEMO_PORT", "4100")
    monkeypatch.setenv("BROWSEROPS_DEMO_RELOAD", "true")
    assert api_command.main([]) == 0
    assert observed[-1][1] == {"host": "::1", "port": 4100, "reload": True}


@pytest.mark.parametrize("value", ["0", "-1", "65536", "not-a-port", "3.1"])
def test_invalid_api_port_fails_before_start_without_echoing_value(
    monkeypatch, capsys, value,
) -> None:
    monkeypatch.setenv("BROWSEROPS_DEMO_PORT", value)

    def unexpected(*args, **kwargs):
        pytest.fail("invalid port started the API")

    monkeypatch.setattr(api_command.uvicorn, "run", unexpected)
    assert api_command.main([]) == 2
    output = capsys.readouterr()
    assert not output.out
    assert output.err == "BROWSEROPS_DEMO_PORT must be an integer from 1 to 65535.\n"


def test_api_help_does_not_start_server_or_validate_runtime_environment(
    monkeypatch, capsys,
) -> None:
    monkeypatch.setenv("BROWSEROPS_DEMO_PORT", "unconfigured")

    def unexpected(*args, **kwargs):
        pytest.fail("help started the API")

    monkeypatch.setattr(api_command.uvicorn, "run", unexpected)
    with pytest.raises(SystemExit) as result:
        api_command.main(["--help"])
    assert result.value.code == 0
    assert "Run the BrowserOps" in capsys.readouterr().out


def test_source_evaluation_default_is_independent_of_working_directory(
    monkeypatch, tmp_path,
) -> None:
    monkeypatch.chdir(tmp_path)
    parsed = agent_command.parser().parse_args(["eval"])
    suite = load_suite(parsed.suite)
    assert suite.suite_id == "opsbench-readonly-v2"
    assert len(suite.cases) == 30
    assert parsed.provider == "fixture"


def test_installed_evaluation_uses_packaged_suite_over_unrelated_working_directory(
    monkeypatch, tmp_path,
) -> None:
    source = agent_command._default_suite().read_bytes()
    package = tmp_path / "site-packages" / "browserops_agent"
    bundled = package / "data" / "tasks.readonly.v2.json"
    bundled.parent.mkdir(parents=True)
    bundled.write_bytes(source)
    monkeypatch.setattr(agent_command, "__file__", str(package / "__main__.py"))
    elsewhere = tmp_path / "unrelated"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    args = agent_command.parser().parse_args(["eval"])
    assert args.suite == bundled
    assert len(load_suite(args.suite).cases) == 30
    explicit = agent_command.parser().parse_args(["eval", "--suite", "custom-suite.json"])
    assert explicit.suite == Path("custom-suite.json")


def test_only_the_rootless_worker_needs_an_unmasked_proc_mount() -> None:
    units = Path(__file__).resolve().parents[1] / "deploy" / "systemd"
    api = (units / "browserops-api.service").read_text().splitlines()
    worker = (units / "browserops-worker@.service").read_text().splitlines()
    for setting in ("User=browserops", "NoNewPrivileges=yes", "CapabilityBoundingSet=",
                    "ProtectSystem=strict", "PrivateDevices=yes", "ProtectKernelModules=yes"):
        assert setting in api and setting in worker
    for setting in ("ProtectKernelTunables=yes", "ProtectKernelLogs=yes"):
        assert setting in api and setting not in worker
    assert "ReadOnlyPaths=/sys" in worker
    assert "SystemCallFilter=~syslog" in worker
    assert any(line.startswith("ExecStartPre=/opt/browserops/venv/bin/browserops-isolation ")
               for line in worker)
