"""A single, text-only arm on a locked cohort in a fresh process."""

from __future__ import annotations

import argparse
import importlib
import os
from pathlib import Path
from unittest.mock import patch

from browserops_agent import gateway, trace
from evals.miniwob import (
    combination32,
    planner29,
    planner31,
    replay30,
    replay31,
    report,
    run,
    run29,
    run30,
    run31,
)
from evals.miniwob import (
    panels32 as p,
)


def address(model: str) -> str:
    if model not in (p.SMALL, p.LARGE):
        raise ValueError("unknown local model")
    key = "BROWSEROPS_R32_14B_PORT" if model == p.LARGE else "BROWSEROPS_R32_8B_PORT"
    port = int(os.getenv(key, "11434"))
    if not 1 <= port <= 65535:
        raise ValueError("invalid port")
    return f"http://127.0.0.1:{port}"


def layout(panel: str):
    return "transfer31" if panel in ("transfer", "combination") else "fresh31"


def sources(panel: str, arm: str):
    extra = ["panels32.py", "run32.py", "combination32.py"]
    if arm != p.OLD:
        extra += ["strategy32.py", "hybrid32.py"]
    return {**run31.sources(layout(panel), p.OLD), **run29.hashes(*extra)}


def environment(url: str, panel: str, task: str):
    if panel == "combination":
        return combination32.make(task)
    return run31.environment(url, layout(panel), task)


def episode(url, directory, panel, arm, case, model):
    env, flatten = environment(url, panel, case["task"])
    try:
        capture = run30.Capture(env, flatten, directory)
        if arm == p.OLD:
            # All arms receive the same text projection.
            with patch.object(planner29, "visual_hint", lambda *_: {}):
                output = planner31.interact(capture, case["seed"], model, flatten, arm, directory)
        else:
            engine = importlib.import_module("evals.miniwob.strategy32")
            output = engine.interact(capture, case["seed"], model, flatten, arm)
        row: dict = dict(
            **case, **output, frames=capture.frames, initial_image_sha256=capture.frames[0]["image"]
        )
        if layout(panel) == "transfer31":
            row["host"] = env.audit()
            replay31.check(
                row["host"]["success"] == report.Episode.model_validate(row).full_credit,
                "incorrect host score",
            )
        replay31.validate(directory, row, layout(panel), arm)
        return row
    finally:
        env.close()


def execute(root: Path, directory: Path, panel: str, arm: str, model: str):
    arms = p.BRIDGE if model == p.SMALL else p.ARMS
    if arm not in arms.get(panel, ()):
        raise ValueError("unregistered study")
    if directory.exists():
        raise FileExistsError(directory)
    url = run.html_url(root)
    info = run.local_model(model)
    spec: dict = dict(
        study="R32",
        panel=panel,
        strategy=arm,
        cases=p.cases(panel),
        files=sources(panel, arm),
        chromium=run.preflight(),
        limit=p.LIMIT,
        vision=False,
        html_sha256=run.HTML,
        **info,
    )
    log = trace.RunJournal(directory)
    log.append("run_started", {**spec, "protocol_sha256": replay30.sha(spec)})
    for i, case in enumerate(spec["cases"], 1):
        row = episode(url, directory, panel, arm, case, model)
        log.append("episode", row)
        print(i, len(spec["cases"]), row["outcome"], len(row["steps"]), flush=True)
    replay31.check(
        info == run.local_model(model)
        and spec["files"] == sources(panel, arm)
        and url == run.html_url(root),
        "runtime changed",
    )
    log.append("run_finished", dict(episodes=len(spec["cases"])))
    trace.verify_journal(directory / "events.jsonl")


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("directory", type=Path)
    cli.add_argument("--root", type=Path, required=True)
    cli.add_argument("--panel", choices=p.CASES, required=True)
    cli.add_argument("--arm", required=True)
    cli.add_argument("--model", default=p.LARGE, choices=[p.SMALL, p.LARGE])
    args = cli.parse_args()
    with gateway.without_model_api_key(), patch.object(run, "BASE", address(args.model)):
        execute(args.root, args.directory, args.panel, args.arm, args.model)


if __name__ == "__main__":
    main()
