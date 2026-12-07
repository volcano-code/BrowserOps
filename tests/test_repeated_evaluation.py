"""Scheduled-population, provenance and failure accounting without a browser service."""

from __future__ import annotations

import asyncio
import hashlib
import json
import sqlite3
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import pytest

from browserops_agent import evaluation
from browserops_agent.acceptance import acceptance_contract_id, acceptance_contract_sha256
from browserops_agent.evaluation import EvaluationSuite, evaluate, validate_evaluation_config
from browserops_agent.evaluation_metrics import distribution, summarize, task_summary
from browserops_agent.fixture import FixtureGateway
from browserops_agent.grader import DemoReadOnlyGrader
from browserops_agent.trace import RunJournal, canonical_json, write_json
from browserops_demo.store import DemoStore


def suite_payload(size: int = 3) -> dict:
    return {
        "schema_version": 2,
        "suite_id": "tests-v2",
        "dataset_id": "crm-baseline-v1",
        "cases": [{
            "split": "development" if index == 0 else "held_out",
            "acceptance_contract": "browserops.customer_lookup.v1",
            "tags": ["empty", "lookup"],
            "task": {
                "task_id": f"EMPTY-{index}",
                "instruction": "Return the complete record, or a verified empty answer.",
                "goal": {"kind": "customer_lookup", "customer_id": "CUST-9999"},
            },
        } for index in range(size)],
    }


@pytest.fixture
def harness(tmp_path, monkeypatch):
    database = tmp_path / "demo.sqlite3"
    store = DemoStore(database)
    store.close()
    before = DemoReadOnlyGrader(database).capture()
    state = SimpleNamespace(
        database=database, entries=0, exits=0, calls=[], enter_fail=set(), exit_fail=set(),
        outcomes=[], after_run=None, after_close=None,
    )

    class Session:
        def __init__(self, origins, directory):
            self.directory = directory
            self.allowed_origins = origins
            self.index = -1

        async def __aenter__(self):
            state.entries += 1
            self.index = state.entries
            if self.index in state.enter_fail:
                raise RuntimeError("secret-browser-startup-diagnostic")
            return self

        async def __aexit__(self, *_args):
            state.exits += 1
            if state.after_close:
                state.after_close()
            if self.index in state.exit_fail:
                raise RuntimeError("secret-browser-teardown-diagnostic")

    class Agent:
        def __init__(self, *_args):
            pass

        async def run(self, task, _tools, *, artifact_dir, grader):
            state.calls.append(task.task_id)
            index = len(state.calls)
            outcome = state.outcomes[index - 1] if index <= len(state.outcomes) else {}
            if isinstance(outcome, BaseException):
                raise outcome
            grade = grader.grade(task.goal, [], before=before).to_dict()
            payload = {
                "task_id": task.task_id,
                "status": "verified",
                "error_code": None,
                "model_calls": 3,
                "tools_executed": 2,
                "elapsed_seconds": float(index),
                "input_tokens": 0,
                "output_tokens": 0,
                "cost_usd": 0.0,
                "usage_complete": True,
                "answer": {"rows": [], "as_of": None},
                "grade": grade,
                **outcome,
            }
            journal = RunJournal(artifact_dir)
            journal.append("run_started", {"task": task.model_dump(mode="json")})
            journal.append("run_finished", {
                "status": payload["status"], "error_code": payload["error_code"],
            })
            payload["trace_sha256"] = journal.last_sha256
            write_json(artifact_dir / "run.json", payload)
            if state.after_run:
                state.after_run()
            return SimpleNamespace(
                task_id=task.task_id, status=payload["status"], to_dict=lambda: payload,
            )

    monkeypatch.setattr(evaluation, "ControlledBrowserSession", Session)
    monkeypatch.setattr(evaluation, "ReadOnlyAgent", Agent)
    monkeypatch.setattr(evaluation, "ReadOnlyToolRegistry", lambda session, origin: session)
    # Persisted evidence validation has separate, non-mocked acceptance tests;
    # this fixture isolates scheduling and lifecycle/accounting failures.
    monkeypatch.setattr(evaluation, "verify_evaluation_result", lambda *_args: None)
    monkeypatch.setattr(evaluation, "_code_provenance", lambda: {
        "git_commit": "a" * 40, "tracked_worktree_dirty": False,
    })
    return state


async def run_evaluation(harness, output: Path, *, size: int = 3, **kwargs):
    return await evaluate(
        EvaluationSuite.model_validate(suite_payload(size)), FixtureGateway(),
        provider="fixture", origin="http://127.0.0.1:9999",
        database_path=harness.database, output=output, **kwargs,
    )


@pytest.mark.asyncio
async def test_repetitions_cover_population_and_bind_public_manifest(harness, tmp_path):
    output = tmp_path / "results"
    result = await run_evaluation(harness, output, repetitions=3, order_seed=77)
    assert result["status"] == "passed"
    assert result["total"] == result["verified"] == result["observed_runs"] == 9
    assert result["unique_tasks"] == result["stable_verified_tasks"] == 3
    assert result["success_rate"] == 1
    assert result["splits"]["development"]["total"] == 3
    assert result["splits"]["held_out"]["total"] == 6
    assert result["goal_families"]["customer_lookup"]["total"] == 9
    assert harness.entries == harness.exits == len(harness.calls) == 9
    assert Counter((run["task_id"], run["repeat"]) for run in result["runs"]) == Counter({
        (f"EMPTY-{task}", repeat): 1 for task in range(3) for repeat in range(1, 4)
    })
    assert all(task["answer_consistent"] for task in result["tasks"].values())
    assert result["dataset_integrity"]["passed"]

    manifest = json.loads((output / "manifest.json").read_text())
    suite = json.loads((output / "suite.json").read_text())
    digest = hashlib.sha256(canonical_json(manifest).encode()).hexdigest()
    assert result["manifest_sha256"] == digest
    assert manifest["suite_sha256"] == hashlib.sha256(canonical_json(suite).encode()).hexdigest()
    assert manifest["dataset_as_of"] == "2026-11-30"
    assert manifest["dataset_before_sha256"] == result["dataset_integrity"]["before_sha256"]
    assert manifest["code"]["git_commit"] == "a" * 40
    goal = EvaluationSuite.model_validate(suite).cases[0].task.goal
    assert manifest["contracts"] == {
        acceptance_contract_id(goal): acceptance_contract_sha256(goal),
    }
    records = [json.loads(line) for line in (output / "run-records.jsonl").read_text().splitlines()]
    assert records == result["runs"]
    for run in records:
        directory = output / run["artifact_directory"]
        assert json.loads((directory / "evaluation-record.json").read_text()) == run
        runtime = json.loads((directory / "run.json").read_text())
        assert runtime["trace_sha256"] == run["trace_sha256"]


@pytest.mark.asyncio
async def test_schedule_is_reproducible_and_seed_changes_order(harness, tmp_path):
    first = await run_evaluation(harness, tmp_path / "one", size=8, repetitions=2, order_seed=9)
    same = await run_evaluation(harness, tmp_path / "same", size=8, repetitions=2, order_seed=9)
    different = await run_evaluation(harness, tmp_path / "different", size=8,
                                     repetitions=2, order_seed=10)
    def ids(report):
        return [run["run_id"] for run in report["runs"]]
    assert ids(first) == ids(same)
    assert ids(first) != ids(different)
    assert set(ids(first)) == set(ids(different))


@pytest.mark.asyncio
async def test_failures_stay_in_denominator_and_unknown_usage_stays_unknown(harness, tmp_path):
    harness.outcomes = [
        {"status": "verification_failed", "error_code": None},
        {"status": "provider_error", "error_code": "provider_unavailable",
         "input_tokens": None, "output_tokens": None, "cost_usd": None,
         "usage_complete": False, "answer": None},
    ]
    result = await run_evaluation(harness, tmp_path / "results", repetitions=2)
    assert result["status"] == "failed"
    assert result["total"] == 6 and result["verified"] == 4
    assert result["success_rate"] == 4 / 6
    assert result["status_counts"] == {
        "verification_failed": 1, "provider_error": 1, "verified": 4,
    }
    assert result["error_counts"] == {"provider_unavailable": 1}
    assert result["agent_seconds"]["samples"] == 6
    assert result["agent_seconds"]["p50"] == 3
    assert result["agent_seconds"]["p95"] == result["agent_seconds"]["p99"] == 6
    assert result["input_tokens"] is result["output_tokens"] is result["cost_usd"] is None
    assert result["total_model_calls"] == 18
    assert result["stable_verified_tasks"] == 1


@pytest.mark.asyncio
async def test_setup_and_teardown_failures_are_preserved_without_rewriting_runtime(
    harness, tmp_path,
):
    harness.enter_fail = {1}
    harness.exit_fail = {2}
    output = tmp_path / "results"
    result = await run_evaluation(harness, output)
    assert result["total"] == result["observed_runs"] == 3
    assert result["verified"] == 1
    assert result["status_counts"] == {"setup_error": 1, "evidence_error": 1, "verified": 1}
    startup, teardown, success = result["runs"]
    assert startup["error_code"] == "browser_setup_failed"
    assert startup["model_calls"] == startup["cost_usd"] == 0
    assert startup["elapsed_seconds"] is None
    assert not (output / startup["artifact_directory"] / "events.jsonl").exists()
    assert teardown["error_code"] == "browser_teardown_failed"
    assert teardown["agent_status"] == "verified"
    assert json.loads((output / teardown["artifact_directory"] / "run.json").read_text())[
        "status"
    ] == "verified"
    assert success["status"] == "verified"
    assert "secret-browser" not in json.dumps(result)
    assert result["agent_seconds"]["samples"] == 2
    assert result["agent_seconds"]["missing"] == 1


@pytest.mark.asyncio
async def test_interrupt_checkpoints_pending_cases_and_propagates(harness, tmp_path):
    harness.outcomes = [{}, asyncio.CancelledError()]
    output = tmp_path / "interrupted"
    with pytest.raises(asyncio.CancelledError):
        await run_evaluation(harness, output, repetitions=2)
    result = json.loads((output / "report.json").read_text())
    assert result["status"] == "incomplete"
    assert result["error_code"] == "evaluation_interrupted"
    assert result["total"] == result["planned_runs"] == 6
    assert result["verified"] == 1 and result["observed_runs"] == 2
    assert result["status_counts"] == {"verified": 1, "interrupted": 1, "not_run": 4}
    assert result["success_rate"] == 1 / 6
    assert len((output / "run-records.jsonl").read_text().splitlines()) == 6
    assert len(json.loads((output / "manifest.json").read_text())["schedule"]) == 6
    assert len(list(output.glob("repeat-*/*/evaluation-record.json"))) == 2


@pytest.mark.asyncio
async def test_business_mutation_cannot_become_the_next_runs_new_baseline(harness, tmp_path):
    def mutate():
        with sqlite3.connect(harness.database) as connection:
            connection.execute("UPDATE customers SET owner = 'unexpected' WHERE id = 'CUST-0001'")

    harness.after_close = mutate
    result = await run_evaluation(harness, tmp_path / "results")
    assert result["status"] == "failed"
    assert result["verified"] == 0
    assert result["status_counts"] == {"state_changed": 3}
    assert result["runs"][0]["error_code"] == "business_state_changed_after_run"
    assert all(run["error_code"] == "business_state_changed_before_run"
               for run in result["runs"][1:])
    assert len(harness.calls) == 1
    assert result["dataset_integrity"]["passed"] is False
    assert result["error_code"] == "business_state_changed"


@pytest.mark.asyncio
async def test_mislabeled_initial_dataset_cannot_run_or_pass(harness, tmp_path):
    with sqlite3.connect(harness.database) as connection:
        connection.execute("UPDATE customers SET name = 'different' WHERE id = 'CUST-0001'")
    result = await run_evaluation(harness, tmp_path / "results")
    assert result["status"] == "failed"
    assert result["error_code"] == "dataset_profile_mismatch"
    assert result["total"] == 3 and result["observed_runs"] == 0
    assert result["status_counts"] == {"not_run": 3}
    assert harness.entries == 0


@pytest.mark.asyncio
async def test_final_snapshot_failure_prevents_pass_even_if_all_agents_verified(
    harness, tmp_path, monkeypatch,
):
    capture = DemoReadOnlyGrader.capture
    fail_final = False

    def inspect(self):
        nonlocal fail_final
        if len(harness.calls) == 1 and harness.exits == 1:
            if fail_final:
                raise OSError("secret-database-error")
            fail_final = True
        return capture(self)

    monkeypatch.setattr(DemoReadOnlyGrader, "capture", inspect)
    result = await run_evaluation(harness, tmp_path / "results", size=1)
    assert result["verified"] == result["total"] == 1
    assert result["status"] == "failed"
    assert result["error_code"] == "final_snapshot_failed"
    assert result["dataset_integrity"]["passed"] is False
    assert "secret-database" not in json.dumps(result)


@pytest.mark.asyncio
async def test_existing_artifacts_are_never_overwritten(harness, tmp_path):
    output = tmp_path / "results"
    await run_evaluation(harness, output)
    original = (output / "report.json").read_bytes()
    with pytest.raises(ValueError, match="already contains"):
        await run_evaluation(harness, output)
    assert (output / "report.json").read_bytes() == original
    assert len(harness.calls) == 3


@pytest.mark.asyncio
async def test_evidence_validator_failure_cannot_remain_verified(harness, tmp_path, monkeypatch):
    def reject(*_args):
        raise ValueError("secret-artifact-content")

    monkeypatch.setattr(evaluation, "verify_evaluation_result", reject)
    result = await run_evaluation(harness, tmp_path / "results", size=1)
    assert result["status"] == "failed" and result["verified"] == 0
    assert result["status_counts"] == {"evidence_error": 1}
    assert result["runs"][0]["error_code"] == "evaluation_evidence_mismatch"
    assert result["runs"][0]["agent_status"] == "verified"
    assert harness.exits == 1
    assert "secret-artifact" not in json.dumps(result)


@pytest.mark.asyncio
async def test_initial_snapshot_failure_keeps_the_scheduled_population(
    harness, tmp_path, monkeypatch,
):
    def fail(_self):
        raise OSError("secret-initial-snapshot")

    monkeypatch.setattr(DemoReadOnlyGrader, "capture", fail)
    output = tmp_path / "results"
    result = await run_evaluation(harness, output, repetitions=2)
    assert result["status"] == "failed" and result["error_code"] == "initial_snapshot_failed"
    assert result["total"] == 6 and result["observed_runs"] == 0
    assert result["status_counts"] == {"not_run": 6}
    assert result == json.loads((output / "report.json").read_text())
    assert harness.entries == 0


@pytest.mark.asyncio
async def test_invalid_repetitions_cannot_create_output_or_start_a_browser(harness, tmp_path):
    output = tmp_path / "never-created"
    with pytest.raises(ValueError, match="repetitions"):
        await run_evaluation(harness, output, repetitions=11)
    assert not output.exists() and harness.entries == 0


@pytest.mark.parametrize("invalid", [0, 11, True, 2.5, "2"])
def test_repetitions_validate_before_work(invalid):
    with pytest.raises(ValueError, match="repetitions"):
        validate_evaluation_config(EvaluationSuite.model_validate(suite_payload()),
                                   repetitions=invalid)


@pytest.mark.parametrize("invalid", [-1, 2**32, False, 1.5, "3"])
def test_seed_has_a_bounded_integer_contract(invalid):
    with pytest.raises(ValueError, match="seed"):
        validate_evaluation_config(
            EvaluationSuite.model_validate(suite_payload()), order_seed=invalid,
        )


@pytest.mark.parametrize(
    "change", ["version", "missing_id", "dataset", "contract", "tags", "extra"],
)
def test_suite_rejects_unknown_or_ambiguous_metadata(change):
    payload = suite_payload()
    if change == "version":
        payload["schema_version"] = 3
    elif change == "missing_id":
        payload.pop("suite_id")
    elif change == "dataset":
        payload["dataset_id"] = "future-dataset"
    elif change == "contract":
        payload["cases"][0]["acceptance_contract"] = "browserops.customer_lookup.v999"
    elif change == "tags":
        payload["cases"][0]["tags"] = ["duplicate", "duplicate"]
    else:
        payload["cases"][0]["expected_answers"] = []
    with pytest.raises(ValueError):
        EvaluationSuite.model_validate(payload)


def test_v1_suite_still_loads_with_original_task_shape():
    suite = evaluation.load_suite(Path("evals/opsbench/tasks.readonly.v1.json"))
    assert suite.schema_version == 1 and suite.dataset_id == "crm-baseline-v1"
    assert len(suite.cases) == 12
    assert all(set(case.task.model_dump()) == {"task_id", "instruction", "goal"}
               for case in suite.cases)


@pytest.mark.parametrize("version", [True, False, 1.0, 2.0, "2"])
def test_schema_version_rejects_boolean_and_coerced_numeric_lookalikes(version):
    payload = suite_payload()
    payload["schema_version"] = version
    with pytest.raises(ValueError, match="integer"):
        EvaluationSuite.model_validate(payload)


def test_distribution_and_unknown_accounting_use_every_available_attempt():
    result = distribution([8, None, 1, 3, 2, 5, 4, 7, 6, 9, 10])
    assert result == {
        "samples": 10, "missing": 1, "sum": 55, "min": 1, "max": 10,
        "median": 5.5, "p50": 5, "p95": 10, "p99": 10,
        "percentile_method": "nearest_rank",
    }
    assert distribution([None])["p50"] is None
    records = [
        {"status": "verified", "model_calls": 2, "usage_complete": True,
         "input_tokens": 5, "output_tokens": 7, "cost_usd": 0.1,
         "elapsed_seconds": 1, "answer_sha256": "a"},
        {"status": "provider_error", "error_code": "failed", "model_calls": 1,
         "usage_complete": False, "input_tokens": None, "output_tokens": None,
         "cost_usd": None, "elapsed_seconds": 9, "answer_sha256": None},
    ]
    summary = summarize(records)
    assert summary["success_rate"] == 0.5 and summary["agent_seconds"]["p95"] == 9
    assert summary["total_model_calls"] == 3
    assert summary["input_tokens"] is summary["cost_usd"] is None
    assert task_summary(records)["answer_consistent"] is None
    assert task_summary(records)["stable_verified"] is False


def test_answer_fingerprint_ignores_row_order_but_retains_duplicates_and_date():
    first = {"rows": [{"id": "a"}, {"id": "b"}], "as_of": None}
    reordered = {"rows": [{"id": "b"}, {"id": "a"}], "as_of": None}
    duplicate = {"rows": [{"id": "a"}, {"id": "a"}, {"id": "b"}], "as_of": None}
    dated = {**first, "as_of": "2026-11-30"}
    assert evaluation._answer_fingerprint(first) == evaluation._answer_fingerprint(reordered)
    assert evaluation._answer_fingerprint(first) != evaluation._answer_fingerprint(duplicate)
    assert evaluation._answer_fingerprint(first) != evaluation._answer_fingerprint(dated)


def test_extreme_numeric_measurements_remain_json_safe_and_unknown_when_invalid():
    timing = distribution([10**1000, 1e308, 1e308, float("inf"), float("nan"), True])
    assert timing["samples"] == 2 and timing["missing"] == 4
    assert timing["sum"] is None
    assert timing["median"] == timing["p50"] == timing["p95"] == 1e308
    json.dumps(timing, allow_nan=False)
    records = [
        {"status": "provider_error", "model_calls": 1, "usage_complete": True,
         "input_tokens": 10**1000, "output_tokens": 1, "cost_usd": 1e308},
        {"status": "provider_error", "model_calls": 1, "usage_complete": True,
         "input_tokens": 1, "output_tokens": 1, "cost_usd": 1e308},
    ]
    result = summarize(records)
    assert result["input_tokens"] is result["cost_usd"] is None
    assert result["output_tokens"] == 2 and result["total_model_calls"] == 2
    assert result["usage_complete"] is False
    json.dumps(result, allow_nan=False)
