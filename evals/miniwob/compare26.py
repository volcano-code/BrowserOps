"""Paired strict-credit comparisons on one frozen panel. Deltas are B minus A."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from itertools import combinations
from pathlib import Path
from statistics import mean

from browserops_agent import trace
from evals.miniwob import panels26, panels28, report


class Header(report.Record):
    strategy: report.Name = "legacy"
    panel: report.Name = "regression"
    digest: report.Name
    files: dict[report.Name, report.Name]


class Detail(report.Step):
    model_call: bool = True  # Legacy episodes issue one request per step.
    verify: report.Name | None = None
    loop: report.Name | None = None
    replan: report.Name | None = None


type Row = tuple[report.Episode, list[Detail]]


def load(directory: Path, files: dict[str, str]) -> tuple[dict, str, list[Row], dict]:
    plan, rows, digest = report.read(directory)
    events = trace.verify_journal(directory / "events.jsonl")
    start = events[0]["payload"]
    if events[-1]["sha256"] != digest or not isinstance(start, dict):
        raise ValueError(f"journal changed in {directory}")
    header = Header.model_validate(start)
    required = {"commit", "html_sha256", "workers", "chromium", "python", "packages", "ollama"}
    core = {"run.py", "policy.py", "gateway.py", "trace.py", "requirements.txt"}
    if header.panel in panels28.PANELS:
        if (
            header.strategy not in panels28.ARMS[header.panel]
            or start["cases"] != panels28.PANELS[header.panel]
        ):
            raise ValueError("unexpected strategy or case order on Round 28 panel")
    elif header.strategy not in panels26.STRATEGIES or header.panel not in panels26.PANELS:
        raise ValueError("unknown strategy or panel")
    if header.strategy != "legacy" and "planner26.py" not in header.files:
        raise ValueError("missing planner source digest")
    if not required <= start.keys() or not core <= header.files.keys():
        raise ValueError(f"incomplete runtime metadata in {directory}")
    for name, sha in header.files.items():
        if files.setdefault(name, sha) != sha:
            raise ValueError(f"different source for {name} in {directory}")
    varying = {"strategy", "protocol_sha256", "model", "digest", "files"}
    shared = {k: v for k, v in start.items() if k not in varying}
    shared["panel"] = header.panel
    details = []
    for row, event in zip(rows, events[1:-1], strict=True):
        payload = event["payload"]
        if not isinstance(payload, dict):
            raise ValueError("missing step data")
        steps = [Detail.model_validate(s) for s in payload["steps"]]
        if any(not s.model_call and (s.input_tokens or s.output_tokens) for s in steps):
            raise ValueError("tokens charged to non-model step")
        details.append((row, steps))
    arm = {
        "source_panel": header.panel,
        "model": plan.model,
        "strategy": header.strategy,
        "digest": header.digest,
        "protocol_sha256": plan.protocol_sha256,
        "journal_sha256": digest,
    }
    return shared, f"{plan.model}/{header.strategy}", details, arm


def summary(group: list[Row]) -> dict:
    rows = [row for row, _ in group]
    result = report.summarize(rows)
    steps = [step for _, detail in group for step in detail]
    calls = [step for step in steps if step.model_call]
    result["queued_actions"] = sum(not s.model_call and bool(s.command) for s in steps)
    result["stopped_without_terminal"] = sum(not r.terminated for r in rows)
    result["partial_credit"] = result["successes"] - result["full_credit"]
    repairs = [
        (r, detail)
        for r, detail in group
        if any(s.replan and s.replan != "continue" for s in detail)
    ]
    result["repair_episodes"] = len(repairs)
    result["full_after_repair"] = sum(r.full_credit for r, _ in repairs)
    result["loop_episodes"] = sum(any(s.loop for s in detail) for _, detail in group)
    # Count actual browser calls across *all* arms with the same criterion.
    # A repeated state+command is a diagnostic, not necessarily wrong.
    result["repeated_dispatches"] = 0
    for _, detail in group:
        dispatched = [(s.page, s.command) for s in detail if s.command]
        result["repeated_dispatches"] += len(dispatched) - len(set(dispatched))

    result["model_calls"] = len(calls)
    result["outcomes"] = dict(Counter(row.outcome for row in rows))
    for field in ("input_tokens", "output_tokens"):
        values = [getattr(step, field) for step in calls]
        result[field] = None if None in values else sum(values)
    for field in ("verify", "loop", "replan"):
        result[field] = dict(Counter(v for s in steps if (v := getattr(s, field))))
    return result


def paired(a: set[int], b: set[int], ids: set[int]) -> dict:
    left, right = a & ids, b & ids
    return {
        "both": len(left & right),
        "a_only": len(left - right),
        "b_only": len(right - left),
        "neither": len(ids - left - right),
        "delta_pp": round(100 * (len(right) - len(left)) / len(ids), 6),
    }


def compare(directories: list[Path]) -> dict:
    arms, files, models = {}, {}, {}
    hits: dict[str, set[int]] = {}
    groups: dict[str, dict[str, set[int]]] = {
        "by_group": defaultdict(set),
        "by_task": defaultdict(set),
    }
    shared = None
    inputs = []
    loaded = [load(path, files) for path in directories]
    panels = {runtime["panel"] for runtime, *_ in loaded}
    for directory, (runtime, key, rows, arm) in zip(directories, loaded, strict=True):
        # The only permitted cross-panel comparison is the predeclared first
        # two seeds of all regression templates. Never drop unmatched cases.
        if "ablation" in panels:
            subset = panels26.PANELS["ablation"]
            panel = runtime["panel"]
            if (
                panel not in {"regression", "ablation"}
                or runtime["cases"] != panels26.PANELS[panel]
            ):
                raise ValueError("expected frozen regression or ablation panel")
            runtime.update(panel="ablation", cases=subset)
            rows = rows[: len(subset)]
        if key in arms:
            raise ValueError(f"duplicate arm {key}")
        if models.setdefault(arm["model"], arm["digest"]) != arm["digest"]:
            raise ValueError(f"different digest for {arm['model']}")
        initial = [(r.goal, s[0].page if s else None) for r, s in rows]
        if shared is None:
            shared, inputs = runtime, initial
            for i, (row, _) in enumerate(rows):
                groups["by_group"][row.group].add(i)
                groups["by_task"][row.task].add(i)
        if trace.canonical_json(runtime) != trace.canonical_json(shared):
            raise ValueError(f"unpaired runtime or case list in {directory}")
        if initial != inputs:
            raise ValueError(f"unpaired goal or initial page in {directory}")
        hits[key] = {i for i, (r, _) in enumerate(rows) if r.full_credit}
        arm["overall"] = summary(rows)
        for field, buckets in groups.items():
            arm[field] = {k: summary([rows[i] for i in sorted(v)]) for k, v in buckets.items()}
        arm["macro_task_full_credit_rate"] = mean(
            v["full_credit_rate"] for v in arm["by_task"].values()
        )
        arms[key] = arm
    if shared is None:
        raise ValueError("expected at least one journal")

    ids = set(range(len(inputs)))
    pairs = []
    for (a, left), (b, right) in combinations(hits.items(), 2):
        pair = {
            "a": a,
            "b": b,
            **paired(left, right, ids),
            "a_only_cases": [shared["cases"][i] for i in sorted(left - right)],
            "b_only_cases": [shared["cases"][i] for i in sorted(right - left)],
        }
        for field, buckets in groups.items():
            pair[field] = {k: paired(left, right, v) for k, v in buckets.items()}
        pair["leave_one_task_out_pp"] = {
            k: paired(left, right, ids - v)["delta_pp"]
            for k, v in groups["by_task"].items()
            if ids != v
        }
        pairs.append(pair)
    return {
        "panel": shared["panel"],
        "episodes": len(inputs),
        "distinct_initial_inputs": len(set(inputs)),
        "arms": arms,
        "pairs": pairs,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directories", type=Path, nargs="+")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("choose a new output file")
    try:
        result = compare(args.directories)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        trace.write_json(args.output, result)
    except (ValueError, OSError, KeyError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
