"""Recompute native decisions and replay the same safe operations in fresh stores."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path

from browserops_agent import trace
from evals.miniwob import native32, replay30, research31, run, search32, wmrun32

check = wmrun32.check


class RecordedFailure(Exception):
    pass


class Transcript:
    """Expose only recorded public observations while rebuilding each request."""

    def __init__(self, row, arm):
        self.arm = arm
        self.row = row
        self.used = 0
        self.executed = 0
        self.position = 1

    def ask(self, stage, task, data, fields):
        entry = self.row["steps"][self.used]
        self.used += 1
        req = search32.request(self.arm, stage, task, data, fields)
        check(
            entry["stage"] == stage
            and entry["data"] == data
            and entry["fields"] == fields
            and replay30.sha([req.messages, req.response_schema]) == entry["request_sha256"],
            "decision context changed",
        )
        if "reply" not in entry:
            check(self.row["outcome"].startswith("gateway_"), "missing response")
            raise RecordedFailure
        return research31.parse(entry["reply"], fields)

    def _span(self, name, args):
        op = self.row["operations"][self.executed]
        self.executed += 1
        check(
            op["op"] == name and op["args"] == args and self.position == op["start"],
            "unbound model action",
        )
        if "end" not in op:
            self.position = len(self.row["trace"])
            raise RecordedFailure
        portion = self.row["trace"][self.position : op["end"]]
        self.position = op["end"]
        return portion

    def search(self, shop, term):
        rows = self._span("search", [shop, term])
        check(
            [r["action"] for r in rows] == ["open_shop", "fill_search", "search"], "invalid search"
        )
        last = rows[-1]
        check(
            last["shop"] == shop
            and last["query"] == term
            and last["url"].startswith(native32.SHOPS[shop] + "/"),
            "different store or phrase",
        )
        return last["items"]

    def inspect(self, shop, index):
        rows = self._span("inspect", [shop, index])
        check(
            [r["action"] for r in rows] in (["inspect"], ["return_results", "inspect"]),
            "invalid inspection",
        )
        last = rows[-1]
        check(
            last["shop"] == shop
            and last["index"] == index
            and last["url"].rstrip("/") == last["item"]["url"],
            "different listing",
        )
        return last["item"]

    def submit(self, urls):
        rows = self._span("submit", [urls])
        check(
            [r["action"] for r in rows] == ["open_answer", "fill_answer", "submit"],
            "invalid submission",
        )
        expected = "###".join(urls) or "Done"
        check(rows[1]["text"] == expected == self.row["host"]["submitted"], "wrong submission")


def verify(row, arm):
    check(
        row["trace"][0]["action"] == "start" and row["trace"][0]["url"] == native32.FRONTEND + "/",
        "wrong start",
    )
    tape = Transcript(row, arm)
    try:
        search32.research(row["goal"], arm, tape, tape.ask)
    except RecordedFailure:
        check(row["outcome"] not in ("success", "rejected"), "incomplete trajectory")
    except ValueError as exc:
        check(row["outcome"] == "ValueError: " + str(exc)[:160], "different failure")
    else:
        check(
            row["outcome"] == ("success" if row["host"]["success"] else "rejected"), "wrong verdict"
        )
    check(
        tape.executed == len(row["operations"])
        and tape.used == len(row["steps"])
        and tape.position == len(row["trace"]),
        "extra operations",
    )


def compare(row, live):
    diffs = []
    if row["goal"] != live["goal"]:
        diffs.append("goal")
    if row["host"] != live["host"]:
        diffs.append("host")
    if len(row["trace"]) != len(live["trace"]):
        diffs.append("length")
    for i, (a, b) in enumerate(zip(row["trace"], live["trace"], strict=False)):
        if a["image"] != b["image"]:
            diffs.append(f"image:{i}")
        if {k: v for k, v in a.items() if k != "image"} != {
            k: v for k, v in b.items() if k != "image"
        }:
            diffs.append(f"action:{i}")
    if live.get("halt"):
        diffs.append("halt")
    return dict(
        task=row["task"],
        seed=row["seed"],
        actual=live,
        differences=diffs,
        verdict_match=not any(not d.startswith("image:") for d in diffs),
    )


def replay(directory, root):
    output = directory / "replay.json"
    if output.exists():
        raise FileExistsError(output)
    h, rows, digest = wmrun32.read(directory)
    check(h["chromium"] == run.preflight(), "different browser")
    cases = []
    for row in rows:
        verify(row, h["strategy"])
        halt = ""
        with native32.Session(root, row["task"], evidence=directory / "replay-images") as session:
            for op in row["operations"]:
                try:
                    getattr(session, op["op"])(*op["args"])
                except Exception as exc:
                    halt = type(exc).__name__
                    break
                a, b = row["trace"][op["start"] : op.get("end")], session.trace[op["start"] :]
                if [{k: v for k, v in frame.items() if k != "image"} for frame in a] != [
                    {k: v for k, v in frame.items() if k != "image"} for frame in b
                ]:
                    halt = "site_changed"
                    break
            cases.append(
                compare(
                    row,
                    dict(goal=session.goal, trace=session.trace, host=session.audit(), halt=halt),
                )
            )
        print(row["task"], cases[-1]["verdict_match"], flush=True)
    trace.write_json(output, dict(journal_sha256=digest, cases=cases))


def verify_images(directory, live):
    for frame in live["trace"]:
        digest = frame["image"]
        check(
            isinstance(digest, str)
            and len(digest) == 64
            and all(letter in "0123456789abcdef" for letter in digest),
            "invalid replay image",
        )
        path = directory / "replay-images" / (digest + ".png")
        check(
            path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == digest,
            "missing or changed replay frame",
        )


def load(directory):
    h, rows, digest = wmrun32.read(directory)
    result = json.loads((directory / "replay.json").read_text())
    check(result["journal_sha256"] == digest, "incorrect native replay")
    for row, c in zip(rows, result["cases"], strict=True):
        verify(row, h["strategy"])
        verify_images(directory, c["actual"])
        check(c == compare(row, c["actual"]), "replay changed")
    return h, rows, result["cases"]


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("directory", type=Path)
    replay(cli.parse_args().directory, Path(os.environ["BROWSEROPS_WEBMALL_ROOT"]))
