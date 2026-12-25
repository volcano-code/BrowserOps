"""Compare complete MiniWoB journals offline. A task/seed pair is one episode."""

import argparse
import hashlib
import math
from collections import Counter, defaultdict
from itertools import combinations
from pathlib import Path
from statistics import mean, median
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, NonNegativeInt

from browserops_agent.trace import canonical_json, verify_journal, write_json

Name = Annotated[str, Field(pattern=r"\S")]


class Record(BaseModel):
    model_config = ConfigDict(strict=True, allow_inf_nan=False)


class Case(Record):
    task: Name
    seed: NonNegativeInt
    group: Name


class Plan(Record):
    model: Name
    protocol_sha256: str = Field(pattern="^[a-f0-9]{64}$")
    cases: list[Case] = Field(min_length=1)


class Step(Record):
    page: Name
    command: Name | None = None
    input_tokens: NonNegativeInt | None
    output_tokens: NonNegativeInt | None


class Episode(Case):
    goal: str
    outcome: Name
    raw_reward: float | None
    reward: float
    terminated: bool
    truncated: bool
    steps: list[Step]
    elapsed_s: float = Field(ge=0)

    @property
    def full_credit(self) -> bool:
        return self.success and self.raw_reward == 1

    @property
    def success(self) -> bool:
        return self.reward == 1 and self.terminated and not self.truncated


def read(directory: Path) -> tuple[Plan, list[Episode], str]:
    events = verify_journal(directory / "events.jsonl")
    start = events[0]["payload"]
    if not isinstance(start, dict):
        raise ValueError(f"invalid plan in {directory}")
    plan = Plan.model_validate(start)
    protocol = {k: v for k, v in start.items() if k not in {"model", "digest", "protocol_sha256"}}
    if hashlib.sha256(canonical_json(protocol).encode()).hexdigest() != plan.protocol_sha256:
        raise ValueError(f"protocol checksum mismatch in {directory}")
    if len({(case.task, case.seed) for case in plan.cases}) != len(plan.cases):
        raise ValueError(f"duplicate task/seed in {directory}")
    end = events[-1]["payload"]
    if (
        not isinstance(end, dict)
        or type(end.get("episodes")) is not int
        or end["episodes"] != len(plan.cases)
        or len(events) != len(plan.cases) + 2
    ):
        raise ValueError(f"incomplete run in {directory}")
    rows = []
    for case, event in zip(plan.cases, events[1:-1], strict=True):
        payload = event["payload"]
        if event["event"] != "episode" or Case.model_validate(payload) != case:
            raise ValueError(f"unexpected episode in {directory}")
        row = Episode.model_validate(payload)
        positive = row.raw_reward is not None and row.raw_reward > 0
        if (
            row.reward != int(positive)
            or (row.outcome == "success") != row.success
            or (row.success and not any(step.command for step in row.steps))
        ):
            raise ValueError(f"inconsistent reward or outcome in {directory}")
        rows.append(row)
    return plan, rows, str(events[-1]["sha256"])


def summarize(rows: list[Episode]) -> dict:
    seconds = sorted(row.elapsed_s for row in rows)
    successes = sum(row.success for row in rows)
    full_credit = sum(row.full_credit for row in rows)
    steps = [step for row in rows for step in row.steps]
    usage = {}
    for key in ("input_tokens", "output_tokens"):
        values = [getattr(step, key) for step in steps]
        usage[key] = sum(values) if None not in values else None
    return {
        "episodes": len(rows),
        "successes": successes,
        "success_rate": successes / len(rows),
        "full_credit": full_credit,
        "full_credit_rate": full_credit / len(rows),
        "failures": dict(Counter(row.outcome for row in rows if not row.success)),
        "steps": len(steps),
        "executed_actions": sum(step.command is not None for step in steps),
        "median_s": median(seconds),
        "p95_s": seconds[math.ceil(0.95 * len(seconds)) - 1],
        **usage,
    }


def breakdown(rows: list[Episode], key: str) -> dict[str, dict]:
    groups: dict[str, list[Episode]] = defaultdict(list)
    for row in rows:
        groups[getattr(row, key)].append(row)
    return {label: summarize(group) for label, group in groups.items()}


def report(directories: list[Path]) -> dict:
    models = {}
    hits: dict[str, set[int]] = {}
    full: dict[str, set[int]] = {}
    goals: list[str] = []
    pages: list[str | None] = []
    reference = None
    for directory in directories:
        plan, rows, digest = read(directory)
        if plan.model in models:
            raise ValueError(f"duplicate model {plan.model}")
        if reference is None:
            reference = plan
            goals = [row.goal for row in rows]
            pages = [row.steps[0].page if row.steps else None for row in rows]
        if plan.protocol_sha256 != reference.protocol_sha256 or plan.cases != reference.cases:
            raise ValueError(f"unpaired protocol or case list in {directory}")
        for expected, page, row in zip(goals, pages, rows, strict=True):
            if row.goal != expected:
                raise ValueError(f"unpaired goal for {row.task}, seed {row.seed} in {directory}")
            if page != (row.steps[0].page if row.steps else None):
                raise ValueError(f"unpaired input for {row.task}, seed {row.seed} in {directory}")
        full[plan.model] = {i for i, row in enumerate(rows) if row.full_credit}
        hits[plan.model] = {i for i, row in enumerate(rows) if row.success}
        tasks = breakdown(rows, "task")
        models[plan.model] = {
            "journal_sha256": digest,
            "overall": summarize(rows),
            "by_group": breakdown(rows, "group"),
            "by_task": tasks,
            "macro_task_success_rate": mean(task["success_rate"] for task in tasks.values()),
            "macro_task_full_credit_rate": mean(
                task["full_credit_rate"] for task in tasks.values()
            ),
        }
    if reference is None:
        raise ValueError("expected at least one run")
    return {
        "protocol_sha256": reference.protocol_sha256,
        "distinct_initial_inputs": len(set(zip(goals, pages, strict=True))),
        "models": models,
        "pairs": paired_counts(hits, len(reference.cases)),
        "full_credit_pairs": paired_counts(full, len(reference.cases)),
    }


def paired_counts(hits: dict[str, set[int]], total: int) -> list[dict]:
    return [
        {
            "a": a,
            "b": b,
            "both": len(left & right),
            "a_only": len(left - right),
            "b_only": len(right - left),
            "neither": total - len(left | right),
        }
        for (a, left), (b, right) in combinations(hits.items(), 2)
    ]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directories", type=Path, nargs="+")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("choose a new output file")
    try:
        summary = report(args.directories)
    except (ValueError, OSError, KeyError) as exc:
        parser.error(str(exc))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    write_json(args.output, summary)


if __name__ == "__main__":
    main()
