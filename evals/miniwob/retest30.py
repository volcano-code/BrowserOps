"""Revisit all first-study geometry and control cases; run new templates independently."""

from __future__ import annotations

import argparse
import importlib
from pathlib import Path
from typing import Any

from browserops_agent import gateway, trace
from evals.miniwob import agent30, hold30, planner29, replay30, report, run, run29, run30, vision28


def sources(strategy):
    files = ["hold30.py", "retest30.py"]
    if strategy == "precision30":
        files += ["binding30.py", "precision30.py", "gesture30.py", "range30.py"]
    return {**run30.sources("fresh30", strategy), **run29.hashes(*files)}


def execute(url: str, directory: Path, panel: str, strategy: str):
    model = run30.MODEL
    info, vision = run.local_model(model), vision28.local_model()
    spec: dict = run30.protocol("fresh30", "agent30", info, vision)
    spec.update(
        study="R30c",
        panel=panel,
        strategy=strategy,
        files=sources(strategy),
        cases=hold30.cases(panel),
    )
    controller: Any = planner29 if strategy == "grounded29" else agent30
    if strategy == "precision30":
        controller = importlib.import_module("evals.miniwob.precision30")
    journal = trace.RunJournal(directory)
    journal.append("run_started", {**spec, **info, "protocol_sha256": replay30.sha(spec)})
    with gateway.without_model_api_key():
        for i, case in enumerate(spec["cases"], 1):
            env, flatten = run29.environment(url, case["task"])
            try:
                captured = run30.Capture(env, flatten, directory)
                result = controller.interact(
                    captured, case["seed"], model, flatten, strategy, directory
                )
                row = dict(
                    **case,
                    **result,
                    frames=captured.frames,
                    initial_image_sha256=captured.frames[0]["image"],
                )
                replay30.validate(directory, row, strategy)
                journal.append("episode", row)
                print(i, "/", len(spec["cases"]), flush=True)
            finally:
                env.close()
    if (
        info != run.local_model(model)
        or vision != vision28.local_model()
        or spec["files"] != sources(strategy)
    ):
        raise ValueError("changed during study")
    journal.append("run_finished", {"episodes": len(spec["cases"])})


def read(directory: Path):
    _, _, digest = report.read(directory)
    events: list[Any] = trace.verify_journal(directory / "events.jsonl")
    header = events[0]["payload"]
    panel, strategy = header["panel"], header["strategy"]
    if (
        header["study"] != "R30c"
        or strategy not in hold30.ARMS[panel]
        or digest != events[-1]["sha256"]
        or header["cases"] != hold30.cases(panel)
        or not replay30.same_sources(header["files"], sources(strategy))
    ):
        raise ValueError("post protocol mismatch")
    rows = [e["payload"] for e in events[1:-1]]
    for row in rows:
        replay30.validate(directory, row, strategy)
    return header, digest, rows


def replay(url: str, directory: Path):
    path = directory / "replay.json"
    if path.exists():
        raise FileExistsError(path)
    header, digest, rows = read(directory)
    if run.preflight() != header["chromium"]:
        raise ValueError("different browser")
    cases = []
    strategy = header["strategy"]
    for row in rows:
        env, flatten = run29.environment(url, row["task"])
        try:
            state = None
            if strategy == "precision30":
                cls = importlib.import_module("evals.miniwob.precision30").PrecisionState
                state = cls(agent30.Ledger(True))
            cases.append(replay30.replay(env, row, flatten, strategy, state=state))
        finally:
            env.close()
    trace.write_json(path, replay30.summary(header, digest, rows, cases))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--panel", choices=hold30.ARMS)
    parser.add_argument("--strategy")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--replay", action="store_true")
    group.add_argument("--defer-replay", action="store_true")
    args = parser.parse_args()
    url = run.html_url(args.root)
    if not args.replay:
        if args.strategy not in hold30.ARMS.get(args.panel, ()):
            parser.error("invalid study arm")
        execute(url, args.directory, args.panel, args.strategy)
    if not args.defer_replay:
        replay(url, args.directory)


if __name__ == "__main__":
    main()
