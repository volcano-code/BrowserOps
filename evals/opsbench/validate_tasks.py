"""Validate OpsBench task fixture structure without invoking an agent."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

REQUIRED = {"task_id", "category", "instruction", "risk", "expected", "grader"}
ALLOWED_RISKS = {"R0", "R1", "R2", "R3"}
ALLOWED_CATEGORIES = {
    "read_only_lookup",
    "business_filter",
    "approval_workflow",
    "approved_write",
    "reliability",
    "security",
    "failure_recovery",
}


def validate_tasks(path: Path) -> list[dict[str, Any]]:
    """Validate task IDs, categories, risk labels, and grader contracts."""
    tasks = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(tasks, list):
        raise ValueError("task fixture root must be a list")
    if not tasks:
        raise ValueError("task fixture must contain at least one task")

    seen: set[str] = set()
    for index, task in enumerate(tasks):
        if not isinstance(task, dict):
            raise ValueError(f"task at index {index} must be an object")
        missing = REQUIRED - task.keys()
        if missing:
            raise ValueError(f"task at index {index} missing: {sorted(missing)}")

        task_id = task["task_id"]
        if not isinstance(task_id, str) or not task_id.strip():
            raise ValueError(f"task at index {index} has invalid task_id")
        if task_id in seen:
            raise ValueError(f"duplicate task_id: {task_id}")
        seen.add(task_id)

        category = task["category"]
        if category not in ALLOWED_CATEGORIES:
            raise ValueError(f"task {task_id} has invalid category: {category}")
        if task["risk"] not in ALLOWED_RISKS:
            raise ValueError(f"task {task_id} has invalid risk")
        if not isinstance(task["instruction"], str) or not task["instruction"].strip():
            raise ValueError(f"task {task_id} has an empty instruction")
        if not isinstance(task["expected"], dict) or not task["expected"]:
            raise ValueError(f"task {task_id} must define expected postconditions")
        if not isinstance(task["grader"], str) or not task["grader"].strip():
            raise ValueError(f"task {task_id} must define a grader")

    return tasks


if __name__ == "__main__":
    fixture = Path(__file__).with_name("tasks.v0.json")
    print(f"validated {len(validate_tasks(fixture))} OpsBench task fixtures")
