"""Reconstruct R35 prompts, logical operations and verification; replay in fresh Chromium."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from browserops_agent import trace
from evals.miniwob import (
    audit28,
    catalog31,
    gate34,
    native32,
    native35,
    replay33,
    replay34,
    run,
    run33,
    run35,
    wmreplay32,
)
from evals.miniwob import panels35 as p

check = replay33.check


class Tape(replay33.Tape):
    def reference(self, url):
        check(
            self.arm in (p.NEW, "no_replan35") and url in native35.references(self.row["goal"])[:2],
            "unbound reference",
        )
        frames = self._span("reference", [url])
        check(
            len(frames) == 1
            and frames[0]["action"] == "reference"
            and frames[0]["item"]["url"] == url == frames[0]["url"].rstrip("/")
            and url.startswith(native32.SHOPS[frames[0]["shop"]] + "/"),
            "wrong reference",
        )
        return frames[0]["item"].copy()


def verify(folder, row, arm):
    frames = row["trace"]
    check(
        1 <= len(frames) <= p.ACTION_LIMIT + 1
        and frames[0]["url"] == native32.FRONTEND + "/"
        and frames[0]["action"] == "start",
        "invalid start or action count",
    )
    for frame in frames:
        audit28.check_image(folder, frame["image"])
    tape = Tape(row, arm)
    decisions = replay33.Decisions(row["decisions"])
    report = {}
    try:
        run35.research(row["goal"], arm, tape, decisions, report)
    except wmreplay32.RecordedFailure:
        check(row["outcome"].startswith(("browser_", "invalid_")), "spurious abort")
    except ValueError as exc:
        check(row["outcome"] == "invalid_" + str(exc)[:100], "different exception")
    else:
        check(
            row["outcome"] == ("success" if row["host"]["success"] else "rejected"),
            "verdict changed",
        )
        check(frames[-1]["action"] == "submit", "missing final submission")
    check(
        tape.executed == len(row["operations"]) and tape.position == len(frames),
        "unbound operations",
    )
    check(report == row["verification"], "different gate or submission evidence")
    check(len(row["decisions"]) == decisions.used <= p.CALL_LIMIT, "unbound model calls")


def read(folder):
    events = trace.verify_journal(folder / "events.jsonl")
    check(
        [e["event"] for e in events] == ["run_started", "episode", "run_finished"]
        and events[-1]["payload"] == {"episodes": 1},
        "incomplete trial",
    )
    h, row = (e["payload"] for e in events[:2])
    if not isinstance(h, dict) or not isinstance(row, dict):
        raise ValueError("bad trial payload")
    panel, arm = h["panel"], h["arm"]
    check(arm in p.ARMS and panel in p.CASES and h["case"] in p.CASES[panel], "assignment")
    check(all(row[k] == v for k, v in h["case"].items()), "case changed")
    check(
        h["study"] == "R35"
        and h["engine"] == p.ENGINE
        and h["model"] == p.MODEL
        and h["thinking"] is False
        and h["context"] == 8192
        and len(h["digest"]) == 64,
        "unexpected local model",
    )
    check(
        h["files"] == run35.sources(arm) and h["assets"] == catalog31.MANIFEST,
        "different implementation or benchmark",
    )
    check(h["actions"] == p.ACTION_LIMIT and h["calls"] == p.CALL_LIMIT, "budget")
    for turn in row["decisions"]:
        check(turn["cost_micro"] == 0 and turn["served"] == p.MODEL, "nonlocal response")
    verify(folder, row, arm)
    return h, row, events[-1]["sha256"]


def repeat(root, folder, row, arm):
    halt = ""
    session_type, _ = run35.components(arm)
    with session_type(root, row["task"], evidence=folder / "replay-images") as live:
        for op in row["operations"]:
            try:
                getattr(live, op["op"])(*op["args"])
            except Exception as exc:
                halt = type(exc).__name__
                break
            original = row["trace"][op["start"] : op.get("end")]
            actual = live.trace[op["start"] :]

            def text_only(frames):
                return [{k: v for k, v in frame.items() if k != "image"} for frame in frames]

            if text_only(original) != text_only(actual):
                halt = "site_changed"
                break
        return wmreplay32.compare(
            row, dict(goal=live.goal, host=live.audit(), trace=live.trace, halt=halt)
        )


def execute(folder, root, chromium, tasks):
    if (folder / "replay.json").exists():
        raise FileExistsError(folder)
    h, row, digest = read(folder)
    check(chromium == h["chromium"], "different browser")
    spec = tasks[row["task"]]
    check(native32.local(spec["goal"]) == row["goal"], "request changed")
    refs = [native32.local(a) for a in spec["answers"]]
    replay34.coverage(row, refs)
    replay = repeat(root, folder, row, h["arm"])
    trace.write_json(folder / "replay.json", dict(journal=digest, replay=replay, references=refs))
    print(h["panel"], h["arm"], folder.name, replay["verdict_match"], flush=True)


def load(folder):
    h, row, digest = read(folder)
    data = json.loads((folder / "replay.json").read_text())
    check(data["journal"] == digest, "different replay")
    proof = data["replay"]
    check(proof == wmreplay32.compare(row, proof["actual"]), "replay modified")
    wmreplay32.verify_images(folder, proof["actual"])
    metrics = replay34.coverage(row, data["references"])
    extra = replay34.extra_metrics(row["trace"], set(data["references"]))
    check(extra.pop("extra") == metrics["replans"], "invalid extra search count")
    return (
        h,
        row,
        proof,
        dict(
            **metrics,
            **extra,
            **retrieval(row, h["arm"], metrics["replans"], extra["repeat"]),
            verification=row["verification"],
        ),
    )


def retrieval(row, arm, extras, repeats):
    links = native35.references(row["goal"])
    reads = [f["item"]["url"] for f in row["trace"] if f["action"] == "reference"]
    terms = [gate34.normalize(f["query"]) for f in row["trace"] if f["action"] == "search"]
    switches = sum(a != b for a, b in zip(terms, terms[1:], strict=False))
    expected = links[:2] if arm in (p.NEW, "no_replan35") else []
    check(reads == expected[: len(reads)], "unexpected reference visits")
    if row["trace"][-1]["action"] == "submit":
        check(reads == expected, "missing reference evidence")
    if arm != p.OLD:
        check(not repeats and extras <= 3, "adaptive search budget")
    if arm == "no_replan35":
        check(not extras and not switches, "unplanned static search")
    return dict(
        references=len(links),
        reads=len(reads),
        switches=switches,
        relation=row["verification"].get("relation", ""),
    )


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("directory", type=Path)
    cli.add_argument("--resume", action="store_true")
    args = cli.parse_args()
    os.environ.pop("DEEPSEEK_API_KEY", None)
    root = Path(os.environ["BROWSEROPS_WEBMALL_ROOT"])
    chromium = run.preflight()
    tasks = catalog31.tasks(root)
    for panel, arm, index, _ in p.registry():
        folder = run33.folder_for(args.directory, p.ENGINE, panel, arm, index)
        if args.resume and (folder / "replay.json").exists():
            load(folder)
            continue
        execute(folder, root, chromium, tasks)


if __name__ == "__main__":
    main()
