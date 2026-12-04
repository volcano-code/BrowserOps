"""Descriptive runtime measurements with explicit clocks and sample populations.

Queue durations use fractional REAL timestamps from ``agent_run_events``. The
queue row's timestamp strings have insufficient resolution for this benchmark.
Batch makespan and observation durations use the controller's monotonic clock;
they are never subtracted from SQLite wall-clock timestamps.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

_STATUSES = frozenset(
    {"queued", "running", "verified", "completed_unverified", "failed", "cancelled"}
)
_INCOMPLETE = frozenset({"queued", "running"})
_TIMING_FIELDS = ("queue_wait_seconds", "active_seconds", "end_to_end_seconds", "observed_seconds")


def _seconds(value: object, name: str, *, positive: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a finite number of seconds")
    try:
        result = float(value)
    except OverflowError:
        raise ValueError(f"{name} must be finite") from None
    if not math.isfinite(result) or result < 0 or positive and result == 0:
        raise ValueError(f"{name} must be finite and {'positive' if positive else 'nonnegative'}")
    return result


def queue_durations(created_at: float, started_at: float, finished_at: float) -> dict[str, float]:
    """Measure one attempt from ordered fractional SQLite event timestamps.

    Pass the original ``queued``, matching ``claimed``, and matching terminal
    event timestamps, not the similarly named strings on the queue row. For a
    recovered task, callers must distinguish first-queue wait, final-attempt time,
    and total recovery time instead of relabeling one triple as a single attempt.
    Clock rollback is an invalid measurement; it is never clamped to zero.
    """
    created = _seconds(created_at, "created_at")
    started = _seconds(started_at, "started_at")
    finished = _seconds(finished_at, "finished_at")
    if not created <= started <= finished:
        raise ValueError("queue event timestamps must be ordered within one attempt")
    return {
        "queue_wait_seconds": started - created,
        "active_seconds": finished - started,
        "end_to_end_seconds": finished - created,
    }


def summarize_durations(values: Iterable[float]) -> dict[str, Any]:
    """Return empirical nearest-rank quantiles without interpolation or rounding.

    The rank is ceil(percentile * n / 100), using integer arithmetic. For fewer
    than 20/100 samples the p95/p99 rank is the sample maximum. Meeting those
    counts only resolves one sample above that rank; it is not a confidence bound
    or evidence that the population tail is estimated accurately.
    """
    ordered = sorted(_seconds(value, "duration") for value in values)
    count = len(ordered)
    if not count:
        raise ValueError("at least one duration is required")
    caveats = ["empirical_quantiles_are_not_population_tail_guarantees"]
    resolution: dict[str, dict[str, int | bool]] = {}
    quantiles: dict[str, float] = {}
    for percentile, minimum in ((50, 2), (95, 20), (99, 100)):
        rank = (count * percentile + 99) // 100
        quantiles[f"p{percentile}_seconds"] = ordered[rank - 1]
        if percentile != 50:
            resolution[f"p{percentile}"] = {
                "minimum_count_for_nonmaximum_rank": minimum,
                "low_resolution": count < minimum,
                "observations_above_rank": count - rank,
            }
            if count < minimum:
                caveats.append(f"p{percentile}_rank_is_sample_maximum")
    return {
        "count": count,
        "min_seconds": ordered[0],
        "max_seconds": ordered[-1],
        # Dividing first avoids overflowing the sum of finite large durations.
        "mean_seconds": math.fsum(value / count for value in ordered),
        **quantiles,
        "quantile_method": "nearest_rank",
        "tail_resolution": resolution,
        "caveats": caveats,
    }


def summarize_batch(
    samples: Sequence[Mapping[str, object]], *, makespan_seconds: float
) -> dict[str, Any]:
    """Summarize all submitted samples, including failed and unfinished tasks.

    The caller excludes warmups before calling and measures the complete batch
    makespan using one monotonic clock. No makespan is reconstructed from selected
    successful samples. Missing durations must be explicit None; they remain
    visible as missing measurements and are never replaced with zero.
    """
    makespan = _seconds(makespan_seconds, "makespan_seconds", positive=True)
    if not samples:
        raise ValueError("at least one sample is required")
    statuses: Counter[str] = Counter()
    independently_verified = 0
    verification_failures = 0
    timings: dict[str, list[float]] = {name: [] for name in _TIMING_FIELDS}
    for sample in samples:
        if not isinstance(sample, Mapping):
            raise ValueError("each sample must be a mapping")
        status = sample.get("status")
        checked = sample.get("result_verified")
        if not isinstance(status, str) or status not in _STATUSES:
            raise ValueError("unsupported benchmark sample status")
        if type(checked) is not bool:
            raise ValueError("result_verified must be a boolean")
        if checked and status != "verified":
            raise ValueError("an independently verified result requires verified queue status")
        statuses[status] += 1
        independently_verified += int(checked)
        verification_failures += int(status == "verified" and not checked)
        measured: dict[str, float | None] = {}
        for name in _TIMING_FIELDS:
            if name not in sample:
                raise ValueError(f"sample must include {name}, using None if unavailable")
            value = sample[name]
            duration = None if value is None else _seconds(value, name)
            measured[name] = duration
            if duration is not None:
                timings[name].append(duration)
        observed = measured["observed_seconds"]
        if observed is not None and observed > makespan:
            raise ValueError("observed duration cannot exceed the complete batch makespan")
        terminal_duration = measured["end_to_end_seconds"]
        if status in _INCOMPLETE and (
            terminal_duration is not None or measured["active_seconds"] is not None
        ):
            raise ValueError("unfinished tasks cannot have terminal duration measurements")
        if terminal_duration is not None:
            for name in ("queue_wait_seconds", "active_seconds"):
                duration = measured[name]
                if duration is not None and duration > terminal_duration:
                    raise ValueError("a queue phase cannot exceed end-to-end duration")

    count = len(samples)
    incomplete = sum(statuses[status] for status in _INCOMPLETE)
    terminal = count - incomplete
    verified_rate, terminal_rate = independently_verified / makespan, terminal / makespan
    if not math.isfinite(verified_rate) or not math.isfinite(terminal_rate):
        raise ValueError("batch makespan produces nonfinite throughput")
    return {
        "attempted": count,
        "terminal": terminal,
        "incomplete": incomplete,
        "independently_verified": independently_verified,
        "failed": statuses["failed"],
        "cancelled": statuses["cancelled"],
        "unverified": statuses["completed_unverified"] + verification_failures,
        "verification_failures": verification_failures,
        "unsuccessful": count - independently_verified,
        "verified_fraction": independently_verified / count,
        "all_verified": independently_verified == count,
        "status_counts": dict(sorted(statuses.items())),
        "makespan_seconds": makespan,
        "makespan_clock": "controller_monotonic",
        "verified_throughput_per_second": verified_rate,
        "terminal_throughput_per_second": terminal_rate,
        "timing_population": "all_available_samples_including_failures",
        "timings": {
            name: {
                "clock": (
                    "controller_monotonic" if name == "observed_seconds" else "sqlite_event_wall"
                ),
                "available_count": len(values),
                "missing_count": count - len(values),
                "summary": summarize_durations(values) if values else None,
            }
            for name, values in timings.items()
        },
    }
