"""Isolated UI follow-up. Compare registered cohorts on the same browser image."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from browserops_agent import gateway, trace
from evals.miniwob import (
    audit31,
    planner31,
    progress31,
    replay30,
    replay31,
    report,
    run,
    run29,
    run30,
    run31,
    screen31,
    vision28,
)

check = replay31.check


def sources():
    return {
        **run31.sources("fresh31", "plan31"),
        **run29.hashes("screen31.py", "progress31.py", "diag31.py"),
    }


def execute(url, directory, panel, arm):
    if directory.exists():
        raise FileExistsError(directory)
    info, visual = run.local_model(run30.MODEL), vision28.local_model()
    spec: dict = run30.protocol("fresh30", "agent30", info, visual)
    spec.update(
        study="R31c", panel=panel, strategy=arm, files=sources(), cases=screen31.cases(panel)
    )
    journal = trace.RunJournal(directory)
    journal.append("run_started", {**spec, **info, "protocol_sha256": replay30.sha(spec)})
    controller = planner31 if arm == "plan31" else progress31
    for case in spec["cases"]:
        env, flatten = run31.environment(url, "fresh31", case["task"])
        try:
            capture = run30.Capture(env, flatten, directory)
            result = controller.interact(
                capture, case["seed"], run30.MODEL, flatten, arm, directory
            )
            row = dict(
                **case,
                **result,
                frames=capture.frames,
                initial_image_sha256=capture.frames[0]["image"],
            )
            journal.append("episode", row)
            print(case["task"], row["outcome"], len(row["steps"]), flush=True)
        finally:
            env.close()
    check(
        info == run.local_model(run30.MODEL)
        and visual == vision28.local_model()
        and spec["files"] == sources(),
        "runtime changed",
    )
    journal.append("run_finished", dict(episodes=len(spec["cases"])))


def read(directory: Path):
    _, episodes, digest = report.read(directory)
    events: list[Any] = trace.verify_journal(directory / "events.jsonl")
    h = events[0]["payload"]
    panel, arm = h["panel"], h["strategy"]
    check(h["study"] == "R31c" and arm in screen31.ARMS[panel], "invalid panel")
    check(h["files"] == sources() and h["limit"] == 14, "runtime")
    check(h["cases"] == screen31.cases(panel) and digest == events[-1]["sha256"], "journal changed")
    rows = [e["payload"] for e in events[1:-1]]
    for r in rows:
        replay31.validate(directory, r, panel, arm)
        audit31.verify_proposals(
            r, arm, 14, policy=planner31.Planner if arm == "plan31" else progress31.Progress
        )
    return h, digest, rows


def load_arm(directory: Path):
    h, digest, rows = read(directory)
    evidence = json.loads((directory / "replay.json").read_text())
    check(replay31.summary(h, digest, rows, evidence["cases"]) == evidence, "inconsistent summary")
    return (
        h,
        digest,
        [audit31.facts(r, h["strategy"], c) for r, c in zip(rows, evidence["cases"], strict=True)],
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--panel", choices=screen31.ARMS)
    parser.add_argument("--strategy")
    parser.add_argument("--replay", action="store_true")
    args = parser.parse_args()
    url = run.html_url(args.root)
    with gateway.without_model_api_key():
        if not args.replay:
            if args.strategy not in screen31.ARMS.get(args.panel, ()):
                parser.error("unregistered arm")
            execute(url, args.directory, args.panel, args.strategy)
        recorded = args.directory / "replay.json"
        if recorded.exists():
            raise FileExistsError(recorded)
        h, digest, rows = read(args.directory)
        check(h["chromium"] == run.preflight(), "different browser")
        results = [replay31.job((url, h["panel"], h["strategy"], row)) for row in rows]
        trace.write_json(recorded, replay31.summary(h, digest, rows, results))


if __name__ == "__main__":
    main()
