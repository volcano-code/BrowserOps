"""Benchmark acceptance, report provenance and failure checkpoints without browsers."""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import math
from contextlib import asynccontextmanager
from dataclasses import FrozenInstanceError
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest

from browserops_agent.benchmarks import runner
from browserops_agent.benchmarks.common import BenchmarkFailure
from browserops_agent.benchmarks.metrics import summarize_batch
from browserops_agent.benchmarks.runner import BenchmarkConfig, benchmark_task, render_markdown
from browserops_browser.sandbox import BrowserIsolationUnavailable


def test_config_preserves_requested_level_order_and_is_immutable() -> None:
    config = BenchmarkConfig(concurrency=(4, 1, 2), samples_per_level=4)
    assert config.concurrency == (4, 1, 2)
    with pytest.raises(FrozenInstanceError):
        config.samples_per_level = 100  # pyright: ignore[reportAttributeAccessIssue]


@pytest.mark.parametrize(
    "changes",
    [
        {"concurrency": ()},
        {"concurrency": [1]},
        {"concurrency": (1, 1)},
        {"concurrency": (0,)},
        {"concurrency": (9,)},
        {"concurrency": (True,)},
        {"concurrency": (1.0,)},
        {"concurrency": ("1",)},
        {"concurrency": ([1],)},
        {"samples_per_level": 3},
        {"samples_per_level": 501},
        {"samples_per_level": True},
        {"samples_per_level": 4.0},
        {"warmup_per_worker": 0},
        {"warmup_per_worker": 11},
        {"warmup_per_worker": True},
        {"fault_repetitions": 0},
        {"fault_repetitions": 11},
        {"fault_repetitions": True},
        {"poll_seconds": math.nan},
        {"poll_seconds": math.inf},
        {"poll_seconds": True},
        {"poll_seconds": "0.1"},
        {"poll_seconds": 0.001},
        {"poll_seconds": 2},
        {"batch_timeout_seconds": 9},
        {"batch_timeout_seconds": 3601},
        {"total_timeout_seconds": 29},
        {"total_timeout_seconds": 7201},
    ],
)
def test_config_rejects_unbounded_ambiguous_or_undersampled_work(changes: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        BenchmarkConfig(**changes)


def test_config_accepts_documented_resource_bounds() -> None:
    BenchmarkConfig(
        concurrency=(1,),
        samples_per_level=1,
        warmup_per_worker=1,
        fault_repetitions=1,
        poll_seconds=0.005,
        batch_timeout_seconds=10,
        total_timeout_seconds=30,
    )
    BenchmarkConfig(
        concurrency=(8,),
        samples_per_level=500,
        warmup_per_worker=10,
        fault_repetitions=10,
        poll_seconds=1,
        batch_timeout_seconds=3600,
        total_timeout_seconds=7200,
    )


def test_task_mix_repeats_the_same_goals_without_expected_answer_rows() -> None:
    tasks = [benchmark_task(index, f"MEASURED-{index}") for index in range(9)]
    goals = [task.goal.model_dump(mode="json") for task in tasks]
    assert [task.task_id for task in tasks] == [f"MEASURED-{index}" for index in range(9)]
    assert [goal["kind"] for goal in goals[:3]] == [
        "customer_lookup",
        "customer_segment",
        "ticket_lookup",
    ]
    assert goals[:3] == goals[3:6] == goals[6:9]
    assert goals[0]["customer_id"] == goals[2]["customer_id"] == "CUST-0005"
    assert goals[1]["priority"] == "high" and goals[1]["inactive_days"] == 14
    assert goals[2]["status"] == "open"
    for task in tasks:
        data = task.model_dump(mode="json")
        assert set(data) == {"task_id", "instruction", "goal"}
        assert not {"rows", "answer", "expected_answer"}.intersection(data["goal"])


def _events(status: str = "verified") -> list[dict[str, Any]]:
    return [
        {"kind": "queued", "attempt_count": 0, "created_at": 1_800_000_000.125},
        {"kind": "claimed", "attempt_count": 1, "created_at": 1_800_000_000.375},
        {"kind": status, "attempt_count": 1, "created_at": 1_800_000_000.875},
    ]


@pytest.mark.parametrize("status", ["verified", "failed", "cancelled", "completed_unverified"])
def test_event_durations_preserve_fractional_clocks_for_all_terminal_outcomes(status: str) -> None:
    events = _events(status)
    original = copy.deepcopy(events)
    assert runner._duration_fields(events, status) == {
        "queue_wait_seconds": 0.25,
        "active_seconds": 0.5,
        "end_to_end_seconds": 0.75,
    }
    assert events == original


@pytest.mark.parametrize("missing", range(3))
def test_load_measurement_rejects_missing_lifecycle_events(missing: int) -> None:
    events = _events()
    events.pop(missing)
    with pytest.raises(BenchmarkFailure, match="load_event_sequence_invalid"):
        runner._duration_fields(events, "verified")


@pytest.mark.parametrize("duplicate", range(3))
def test_load_measurement_rejects_duplicate_lifecycle_events(duplicate: int) -> None:
    events = _events()
    events.append(dict(events[duplicate]))
    with pytest.raises(BenchmarkFailure, match="load_event_sequence_invalid"):
        runner._duration_fields(events, "verified")


@pytest.mark.parametrize(("event_index", "attempt"), [(0, 1), (1, 2), (2, 2)])
def test_load_measurement_never_labels_another_attempt_as_first_attempt(
    event_index: int, attempt: int
) -> None:
    events = _events()
    events[event_index]["attempt_count"] = attempt
    with pytest.raises(BenchmarkFailure, match="load_event_sequence_invalid"):
        runner._duration_fields(events, "verified")


@pytest.mark.parametrize("kind", ["lease_expired", "requeued"])
def test_load_measurement_rejects_recovery_markers_even_if_claim_count_looks_valid(
    kind: str,
) -> None:
    events = _events()
    events.insert(2, {"kind": kind, "attempt_count": 1, "created_at": 1_800_000_000.5})
    with pytest.raises(BenchmarkFailure, match="load_event_sequence_invalid"):
        runner._duration_fields(events, "verified")


def test_load_measurement_requires_matching_terminal_status_and_complete_event_schema() -> None:
    with pytest.raises(BenchmarkFailure, match="load_event_sequence_invalid"):
        runner._duration_fields(_events("failed"), "verified")
    malformed = _events()
    del malformed[1]["created_at"]
    with pytest.raises(BenchmarkFailure, match="load_event_sequence_invalid"):
        runner._duration_fields(malformed, "verified")


@pytest.mark.parametrize("timestamp", [1.0, math.nan, math.inf, "2026-12-04 00:00:00", True])
def test_event_clock_rollback_or_row_timestamp_text_is_not_a_valid_measurement(
    timestamp: object,
) -> None:
    events = _events()
    events[1]["created_at"] = timestamp
    with pytest.raises((BenchmarkFailure, ValueError)):
        runner._duration_fields(events, "verified")


def _sample(
    run_id: str, phase: str, *, status: str = "verified", duration: float | None = 2.0
) -> dict[str, Any]:
    return {
        "run_id": run_id,
        "task_kind": "customer_lookup",
        "phase": phase,
        "status": status,
        "error_code": "synthetic_read_failure" if status == "failed" else None,
        "attempt_count": 1,
        "result_verified": status == "verified",
        "measurement_valid": duration is not None,
        "queue_wait_seconds": 0.25 if duration is not None else None,
        "active_seconds": duration - 0.25 if duration is not None else None,
        "end_to_end_seconds": duration,
        "observed_seconds": duration + 0.1 if duration is not None else None,
    }


def _batch_data(samples: list[dict[str, Any]], *, makespan: float = 10) -> dict[str, Any]:
    summary = summarize_batch(samples, makespan_seconds=makespan)
    return {"passed": summary["all_verified"], "summary": summary, "samples": samples}


def _level(level: int, *, passed: bool = True, warmup_failed: bool = False) -> dict[str, Any]:
    warmup = _batch_data(
        [
            _sample(
                f"RUN-C{level}-WARMUP-{index}",
                "warmup",
                status="failed" if warmup_failed and index == 0 else "verified",
            )
            for index in range(level)
        ]
    )
    measured = (
        None
        if warmup_failed
        else _batch_data(
            [
                _sample(
                    f"RUN-C{level}-MEASURED-{index}",
                    "measured",
                    status="failed" if not passed and index == 0 else "verified",
                )
                for index in range(2)
            ]
        )
    )
    return {
        "concurrency": level,
        "passed": passed and not warmup_failed,
        "warmup": warmup,
        "measured": measured,
    }


def test_markdown_uses_measured_population_and_keeps_failures_and_unknown_timings_visible() -> None:
    measured = _batch_data(
        [
            _sample("SUCCESS", "measured", duration=2),
            _sample("FAILURE", "measured", status="failed", duration=8),
        ]
    )
    unknown = _batch_data([_sample("UNKNOWN", "measured", status="failed", duration=None)])
    report = {
        "status": "failed",
        "environment": {"git_commit": "abc123"},
        "load_levels": [
            {
                "concurrency": 1,
                "warmup": _batch_data([_sample("WARMUP", "warmup", duration=99)], makespan=100),
                "measured": measured,
            },
            {"concurrency": 2, "measured": None},
            {"concurrency": 3, "measured": unknown},
        ],
        "faults": [
            {
                "kind": "supervisor_crash",
                "repetition": 1,
                "passed": False,
                "measurements_seconds": {"recovery_seconds": 1.25},
                "capability_probe": {
                    "path": "/api/workspace",
                    "before_fault_http_status": 200,
                    "after_original_lease_ended": {
                        "http_status": 401,
                        "record": {"remaining_ttl_seconds": 115.0},
                    },
                },
                "error_code": "synthetic_recovery_failure",
            }
        ],
    }
    markdown = render_markdown(report)
    assert "| 1 | 2 | 1 | 2.0000 | 8.0000 | 8.0000 | 0.1000 |" in markdown
    assert "| 2 | — | warmup failed | — | — | — | — |" in markdown
    assert "| 3 | 1 | 0 | — | — | — | 0.0000 |" in markdown
    assert "99.0000" not in markdown
    for explanation in (
        "nearest rank",
        "20 samples",
        "100 samples",
        "production SLA",
        "HTTP QPS",
        "TTL expiry",
        "before fault: HTTP 200 on /api/workspace",
        "after_original_lease_ended: HTTP 401",
        "row remaining TTL: 115.0000 seconds",
        "Residual credential rows",
        "later issuance prunes expired rows",
        "does not instantly end the lease",
        "synthetic_recovery_failure",
        "1.2500 seconds",
        "No identity/business databases",
        "abc123",
    ):
        assert explanation in markdown


@pytest.fixture
def controlled_runtime(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    def forbidden_browser(*_args, **_kwargs):
        pytest.fail("controller unit tests must never launch Chromium or a real workspace")

    dependency = SimpleNamespace(
        manifest=Mock(return_value={"git_commit": "controlled-commit", "git_dirty": False}),
        preflight=AsyncMock(return_value={"boundary": "controlled-test-boundary"}),
        load=AsyncMock(),
        fault=AsyncMock(),
    )
    monkeypatch.setattr(runner, "environment_manifest", dependency.manifest)
    monkeypatch.setattr(runner, "_preflight", dependency.preflight)
    monkeypatch.setattr(runner, "_load_level", dependency.load)
    monkeypatch.setattr(runner, "run_fault_probe", dependency.fault)
    monkeypatch.setattr(runner, "BenchmarkWorkspace", forbidden_browser)
    monkeypatch.setattr(runner, "async_playwright", forbidden_browser)
    return dependency


def _read_report(output: Path) -> dict[str, Any]:
    return json.loads((output / "report.json").read_text(encoding="utf-8"))


def _read_samples(output: Path) -> list[dict[str, Any]]:
    return [
        json.loads(line)
        for line in (output / "samples.jsonl").read_text(encoding="utf-8").splitlines()
    ]


def _config(*, repetitions: int = 1) -> BenchmarkConfig:
    return BenchmarkConfig(concurrency=(1, 2), samples_per_level=2, fault_repetitions=repetitions)


async def test_preflight_failure_preserves_report_and_never_falls_back_to_workers(
    tmp_path: Path, controlled_runtime: SimpleNamespace
) -> None:
    output = tmp_path / "preflight-failed"

    async def unavailable(path: Path) -> None:
        initial = _read_report(path)
        assert initial["schema_version"] == 2
        assert initial["capability_authorization"] == "live_attempt_lease"
        assert initial["status"] == "running" and initial["load_levels"] == []
        assert initial["provider"] == "fixture" and initial["paid_model_calls"] == 0
        raise BrowserIsolationUnavailable("unsupported_kernel_boundary")

    controlled_runtime.preflight.side_effect = unavailable
    report = await runner.run_benchmark(output, _config())
    assert report["status"] == "failed"
    assert report["error_code"] == "browser_isolation_unavailable"
    assert report["reason"] == "unsupported_kernel_boundary"
    assert "finished_at" in report
    assert _read_report(output) == json.loads(json.dumps(report))
    assert _read_samples(output) == []
    assert "**failed**" in (output / "report.md").read_text(encoding="utf-8")
    controlled_runtime.load.assert_not_awaited()
    controlled_runtime.fault.assert_not_awaited()


@pytest.mark.parametrize("error_type", [KeyError, TypeError, OSError])
async def test_unexpected_controller_error_becomes_failed_report_without_exception_text(
    tmp_path: Path, controlled_runtime: SimpleNamespace, error_type: type[Exception]
) -> None:
    output = tmp_path / "unexpected-error"
    private_message = "private-token-and-host-path-canary"
    controlled_runtime.preflight.side_effect = error_type(private_message)
    report = await runner.run_benchmark(output, _config())
    assert report["status"] == "failed"
    assert report["error_code"] == "benchmark_execution_failed"
    assert report["error_type"] == error_type.__name__
    for path in output.iterdir():
        assert private_message not in path.read_text(encoding="utf-8")
    controlled_runtime.load.assert_not_awaited()
    controlled_runtime.fault.assert_not_awaited()


async def test_deadline_failure_is_reported_without_starting_subsequent_work(
    tmp_path: Path, controlled_runtime: SimpleNamespace
) -> None:
    output = tmp_path / "deadline"
    controlled_runtime.preflight.side_effect = TimeoutError
    report = await runner.run_benchmark(output, _config())
    assert report["status"] == "failed"
    assert _read_report(output)["error_code"] == "benchmark_deadline_exceeded"
    controlled_runtime.load.assert_not_awaited()
    controlled_runtime.fault.assert_not_awaited()


@pytest.mark.parametrize("existing_kind", ["empty_directory", "populated_directory", "file"])
async def test_existing_output_is_never_overwritten_even_before_preflight(
    tmp_path: Path, controlled_runtime: SimpleNamespace, existing_kind: str
) -> None:
    output = tmp_path / "existing"
    if existing_kind == "file":
        output.write_bytes(b"existing-precious-bytes")
    else:
        output.mkdir()
        if existing_kind == "populated_directory":
            (output / "report.json").write_bytes(b"existing-precious-bytes")
    before = {str(path): path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}
    with pytest.raises(FileExistsError):
        await runner.run_benchmark(output, _config())
    after = {str(path): path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}
    assert after == before
    controlled_runtime.manifest.assert_not_called()
    controlled_runtime.preflight.assert_not_awaited()
    controlled_runtime.load.assert_not_awaited()
    controlled_runtime.fault.assert_not_awaited()


async def test_warmup_failure_keeps_its_samples_and_skips_measurement_and_faults(
    tmp_path: Path, controlled_runtime: SimpleNamespace
) -> None:
    output = tmp_path / "warmup-failed"
    controlled_runtime.load.return_value = _level(1, warmup_failed=True)
    report = await runner.run_benchmark(output, _config())
    assert report["status"] == "failed" and report["error_code"] == "load_acceptance_failed"
    assert len(report["load_levels"]) == 1
    assert report["load_levels"][0]["measured"] is None
    samples = _read_samples(output)
    assert len(samples) == 1 and samples[0]["phase"] == "warmup"
    assert samples[0]["status"] == "failed"
    assert controlled_runtime.load.await_count == 1
    controlled_runtime.fault.assert_not_awaited()


async def test_failed_load_keeps_previous_level_and_failed_samples_in_partial_report(
    tmp_path: Path, controlled_runtime: SimpleNamespace
) -> None:
    output = tmp_path / "partial-load"
    controlled_runtime.load.side_effect = [_level(1), _level(2, passed=False)]
    report = await runner.run_benchmark(output, _config())
    assert report["status"] == "failed" and report["error_code"] == "load_acceptance_failed"
    persisted = _read_report(output)
    assert [level["concurrency"] for level in persisted["load_levels"]] == [1, 2]
    assert [level["passed"] for level in persisted["load_levels"]] == [True, False]
    samples = _read_samples(output)
    assert len(samples) == 7
    assert {(sample["concurrency"], sample["phase"]) for sample in samples} == {
        (1, "warmup"),
        (1, "measured"),
        (2, "warmup"),
        (2, "measured"),
    }
    failures = [sample for sample in samples if sample["status"] == "failed"]
    assert len(failures) == 1 and failures[0]["concurrency"] == 2
    assert failures[0]["error_code"] == "synthetic_read_failure"
    controlled_runtime.fault.assert_not_awaited()


async def test_failed_fault_keeps_load_results_and_stops_following_probes(
    tmp_path: Path, controlled_runtime: SimpleNamespace
) -> None:
    output = tmp_path / "fault-failed"
    controlled_runtime.load.side_effect = [_level(1), _level(2)]
    controlled_runtime.fault.return_value = {
        "kind": "cancellation",
        "repetition": 1,
        "passed": False,
        "error_code": "synthetic_cleanup_failure",
        "measurements_seconds": {},
    }
    report = await runner.run_benchmark(output, _config(repetitions=2))
    assert report["status"] == "failed" and report["error_code"] == "fault_acceptance_failed"
    assert len(report["load_levels"]) == 2 and len(report["faults"]) == 1
    assert _read_report(output)["faults"][0]["error_code"] == "synthetic_cleanup_failure"
    assert controlled_runtime.fault.await_count == 1


async def test_success_requires_all_levels_and_fault_repetitions_with_durable_checkpoints(
    tmp_path: Path, controlled_runtime: SimpleNamespace
) -> None:
    output = tmp_path / "passed"
    observed_faults: list[tuple[str, int]] = []

    async def measured(level: int, _config: BenchmarkConfig, path: Path) -> dict[str, Any]:
        checkpoint = _read_report(path)
        assert checkpoint["status"] == "running"
        assert [item["concurrency"] for item in checkpoint["load_levels"]] == list(range(1, level))
        return _level(level)

    async def fault(kind: str, *, repetition: int, output: Path, **_kwargs) -> dict[str, Any]:
        checkpoint = _read_report(output)
        assert len(checkpoint["load_levels"]) == 2
        assert len(checkpoint["faults"]) == len(observed_faults)
        observed_faults.append((kind, repetition))
        return {"kind": kind, "repetition": repetition, "passed": True, "measurements_seconds": {}}

    controlled_runtime.load.side_effect = measured
    controlled_runtime.fault.side_effect = fault
    report = await runner.run_benchmark(output, _config(repetitions=2))
    assert report["status"] == "passed" and "error_code" not in report
    assert observed_faults == [
        ("cancellation", 1),
        ("supervisor_crash", 1),
        ("cancellation", 2),
        ("supervisor_crash", 2),
    ]
    assert _read_report(output) == json.loads(json.dumps(report))
    assert len(_read_samples(output)) == 7
    assert report["queue_clock"] == "fractional_sqlite_event_wall_clock"
    assert report["controller_clock"] == "monotonic"
    assert report["provider"] == "fixture" and report["paid_model_calls"] == 0
    assert report["environment"]["git_commit"] == "controlled-commit"


async def test_cancellation_propagates_after_persisting_an_interrupted_partial_report(
    tmp_path: Path, controlled_runtime: SimpleNamespace
) -> None:
    output = tmp_path / "interrupted"
    controlled_runtime.load.side_effect = [_level(1), asyncio.CancelledError()]
    with pytest.raises(asyncio.CancelledError):
        await runner.run_benchmark(output, _config())
    report = _read_report(output)
    assert report["status"] == "interrupted"
    assert report["error_code"] == "benchmark_interrupted"
    assert "finished_at" in report and len(report["load_levels"]) == 1
    assert len(_read_samples(output)) == 3
    controlled_runtime.fault.assert_not_awaited()


@pytest.mark.parametrize("entrypoint", ["benchmark", "kernel"])
async def test_preflight_checks_and_hashes_the_resolved_headless_binary(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, entrypoint: str
) -> None:
    from browserops_browser import preflight as check_browser_isolation

    selected = tmp_path / "chrome-headless-shell"
    selected.write_bytes(b"exact selected browser bytes")
    regular = tmp_path / "regular-chromium"
    regular.write_bytes(b"different browser bytes")
    checked = []

    @asynccontextmanager
    async def playwright():
        yield SimpleNamespace(chromium=SimpleNamespace(executable_path=str(regular)))

    def resolve(default_path, *, explicit_path=None):
        assert default_path == str(regular)
        assert explicit_path is None
        return str(selected)

    class Launch:
        evidence = {"prepared": True}

        def __init__(self, executable, **_kwargs):
            checked.append(executable)

        def prepare(self):
            return self

        def close(self):
            return None

        def __enter__(self):
            return self.prepare()

        def __exit__(self, *_args):
            self.close()

    target = runner if entrypoint == "benchmark" else check_browser_isolation
    monkeypatch.delenv("BROWSEROPS_CHROMIUM_EXECUTABLE", raising=False)
    monkeypatch.setattr(target, "async_playwright", playwright)
    monkeypatch.setattr(target, "resolve_chromium_executable", resolve)
    monkeypatch.setattr(target, "BubblewrapBrowserLaunch", Launch)
    if entrypoint == "benchmark":
        report = await runner._preflight(tmp_path / "output")
        assert report["browser_binary_sha256"] == hashlib.sha256(selected.read_bytes()).hexdigest()
        assert report["browser_selection"] == "playwright_headless_shell"
    else:
        output = tmp_path / "preflight.json"
        assert await check_browser_isolation.check(output) == 0
        report = json.loads(output.read_text())
    assert checked == [str(selected)]
    assert report["browser_binary_name"] == selected.name
