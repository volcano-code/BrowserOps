"""Reconstruct R34 prompts, logical operations and verification; replay in fresh Chromium."""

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
    replay33,
    run,
    run33,
    run34,
    wmreplay32,
)
from evals.miniwob import panels34 as p

check = replay33.check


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
    tape = replay33.Tape(row, arm)
    decisions = replay33.Decisions(row["decisions"])
    report = {}
    try:
        run34.research(row["goal"], arm, tape, decisions, report)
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
        h["study"] == "R34"
        and h["engine"] == p.ENGINE
        and h["model"] == p.MODEL
        and h["thinking"] is False
        and h["context"] == 8192
        and len(h["digest"]) == 64,
        "unexpected local model",
    )
    check(
        h["files"] == run34.sources(arm) and h["assets"] == catalog31.MANIFEST,
        "different implementation or benchmark",
    )
    check(h["actions"] == p.ACTION_LIMIT and h["calls"] == p.CALL_LIMIT, "budget")
    for turn in row["decisions"]:
        check(turn["cost_micro"] == 0 and turn["served"] == p.MODEL, "nonlocal response")
    verify(folder, row, arm)
    return h, row, events[-1]["sha256"]


def extra_metrics(frames, refs):
    """Count extra listings without any *new* reference. Only used after grading."""
    sites, seen, queries = set(), set(), set()
    barren = repeat = empty_gain = extra = 0
    for f in frames:
        if f["action"] not in ("search", "next_page"):
            continue
        site = f["shop"]
        if f["action"] == "search":
            key = (site, gate34.normalize(f["query"]))
            repeat += int(key in queries)
            queries.add(key)
        batch = {r["url"] for r in f["items"]}
        if site in sites:
            extra += 1
            barren += int(not ((batch - seen) & refs))
            empty_gain += int(not (batch - seen))
        sites.add(site)
        seen.update(batch)
    return dict(barren=barren, repeat=repeat, no_new_urls=empty_gain, extra=extra)


def coverage(row, required):
    """Validate two distinct metrics. The official URL checkpoint uses substring
    matching, so one variant can be credited for another with a shorter slug.
    Keep its score intact and separately verify exact visits, submissions and success.
    """
    refs = set(required)
    check(len(refs) == len(required) and refs, "empty or duplicated answer set")
    seen = {f["url"].rstrip("/") for f in row["trace"]}
    credited = {ref for ref in refs if any(ref in url for url in seen)}
    host = row["host"]
    submitted = set(host["submitted"].split("###"))
    correct = len(refs & submitted)
    official = (0.8 * correct + 0.2 * len(credited)) / len(refs)
    exact = (0.8 * correct + 0.2 * len(refs & seen)) / len(refs)
    check(abs(host["score"] - official) < 1e-9, "upstream score mismatch")
    check(host["visited_count"] == len(refs & seen), "exact visit count")
    # The R33 validator checks exact URL semantics. Give it the exact metric
    # in a separate projection without changing the sealed host evidence.
    exact_row = dict(row, host=dict(host, score=exact))
    metrics = replay33.coverage(exact_row, required)
    return dict(**metrics, exact_score=exact, prefix_credits=len(credited - seen))


def execute(folder, root, chromium, tasks):
    if (folder / "replay.json").exists():
        raise FileExistsError(folder)
    h, row, digest = read(folder)
    check(chromium == h["chromium"], "different browser")
    spec = tasks[row["task"]]
    check(native32.local(spec["goal"]) == row["goal"], "request changed")
    refs = [native32.local(a) for a in spec["answers"]]
    coverage(row, refs)
    replay = replay33.repeat(root, folder, row)
    trace.write_json(folder / "replay.json", dict(journal=digest, replay=replay, references=refs))
    print(h["panel"], h["arm"], folder.name, replay["verdict_match"], flush=True)


def load(folder):
    h, row, digest = read(folder)
    data = json.loads((folder / "replay.json").read_text())
    check(data["journal"] == digest, "different replay")
    proof = data["replay"]
    check(proof == wmreplay32.compare(row, proof["actual"]), "replay modified")
    wmreplay32.verify_images(folder, proof["actual"])
    metrics = coverage(row, data["references"])
    extra = extra_metrics(row["trace"], set(data["references"]))
    check(extra.pop("extra") == metrics["replans"], "invalid extra search count")
    if h["arm"] in (p.NEW, "no_verify34"):
        check(not extra["repeat"] and metrics["replans"] <= 2, "gate invariant")
    return h, row, proof, dict(**metrics, **extra, verification=row["verification"])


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
