"""Reference answers from SQL. No reader, planner or production grading logic."""

from collections import Counter

from browserops_agent.trace import canonical_json
from browserops_agent.websql import reference as reference


def classify(
    *,
    stop: bool,
    changed: bool,
    reference_rows: list[dict],
    observed: list[dict],
    verified: bool,
    issue: str | None,
    clean: bool,
) -> str:
    if not clean:
        return "integrity_failure"
    if stop:
        if verified or observed:
            return "wrong_completion"
        if changed and issue == "missing_next_page":
            return "correct_stop"
        return "other_failure"
    if not verified:
        return "failed"
    if Counter(map(canonical_json, observed)) != Counter(map(canonical_json, reference_rows)):
        return "wrong_completion"
    return "verified"
