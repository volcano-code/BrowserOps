import json
from pathlib import Path

import pytest

from evals.opsbench.validate_tasks import validate_tasks



FIXTURE = Path(__file__).parents[1] / "evals" / "opsbench" / "tasks.v0.json"


def test_opsbench_fixture_contains_unique_valid_tasks() -> None:
    tasks = validate_tasks(FIXTURE)
    ids = [task["task_id"] for task in tasks]
    assert len(tasks) == 8
    assert len(ids) == len(set(ids))
    assert {task["risk"] for task in tasks} <= {"R0", "R1", "R2", "R3"}


def test_opsbench_rejects_duplicate_task_ids(tmp_path: Path) -> None:
    task = {
        "task_id": "DUPLICATE",
        "category": "read_only_lookup",
        "instruction": "Read a customer.",
        "risk": "R0",
        "expected": {"customer_id": "CUST-0001"},
        "grader": "customer_lookup",
    }
    path = tmp_path / "duplicate.json"
    path.write_text(json.dumps([task, task]), encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate task_id"):
        validate_tasks(path)


def test_opsbench_rejects_invalid_risk(tmp_path: Path) -> None:
    task = {
        "task_id": "BAD-RISK",
        "category": "read_only_lookup",
        "instruction": "Read a customer.",
        "risk": "R9",
        "expected": {"customer_id": "CUST-0001"},
        "grader": "customer_lookup",
    }
    path = tmp_path / "bad-risk.json"
    path.write_text(json.dumps([task]), encoding="utf-8")
    with pytest.raises(ValueError, match="invalid risk"):
        validate_tasks(path)


def test_opsbench_rejects_missing_postconditions(tmp_path: Path) -> None:
    task = {
        "task_id": "NO-EXPECTED",
        "category": "read_only_lookup",
        "instruction": "Read a customer.",
        "risk": "R0",
        "expected": {},
        "grader": "customer_lookup",
    }
    path = tmp_path / "no-expected.json"
    path.write_text(json.dumps([task]), encoding="utf-8")
    with pytest.raises(ValueError, match="expected postconditions"):
        validate_tasks(path)
