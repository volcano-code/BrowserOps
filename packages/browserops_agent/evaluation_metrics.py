"""Descriptive repeated-evaluation statistics retaining every scheduled attempt.

Repeated fixture runs are dependent observations. This module deliberately does
not estimate population success probabilities or confidence intervals.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Sequence
from typing import Any, TypeGuard


def _number(value: object) -> TypeGuard[int | float]:
    if not isinstance(value, int | float) or isinstance(value, bool) or value < 0:
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        # Python integers can exceed the finite floating-point range. Treat an
        # invalid custom-provider measurement as unknown, not a report failure.
        return False


def distribution(values: Sequence[object]) -> dict[str, object]:
    """Nearest-rank percentiles over every known measurement, including failures."""
    known = sorted(float(value) for value in values if _number(value))

    total: float | None = None
    if known:
        try:
            total = math.fsum(known)
        except OverflowError:
            pass
    middle = len(known) // 2
    median = None
    if known:
        median = known[middle]
        if len(known) % 2 == 0:
            lower = known[middle - 1]
            median = lower + (median - lower) / 2

    def percentile(fraction: float) -> float | None:
        return known[max(0, math.ceil(fraction * len(known)) - 1)] if known else None

    return {
        "samples": len(known),
        "missing": len(values) - len(known),
        "sum": total,
        "min": known[0] if known else None,
        "max": known[-1] if known else None,
        "median": median,
        "p50": percentile(0.50),
        "p95": percentile(0.95),
        "p99": percentile(0.99),
        "percentile_method": "nearest_rank",
    }


def summarize(records: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Keep unknown usage unknown and every planned attempt in the denominator."""
    total = len(records)
    verified = sum(record["status"] == "verified" for record in records)
    usage_known = all(record.get("usage_complete") is True for record in records)

    def complete_sum(key: str) -> int | float | None:
        values = [record.get(key) for record in records]
        known = [value for value in values if _number(value)]
        if len(known) != len(values):
            return None
        try:
            total = sum(known)
        except OverflowError:
            return None
        return total if _number(total) else None

    input_tokens = complete_sum("input_tokens") if usage_known else None
    output_tokens = complete_sum("output_tokens") if usage_known else None

    return {
        "total": total,
        "observed": sum(record["status"] != "not_run" for record in records),
        "verified": verified,
        "success_rate": verified / total if total else None,
        "status_counts": dict(sorted(Counter(record["status"] for record in records).items())),
        "error_counts": dict(sorted(Counter(
            record["error_code"] for record in records if record.get("error_code") is not None
        ).items())),
        "verification_code_counts": dict(sorted(Counter(
            code
            for record in records
            if isinstance(record.get("grade"), dict)
            for code in record["grade"].get("codes", [])
            if isinstance(code, str)
        ).items())),
        "agent_seconds": distribution([record.get("elapsed_seconds") for record in records]),
        "lifecycle_seconds": distribution([
            record.get("lifecycle_seconds") for record in records
        ]),
        "total_model_calls": complete_sum("model_calls"),
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cost_usd": complete_sum("cost_usd"),
        "usage_complete": usage_known and input_tokens is not None and output_tokens is not None,
    }


def task_summary(records: Sequence[dict[str, Any]]) -> dict[str, Any]:
    result = summarize(records)
    fingerprints = [record.get("answer_sha256") for record in records]
    all_answers_known = bool(records) and all(isinstance(item, str) for item in fingerprints)
    result.update({
        "stable_verified": bool(records) and result["verified"] == result["total"],
        "answer_consistent": len(set(fingerprints)) == 1 if all_answers_known else None,
        "distinct_answer_hashes": len({value for value in fingerprints if value is not None}),
        "answer_samples": sum(isinstance(value, str) for value in fingerprints),
    })
    return result
