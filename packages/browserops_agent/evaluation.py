"""Executable development/held-out regression suite without expected-answer leakage."""

from __future__ import annotations

import json
import statistics
from collections import Counter
from pathlib import Path
from typing import Literal

from pydantic import Field, model_validator

from browserops_browser import ControlledBrowserSession

from .contracts import AgentTask, RunLimits, StrictModel
from .gateway import ModelGateway
from .grader import DemoReadOnlyGrader
from .runtime import ReadOnlyAgent
from .tools import ReadOnlyToolRegistry
from .trace import write_json


class EvaluationCase(StrictModel):
    split: Literal["development", "held_out"]
    task: AgentTask


class EvaluationSuite(StrictModel):
    schema_version: Literal[1]
    cases: list[EvaluationCase] = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def unique_tasks(self) -> EvaluationSuite:
        identifiers = [case.task.task_id for case in self.cases]
        if len(identifiers) != len(set(identifiers)):
            raise ValueError("evaluation task IDs must be unique")
        return self


def load_suite(path: Path) -> EvaluationSuite:
    return EvaluationSuite.model_validate_json(path.read_text(encoding="utf-8"))


async def evaluate(
    suite: EvaluationSuite,
    gateway: ModelGateway,
    *,
    provider: str,
    origin: str,
    database_path: Path,
    output: Path,
    limits: RunLimits | None = None,
) -> dict[str, object]:
    records = []
    for case in suite.cases:
        directory = output / case.task.task_id
        async with ControlledBrowserSession({origin}, directory) as session:
            result = await ReadOnlyAgent(gateway, limits).run(
                case.task,
                ReadOnlyToolRegistry(session, origin),
                artifact_dir=directory,
                grader=DemoReadOnlyGrader(database_path),
            )
        records.append({"split": case.split, **result.to_dict()})
    passed = sum(record["status"] == "verified" for record in records)
    cost_known = all(record["cost_usd"] is not None for record in records)
    token_usage_known = all(record["usage_complete"] for record in records)
    report: dict[str, object] = {
        "schema_version": 1,
        "provider": provider,
        "benchmark_type": "deterministic_harness" if provider == "fixture" else "live_model",
        "total": len(records),
        "verified": passed,
        "success_rate": passed / len(records),
        "status_counts": dict(Counter(record["status"] for record in records)),
        "median_seconds": statistics.median(record["elapsed_seconds"] for record in records),
        "total_model_calls": sum(record["model_calls"] for record in records),
        "input_tokens": (
            sum(record["input_tokens"] for record in records) if token_usage_known else None
        ),
        "output_tokens": (
            sum(record["output_tokens"] for record in records) if token_usage_known else None
        ),
        "cost_usd": sum(record["cost_usd"] for record in records) if cost_known else None,
        "splits": {
            split: {
                "total": sum(record["split"] == split for record in records),
                "verified": sum(
                    record["split"] == split and record["status"] == "verified"
                    for record in records
                ),
            }
            for split in ("development", "held_out")
        },
        "runs": records,
    }
    write_json(output / "report.json", report)
    (output / "report-summary.txt").write_text(
        json.dumps({key: value for key, value in report.items() if key != "runs"}, indent=2) + "\n",
        encoding="utf-8",
    )
    return report
