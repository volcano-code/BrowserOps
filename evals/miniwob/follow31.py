"""Separate post-study controller and held-out comparison with full browser replay."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from browserops_agent import gateway, trace
from evals.miniwob import (
    audit28,
    audit31,
    held31,
    order31,
    panels31,
    planner31,
    replay30,
    replay31,
    report,
    research31,
    run,
    run29,
    run30,
    run31,
    vision28,
)

check = replay31.check
PANEL = "mall31"


def sources():
    return {
        **run31.sources(PANEL, "plan31"),
        **run29.hashes("research31.py", "held31.py", "follow31.py"),
    }


def episode(url: str, directory: Path, arm: str, case: dict) -> dict:
    if arm == "plan31":
        return run31.episode(url, directory, PANEL, arm, case)
    env, flatten = run31.environment(url, PANEL, case["task"])
    try:
        with run31.budget(PANEL):
            capture = run30.Capture(env, flatten, directory)
            result = research31.interact(capture, case["seed"], run30.MODEL, flatten)
            return dict(
                **case,
                **result,
                frames=capture.frames,
                initial_image_sha256=capture.frames[0]["image"],
                host=env.audit(),
            )
    finally:
        env.close()


def execute(url, directory, panel, arm):
    if directory.exists():
        raise FileExistsError(directory)
    info, visual = run.local_model(run30.MODEL), vision28.local_model()
    spec: dict = run30.protocol("fresh30", "agent30", info, visual)
    spec.update(
        study="R31b",
        panel=panel,
        strategy=arm,
        files=sources(),
        cases=held31.CASES[panel],
        limit=panels31.limit(PANEL),
    )
    journal = trace.RunJournal(directory)
    journal.append("run_started", {**spec, **info, "protocol_sha256": replay30.sha(spec)})
    for case in spec["cases"]:
        row = episode(url, directory, arm, case)
        journal.append("episode", row)
        print(case["task"], row["outcome"], row["host"]["score"], len(row["steps"]), flush=True)
    check(
        info == run.local_model(run30.MODEL)
        and visual == vision28.local_model()
        and spec["files"] == sources(),
        "runtime changed",
    )
    journal.append("run_finished", dict(episodes=len(spec["cases"])))


def validate(row, directory):
    memory = planner31.Memory(True)
    cursor = 0
    goal = research31.brief(row["goal"])
    frames = row["frames"]
    previous_query = None
    for entry in row["steps"]:
        page = entry["page"]
        check(frames[cursor]["page"] == page, "rebound control")
        if entry["model_call"]:
            req = order31.request(entry, goal)
            check(
                entry["request_sha256"] == replay30.sha([req.messages, req.response_schema]),
                "request",
            )
        if "command" not in entry:
            check(entry["verify"] == "invalid_proposal", "missing dispatch")
            continue
        if entry["model_call"]:
            decision = research31.parse(entry["reply"], entry["fields"])
            if entry["stage"] == "plan":
                previous_query = decision["query"]
            if entry["stage"] == "inspect" and decision["inspect"] != "none":
                check(entry["tool"] == "click:" + decision["inspect"], "wrong detail")
            if entry["stage"] == "answer":
                refs = {k: v["details"] for k, v in memory.addresses.items()}
                check(entry["data"] == {"collected": refs}, "changed items")
                check(research31.reduce_offers(refs, decision) == entry["literal"], "selection")
        if entry["tool"].startswith("fill:") and entry.get("stage") != "answer":
            check(entry["literal"] == previous_query, "query drift")
        check(entry["memory"] == memory.view(), "stale reference")
        command = memory.compile(page, entry["tool"], entry["literal"])
        replay31.check_command(command, page, PANEL)
        cursor += 1
        check(entry["command"] == frames[cursor]["command"] == command, "dispatch")
        memory.record(frames[cursor]["page"], cursor)
    check(cursor + 1 == len(frames) and cursor <= panels31.limit(PANEL), "frame count")
    for frame in frames:
        audit28.check_image(directory, frame["image"])


def read(directory: Path):
    _, episodes, digest = report.read(directory)
    events: list[Any] = trace.verify_journal(directory / "events.jsonl")
    h = events[0]["payload"]
    panel, arm = h["panel"], h["strategy"]
    check(h["study"] == "R31b" and arm in held31.ARMS[panel], "invalid panel")
    check(order31.same(h["files"], sources()) and h["limit"] == panels31.limit(PANEL), "runtime")
    check(h["cases"] == held31.CASES[panel] and digest == events[-1]["sha256"], "journal changed")
    rows = [e["payload"] for e in events[1:-1]]
    for ep, row in zip(episodes, rows, strict=True):
        check(row["host"]["success"] is ep.full_credit, "host mismatch")
        if arm == "plan31":
            replay31.validate(directory, row, PANEL, arm)
            audit31.verify_proposals(row, arm, h["limit"])
        else:
            validate(row, directory)
    return h, digest, rows


def replay(url, directory):
    path = directory / "replay.json"
    if path.exists():
        raise FileExistsError(path)
    h, digest, rows = read(directory)
    check(h["chromium"] == run.preflight(), "different browser")
    cases = [replay31.job((url, PANEL, h["strategy"], r)) for r in rows]
    trace.write_json(path, replay31.summary(h, digest, rows, cases))


def load_arm(directory: Path):
    h, digest, rows = read(directory)
    evidence = json.loads((directory / "replay.json").read_text())
    check(replay31.summary(h, digest, rows, evidence["cases"]) == evidence, "inconsistent summary")
    metrics = []
    for row, item in zip(rows, evidence["cases"], strict=True):
        entry = audit31.facts(row, h["strategy"], item)
        entry["model_calls"] = sum(s["model_call"] for s in row["steps"])
        entry["assisted_actions"] = sum(not s["model_call"] for s in row["steps"])
        if h["strategy"] == "research31":
            # The skill dispatches some actions itself. Its per-primitive
            # target counts cannot be treated as direct model choices.
            entry["multitarget_actions"] = None
            entry["won_with_choices"] = None
        metrics.append(entry)
    return h, digest, metrics


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--panel", choices=held31.ARMS)
    parser.add_argument("--strategy")
    parser.add_argument("--replay", action="store_true")
    args = parser.parse_args()
    url = run.html_url(args.root)
    with gateway.without_model_api_key():
        if not args.replay:
            if args.strategy not in held31.ARMS.get(args.panel, ()):
                parser.error("unregistered arm")
            execute(url, args.directory, args.panel, args.strategy)
        replay(url, args.directory)


if __name__ == "__main__":
    main()
