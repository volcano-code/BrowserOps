"""Evaluate a separate, post-hoc 32B submission review on fixed WebMall actions."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

import httpx

from browserops_agent import trace
from evals.miniwob import (
    adjudicate37,
    audit28,
    challenge36,
    external37,
    native37,
    rank37,
    replay34,
    replay37,
    run,
    run29,
    run33,
)
from evals.miniwob import panels37 as p

check = replay37.check


def jobs(root, only=None):
    for panel, arm, i, _ in p.registry():
        if arm not in (p.OLD, p.NEW) or only and only != arm:
            continue
        folder = run33.folder_for(root, p.ENGINE, panel, arm, i)
        head, row, digest = replay37.read(folder)
        check(
            row["operations"][-1]["op"] == "submit" and row["trace"][-1]["action"] == "submit",
            "missing native submission",
        )
        meta = dict(
            study="R37-posthoc",
            original=digest,
            arm=arm,
            task=row["task"],
            model=p.LARGE,
            digest=p.R1,
            chromium=head["chromium"],
            files=run29.hashes(
                "checkpoint37.py",
                "adjudicate37.py",
                "external37.py",
                "replay37.py",
                "challenge36.py",
            ),
        )
        yield folder, root / "review" / panel / arm / str(i), meta, row


def review(row, client=None, record=None):
    calls = []

    def ask(req):
        if record is None:
            response = external37.ask(client, req, "r1")
        else:
            check(len(calls) < len(record), "missing decision")
            response = record[len(calls)]["response"]
        options = response["options"]
        check(
            response["model"] == p.LARGE
            and options["num_ctx"] == 2048
            and options["temperature"] == 0
            and options["num_predict"] == 16
            and 0 <= response["input"] < 2048
            and 0 < response["output"] <= 16,
            "review identity",
        )
        calls.append(dict(request=req, response=response))
        return response["content"] if response["stop"] == "stop" else ""

    observed = [f["item"] for f in row["trace"] if f["action"] == "inspect"]
    remaining = p.CALL_LIMIT - len(row["decisions"])
    result = adjudicate37.decide(row["goal"], row["verification"], observed, remaining, ask)
    check(len(calls) <= remaining and (record is None or record == calls), "unbound decisions")
    check(set(result["urls"]) <= {x["url"] for x in observed}, "unobserved URL")
    return result, calls


def collect(root, webmall, arm, client):
    chrome = run.preflight()
    for _, dest, meta, row in jobs(root, arm):
        if (dest / "events.jsonl").exists():
            continue
        check(chrome == meta["chromium"], "browser changed")
        external37.check(client, "r1")
        result, calls = review(row, client)
        external37.check(client, "r1")
        with native37.Session(webmall, row["task"], evidence=dest / "images") as live:
            check(live.goal == row["goal"], "task changed")
            for op in row["operations"][:-1]:
                getattr(live, op["op"])(*op["args"])
                challenge36.same(live.trace[op["start"] :], row["trace"][op["start"] : op["end"]])
            challenge36.same(live.trace, row["trace"][:-3])
            live.submit(result["urls"])
            data = dict(trace=live.trace, host=live.audit(), decision=result, calls=calls)
        journal = trace.RunJournal(dest)
        journal.append("run_started", meta)
        journal.append("run_finished", data)
        print(meta["arm"], meta["task"], len(calls), result["invalid"], flush=True)


def audit(root):
    rows = []
    for folder, dest, meta, row in jobs(root):
        first, last = trace.verify_journal(dest / "events.jsonl")
        check(
            first["event"] == "run_started"
            and first["payload"] == meta
            and last["event"] == "run_finished",
            "review journal",
        )
        data = last["payload"]
        if not isinstance(data, dict):
            raise ValueError("review payload")
        result, calls = review(row, record=data["calls"])
        check(result == data["decision"], "decision changed")
        frames = data["trace"]
        for f in frames:
            audit28.check_image(dest, f["image"])
        challenge36.same(frames[:-3], row["trace"][:-3])
        check(
            [f["action"] for f in frames[-3:]] == ["open_answer", "fill_answer", "submit"]
            and frames[-2]["text"]
            == data["host"]["submitted"]
            == ("###".join(result["urls"]) or "Done"),
            "invalid submission",
        )
        refs = json.loads((folder / "replay.json").read_text())["references"]
        rows.append(
            dict(
                arm=meta["arm"],
                task=row["task"],
                panel=dest.parents[1].name,
                before=replay34.coverage(row, refs),
                after=replay34.coverage(data, refs),
                actions=len(frames) - 1,
                calls=len(calls),
                decision=result,
                input=sum(c["response"]["input"] for c in calls),
                output=sum(c["response"]["output"] for c in calls),
            )
        )
    check(len(rows) == 14, "review size")
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--score", action="store_true")
    parser.add_argument("--arm", choices=(p.OLD, p.NEW))
    args = parser.parse_args()
    if args.score:
        path = args.root / "review.json"
        if path.exists():
            raise FileExistsError(path)
        trace.write_json(path, audit(args.root))
    else:
        url = rank37.endpoint("BROWSEROPS_R1_PORT", 11434)
        with httpx.Client(base_url=url, timeout=600, trust_env=False) as client:
            collect(args.root, Path(os.environ["BROWSEROPS_WEBMALL_ROOT"]), args.arm, client)


if __name__ == "__main__":
    main()
