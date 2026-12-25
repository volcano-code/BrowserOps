"""Independent R30b correction study. Keep the R30 first attempts intact."""

from __future__ import annotations

import argparse
import importlib
from pathlib import Path
from typing import Any

from browserops_agent import gateway, trace
from evals.miniwob import (
    agent30,
    binding30,
    cross30,
    planner29,
    replay30,
    report,
    run,
    run29,
    run30,
    vision28,
)

ARMS = {"cross30": ("bound30",), "variant30": ("grounded29", "agent30", "bound30")}
POLICIES = {"grounded29": planner29, "agent30": agent30, "bound30": binding30}


def fixture(panel: str) -> Any:
    if panel == "variant30":
        return importlib.import_module("evals.miniwob.variant30")
    if panel == "cross30":
        return cross30
    raise ValueError("invalid panel")


def sources(panel, strategy):
    files = ["follow30.py", "todo29.py", "binding30.py"]
    if panel == "variant30":
        files.append("variant30.py")
    return {**run30.sources("cross30", strategy), **run29.hashes(*files)}


def execute(directory: Path, panel: str, strategy: str):
    if strategy not in ARMS[panel]:
        raise ValueError("unregistered strategy")
    model = run30.MODEL
    info, vision = run.local_model(model), vision28.local_model()
    spec: dict = run30.protocol("cross30", "agent30", info, vision)
    site = fixture(panel)
    spec.update(
        study="R30b",
        panel=panel,
        strategy=strategy,
        files=sources(panel, strategy),
        cases=site.CASES,
    )
    journal = trace.RunJournal(directory)
    journal.append("run_started", {**spec, **info, "protocol_sha256": replay30.sha(spec)})
    with gateway.without_model_api_key():
        for i, case in enumerate(spec["cases"], 1):
            env, flatten = site.make(case["task"])
            try:
                captured = run30.Capture(env, flatten, directory)
                result = POLICIES[strategy].interact(
                    captured, case["seed"], model, flatten, strategy, directory
                )
                row = dict(
                    **case,
                    **result,
                    frames=captured.frames,
                    initial_image_sha256=captured.frames[0]["image"],
                    host=env.audit(),
                )
                replay30.validate(directory, row, strategy)
                journal.append("episode", row)
                print(i, "/", len(spec["cases"]), flush=True)
            finally:
                env.close()
    if (
        info != run.local_model(model)
        or vision != vision28.local_model()
        or spec["files"] != sources(panel, strategy)
    ):
        raise ValueError("changed during study")
    journal.append("run_finished", {"episodes": len(spec["cases"])})


def read(directory: Path):
    _, _, digest = report.read(directory)
    events: list[Any] = trace.verify_journal(directory / "events.jsonl")
    header = events[0]["payload"]
    panel, strategy = header["panel"], header["strategy"]
    if (
        header["study"] != "R30b"
        or strategy not in ARMS[panel]
        or digest != events[-1]["sha256"]
        or header["cases"] != fixture(panel).CASES
        or not replay30.same_sources(header["files"], sources(panel, strategy))
    ):
        raise ValueError("post protocol mismatch")
    rows = [e["payload"] for e in events[1:-1]]
    for row in rows:
        replay30.validate(directory, row, strategy)
    return header, digest, rows


def replay(directory: Path):
    path = directory / "replay.json"
    if path.exists():
        raise FileExistsError(path)
    header, digest, rows = read(directory)
    if run.preflight() != header["chromium"]:
        raise ValueError("different browser")
    cases = []
    strategy = header["strategy"]
    for row in rows:
        env, flatten = fixture(header["panel"]).make(row["task"])
        try:
            state = binding30.BindingState(agent30.Ledger(True)) if strategy == "bound30" else None
            cases.append(replay30.replay(env, row, flatten, strategy, state=state))
        finally:
            env.close()
    trace.write_json(path, replay30.summary(header, digest, rows, cases))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--panel", choices=ARMS)
    parser.add_argument("--strategy", choices=POLICIES)
    parser.add_argument("--replay", action="store_true")
    args = parser.parse_args()
    if not args.replay:
        if args.strategy not in ARMS.get(args.panel, ()):
            parser.error("invalid study arm")
        execute(args.directory, args.panel, args.strategy)
    replay(args.directory)


if __name__ == "__main__":
    main()
