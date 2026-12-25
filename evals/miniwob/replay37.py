"""Rebuild the WebMall policy from sealed decisions and vectors, then replay in Chromium."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from browserops_agent import trace
from evals.miniwob import (
    audit28,
    catalog31,
    native32,
    native33,
    native35,
    native37,
    rank37,
    replay33,
    replay34,
    run,
    run33,
    run37,
    wmreplay32,
)
from evals.miniwob import panels37 as p

check = replay33.check


class Tape(replay33.Tape):
    """Bind each inspection to a previously observed card, including archived pages."""

    def reference(self, url):
        check(url in native35.references(self.row["goal"])[:2], "unbound reference")
        frames = self._span("reference", [url])
        check(
            len(frames) == 1
            and frames[0]["action"] == "reference"
            and frames[0]["item"]["url"] == url == frames[0]["url"].rstrip("/")
            and url.startswith(native32.SHOPS[frames[0]["shop"]] + "/"),
            "wrong reference",
        )
        return frames[0]["item"].copy()

    def inspect(self, shop, index):
        pages = [
            f
            for f in self.row["trace"][: self.position]
            if f["action"] in ("search", "next_page") and f["shop"] == shop
        ]
        check(type(index) is int and index >= 0 and bool(pages), "unbound inspection")
        listing, position = divmod(index, native33.LIMIT)
        check(listing <= len(pages), "unseen page")
        # 0 refers to the latest observed page. Numbered pages start at one.
        source = pages[listing - 1]
        check(position < len(source["items"]), "unseen slot")
        start = self.position
        item = super().inspect(shop, index)
        if self.position == start + 2:
            back = self.row["trace"][start]
            check(back["shop"] == shop and back["url"] == source["url"], "wrong return listing")
        else:
            check(self.row["trace"][start - 1]["url"] == source["url"], "missing return")
        check(source["items"][position]["url"] == item["url"], "different product")
        return item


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
    with rank37.capture(row["vectors"], replay=True):
        try:
            run37.research(row["goal"], arm, tape, decisions, report)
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
    check(report == row["verification"], "different retrieval or submission evidence")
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
        h["study"] == "R37"
        and h["engine"] == p.ENGINE
        and h["model"] == p.MODEL
        and h["digest"] == p.DIGEST
        and h["embed"] == rank37.DIGEST
        and h["thinking"] is False
        and h["context"] == 8192,
        "unexpected local model",
    )
    check(
        h["files"] == run37.sources() and h["assets"] == catalog31.MANIFEST,
        "different implementation or benchmark",
    )
    check(h["actions"] == p.ACTION_LIMIT and h["calls"] == p.CALL_LIMIT, "budget")
    for turn in row["decisions"]:
        check(turn["cost_micro"] == 0 and turn["served"] == h["model"], "nonlocal response")
    verify(folder, row, arm)
    return h, row, events[-1]["sha256"]


def repeat(root, folder, row):
    halt = ""
    with native37.Session(root, row["task"], evidence=folder / "replay-images") as live:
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
    replay = repeat(root, folder, row)
    trace.write_json(folder / "replay.json", dict(journal=digest, replay=replay, references=refs))
    print(h["panel"], h["arm"], folder.name, replay["verdict_match"], flush=True)


def load(folder):
    h, row, digest = read(folder)
    data = json.loads((folder / "replay.json").read_text())
    check(data["journal"] == digest, "different replay")
    proof = data["replay"]
    check(proof == wmreplay32.compare(row, proof["actual"]), "replay modified")
    wmreplay32.verify_images(folder, proof["actual"])
    refs = data["references"]
    metrics = replay34.coverage(row, refs)
    extra = replay34.extra_metrics(row["trace"], set(refs))
    check(extra.pop("extra") == metrics["replans"], "invalid extra search count")
    check(not extra["repeat"] and metrics["replans"] <= 3, "extra search limit")
    return h, row, proof, dict(**metrics, **extra, verification=row["verification"]), refs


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
