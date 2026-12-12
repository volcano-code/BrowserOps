"""CLI artifact checks and evaluation schema validation, without model services."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from browserops_agent.__main__ import main, parser
from browserops_agent.evaluation import EvaluationSuite, load_suite
from browserops_agent.trace import RunJournal, write_json


def test_readonly_suite_has_distinct_tasks_without_expected_answers() -> None:
    suite = load_suite(Path("evals/opsbench/tasks.readonly.v1.json"))
    assert len(suite.cases) == 12
    assert sum(case.split == "development" for case in suite.cases) == 3
    assert sum(case.split == "held_out" for case in suite.cases) == 9
    assert {case.task.goal.kind for case in suite.cases} == {
        "customer_lookup", "customer_segment", "ticket_lookup"
    }
    for case in suite.cases:
        assert set(case.task.model_dump()) == {"task_id", "instruction", "goal"}
    payload = suite.model_dump()
    payload["cases"].append(payload["cases"][0])
    with pytest.raises(ValueError, match="unique"):
        EvaluationSuite.model_validate(payload)


def test_cli_defaults_to_no_external_provider() -> None:
    args = parser().parse_args(["demo"])
    assert args.provider == "fixture"
    assert args.max_steps == 8
    assert args.timeout_seconds == 90


def test_evaluation_cli_defaults_to_versioned_public_suite_without_repetition_surprise() -> None:
    args = parser().parse_args(["eval"])
    assert args.provider == "fixture"
    assert args.suite.resolve() == Path("evals/opsbench/tasks.readonly.v2.json").resolve()
    assert args.repetitions == 1
    assert args.order_seed == 0


@pytest.mark.parametrize("option", [
    ["--repetitions", "0"], ["--repetitions", "11"], ["--order-seed", "-1"],
    ["--order-seed", "4294967296"], ["--suite", "missing-suite.json"],
])
def test_invalid_eval_config_fails_before_provider_server_or_artifact_creation(
    tmp_path, monkeypatch, option,
) -> None:
    import browserops_agent.__main__ as command

    def never(*args, **kwargs):
        pytest.fail("invalid evaluation configuration must not start external work")

    monkeypatch.setattr(command, "_gateway", never)
    monkeypatch.setattr(command, "DemoSandbox", never)
    output = tmp_path / "never-created"
    assert main(["eval", *option, "--output", str(output)]) == 2
    assert not output.exists()


def test_cli_missing_provider_config_makes_no_output(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("BROWSEROPS_MODEL_BASE_URL", raising=False)
    monkeypatch.delenv("BROWSEROPS_MODEL_NAME", raising=False)
    output = tmp_path / "not-created"
    assert main(["demo", "--provider", "compatible", "--output", str(output)]) == 2
    assert not output.exists()


def test_cli_replay_checks_terminal_hash_and_status(tmp_path, capsys) -> None:
    journal = RunJournal(tmp_path)
    journal.append("run_started", {"task_id": "fixture"})
    journal.append("run_finished", {"status": "verified"})
    run = {"status": "verified", "trace_sha256": journal.last_sha256}
    write_json(tmp_path / "run.json", run)
    assert main(["replay", str(journal.path)]) == 0
    assert json.loads(capsys.readouterr().out)["journal_integrity"] == "verified"
    run["status"] = "completed_unverified"
    write_json(tmp_path / "run.json", run)
    assert main(["replay", str(journal.path)]) == 2
    run["status"] = "verified"
    run["trace_sha256"] = "f" * 64
    write_json(tmp_path / "run.json", run)
    assert main(["replay", str(journal.path)]) == 2


def test_benchmark_cli_rejects_model_provider_and_invalid_configuration(tmp_path) -> None:
    with pytest.raises(SystemExit) as error:
        parser().parse_args(["benchmark", "--provider", "compatible"])
    assert error.value.code == 2
    output = tmp_path / "never-created"
    assert main([
        "benchmark", "--concurrency", "2", "2", "--output", str(output)
    ]) == 2
    assert not output.exists()


@pytest.mark.parametrize(("status", "expected"), [("passed", 0), ("failed", 1)])
def test_benchmark_cli_requires_passed_report_for_success(
    tmp_path, monkeypatch, capsys, status, expected
) -> None:
    from browserops_agent.benchmarks import runner

    output = tmp_path / "benchmark"
    received = []

    async def measured(destination, config):
        received.append((destination, config))
        return {"status": status}

    monkeypatch.setattr(runner, "run_benchmark", measured)
    assert main([
        "benchmark", "--concurrency", "1", "2", "--samples-per-level", "6",
        "--fault-repetitions", "2", "--output", str(output),
    ]) == expected
    destination, config = received[0]
    assert destination == output
    assert config.concurrency == (1, 2)
    assert config.samples_per_level == 6
    assert config.fault_repetitions == 2
    assert json.loads(capsys.readouterr().out)["status"] == status
