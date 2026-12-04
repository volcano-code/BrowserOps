"""Measurement invariants, including small samples and censored/failed work."""

from __future__ import annotations

import json
import math

import pytest

from browserops_agent.benchmarks.metrics import (
    queue_durations,
    summarize_batch,
    summarize_durations,
)


def sample(status: str = "verified", *, verified: bool | None = None, **changes):
    record = {
        "status": status,
        "result_verified": status == "verified" if verified is None else verified,
        "queue_wait_seconds": 0.25,
        "active_seconds": 1.5,
        "end_to_end_seconds": 1.75,
        "observed_seconds": 2.0,
    }
    record.update(changes)
    return record


def test_nearest_rank_is_not_an_interpolated_median_and_keeps_source_samples() -> None:
    values = [4.0, 1.0, 2.0, 3.0]
    report = summarize_durations(values)
    assert values == [4.0, 1.0, 2.0, 3.0]
    assert report["count"] == 4
    assert report["min_seconds"] == 1.0 and report["max_seconds"] == 4.0
    assert report["mean_seconds"] == 2.5
    assert report["p50_seconds"] == 2.0
    assert report["p95_seconds"] == report["p99_seconds"] == 4.0
    assert report["quantile_method"] == "nearest_rank"
    assert "p95_rank_is_sample_maximum" in report["caveats"]
    assert "p99_rank_is_sample_maximum" in report["caveats"]


def test_rank_quantiles_for_one_hundred_samples_have_no_false_confidence_claim() -> None:
    report = summarize_durations(range(1, 101))
    assert report["p50_seconds"] == 50.0
    assert report["p95_seconds"] == 95.0
    assert report["p99_seconds"] == 99.0
    assert report["mean_seconds"] == 50.5
    assert report["tail_resolution"]["p99"] == {
        "minimum_count_for_nonmaximum_rank": 100,
        "low_resolution": False,
        "observations_above_rank": 1,
    }
    assert report["caveats"] == ["empirical_quantiles_are_not_population_tail_guarantees"]


@pytest.mark.parametrize(
    ("count", "percentile", "value", "low_resolution"),
    [(19, "p95", 19, True), (20, "p95", 19, False), (99, "p99", 99, True), (100, "p99", 99, False)],
)
def test_tail_resolution_thresholds_are_reported(count, percentile, value, low_resolution) -> None:
    report = summarize_durations(range(1, count + 1))
    assert report[f"{percentile}_seconds"] == value
    assert report["tail_resolution"][percentile]["low_resolution"] is low_resolution


def test_zero_duration_and_finite_large_mean_are_representable_json() -> None:
    assert summarize_durations([0.0])["p99_seconds"] == 0.0
    large = summarize_durations([1e308, 1e308])
    assert large["mean_seconds"] == 1e308
    json.dumps(large, allow_nan=False)


@pytest.mark.parametrize(
    "values", [[], [True], [False], [-0.1], [math.nan], [math.inf], [-math.inf], ["0.1"], [10**400]]
)
def test_invalid_duration_samples_are_rejected(values) -> None:
    with pytest.raises(ValueError):
        summarize_durations(values)


def test_fractional_queue_events_keep_subsecond_timing_and_do_not_mutate_the_clock() -> None:
    result = queue_durations(1_800_000_000.125, 1_800_000_000.375, 1_800_000_000.625)
    assert result == {
        "queue_wait_seconds": 0.25,
        "active_seconds": 0.25,
        "end_to_end_seconds": 0.5,
    }
    assert queue_durations(1.0, 1.0, 1.0) == {
        "queue_wait_seconds": 0.0,
        "active_seconds": 0.0,
        "end_to_end_seconds": 0.0,
    }


@pytest.mark.parametrize(
    "timestamps",
    [
        (2, 1, 3),
        (1, 3, 2),
        (-1, 1, 2),
        (1, math.nan, 2),
        (1, 2, math.inf),
        (True, 1, 2),
        ("2026-12-04 12:00:00", 1, 2),
    ],
)
def test_queue_clock_rollback_or_wrong_clock_representation_is_never_clamped(timestamps) -> None:
    with pytest.raises(ValueError):
        queue_durations(*timestamps)


def test_batch_counts_failed_unverified_and_unfinished_work_in_full_makespan() -> None:
    records = [
        sample(),
        sample(),
        sample(verified=False),
        sample("failed", active_seconds=19.75, end_to_end_seconds=20, observed_seconds=20.5),
        sample("cancelled"),
        sample("completed_unverified"),
        sample("running", active_seconds=None, end_to_end_seconds=None, observed_seconds=40),
        sample(
            "queued",
            queue_wait_seconds=None,
            active_seconds=None,
            end_to_end_seconds=None,
            observed_seconds=40,
        ),
    ]
    report = summarize_batch(records, makespan_seconds=40)
    assert report["attempted"] == 8
    assert report["terminal"] == 6 and report["incomplete"] == 2
    assert report["independently_verified"] == 2
    assert report["failed"] == report["cancelled"] == report["verification_failures"] == 1
    assert report["unverified"] == 2 and report["unsuccessful"] == 6
    assert report["verified_fraction"] == 0.25
    assert report["all_verified"] is False
    assert report["verified_throughput_per_second"] == 0.05
    assert report["terminal_throughput_per_second"] == 0.15
    assert report["status_counts"]["verified"] == 3
    assert report["timing_population"] == "all_available_samples_including_failures"
    durations = report["timings"]["end_to_end_seconds"]
    assert durations["available_count"] == 6 and durations["missing_count"] == 2
    assert durations["summary"]["p95_seconds"] == 20.0  # Failed work remains visible.
    assert report["timings"]["observed_seconds"]["available_count"] == 8
    assert report["timings"]["observed_seconds"]["clock"] == "controller_monotonic"
    assert durations["clock"] == "sqlite_event_wall"
    json.dumps(report, allow_nan=False)


def test_all_missing_durations_remain_unknown_without_dropping_the_failure() -> None:
    record = sample(
        "failed",
        queue_wait_seconds=None,
        active_seconds=None,
        end_to_end_seconds=None,
        observed_seconds=None,
    )
    report = summarize_batch([record], makespan_seconds=5)
    assert report["attempted"] == report["failed"] == report["unsuccessful"] == 1
    assert report["verified_throughput_per_second"] == 0
    assert report["terminal_throughput_per_second"] == 0.2
    for measured in report["timings"].values():
        assert measured["summary"] is None
        assert measured["available_count"] == 0 and measured["missing_count"] == 1


@pytest.mark.parametrize("makespan", [0, -1, True, math.inf, math.nan, "2"])
def test_batch_requires_positive_finite_monotonic_makespan(makespan) -> None:
    with pytest.raises(ValueError):
        summarize_batch([sample()], makespan_seconds=makespan)


def test_batch_rejects_missing_or_inconsistent_population_information() -> None:
    with pytest.raises(ValueError, match="at least one"):
        summarize_batch([], makespan_seconds=5)
    for record in [sample("unknown"), sample(result_verified=1), sample("failed", verified=True)]:
        with pytest.raises(ValueError):
            summarize_batch([record], makespan_seconds=5)
    missing = sample()
    missing.pop("observed_seconds")
    with pytest.raises(ValueError, match="observed_seconds"):
        summarize_batch([missing], makespan_seconds=5)


@pytest.mark.parametrize(
    "changes",
    [
        {"active_seconds": math.nan},
        {"queue_wait_seconds": -1},
        {"observed_seconds": True},
        {"active_seconds": 4},
        {"observed_seconds": 6},
    ],
)
def test_batch_rejects_invalid_phase_or_observation_timings(changes) -> None:
    with pytest.raises(ValueError):
        summarize_batch([sample(**changes)], makespan_seconds=5)


@pytest.mark.parametrize("status", ["queued", "running"])
def test_unfinished_work_cannot_be_misreported_as_completed_latency(status) -> None:
    with pytest.raises(ValueError, match="unfinished"):
        summarize_batch([sample(status)], makespan_seconds=5)


def test_finite_but_impossible_makespan_cannot_emit_infinite_throughput() -> None:
    record = sample(
        queue_wait_seconds=0, active_seconds=0, end_to_end_seconds=0, observed_seconds=0
    )
    with pytest.raises(ValueError, match="nonfinite throughput"):
        summarize_batch([record], makespan_seconds=5e-324)
