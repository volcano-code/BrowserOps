"""Reconstruct all four arms from journals, score exact URL sets and audit the predictor."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from statistics import fmean

from browserops_agent import trace
from evals.miniwob import agency39, audit38, fit38, fit39, panel39, run39, value39

check = panel39.check
ARMS = (*panel39.CONTROLS, *agency39.ARMS)


def training(path):
    if (
        hashlib.sha256(path.read_bytes()).hexdigest()
        != "50345fe4fc4fa58c132a01d05590c42fd617dbf777ba92b840e37927125affee"
    ):
        raise ValueError("unregistered training data")
    data = json.loads(path.read_bytes())
    check(data["history"] == [audit38.FIT_SHA, fit39.HISTORY], "wrong training period")
    rebuilt = fit38.build(data["samples"])
    check(
        all(rebuilt[k] == data[k] for k in rebuilt) and rebuilt["model"] == value39.MODEL,
        "training drift",
    )
    return rebuilt["summary"]


def record(folder, case, answers) -> dict:
    if folder.name in panel39.CONTROLS:
        return audit38.record(folder, case, answers, panel39.assets(), panel39.LOCK)
    h, row, digest, counts = run39.confirmed(folder, case, answers)
    turns = row["decisions"]
    flags = row["verification"]
    sent = row["host"]["submitted"]
    urls = sent.split("###") if sent not in ("", "Done") else []
    check(turns and turns[0]["stage"] == "plan", "unplanned trial")
    shared = sum(t["shared"] for t in turns)
    check(not shared or folder.name == agency39.FREE, "reused full decisions")
    stages = [t["stage"] for t in turns]
    frames = row["trace"]
    return dict(
        id=case["id"],
        family=case["family"],
        arm=h["arm"],
        journal=digest,
        engine=h["engine"],
        chromium=h["chromium"],
        goal=row["goal"],
        trace=frames,
        refs=answers,
        submitted=urls,
        verification=flags,
        decisions=turns,
        outcome=row["outcome"],
        **counts,
        actions=len(frames) - 1,
        calls=len(turns) - shared,
        shared=shared,
        invalid=sum(bool(t.get("error")) for t in turns),
        aborted=int(row["outcome"].startswith(("invalid_", "browser_"))),
        stores_complete=int(counts["shops"] == 4),
        input_tokens=sum(t["input_tokens"] for t in turns),
        output_tokens=sum(t["output_tokens"] for t in turns),
        plans=stages.count("plan"),
        revisions=stages.count("revise"),
        challenges=stages.count("challenge"),
        commits=stages.count("submit"),
        references=sum(f["action"] == "reference" for f in frames),
        blocked=sum(not f["executed"] for f in flags["forecasts"]),
        probes=audit38.probes(row, set(answers), set(urls)),
    )


def group(rows):
    groups = {a: [r for r in rows if r["arm"] == a] for a in ARMS}
    return dict(
        totals={a: audit38.aggregate(v) for a, v in groups.items()},
        paired={
            a: audit38.compare(groups[agency39.NEW], v)
            for a, v in groups.items()
            if a != agency39.NEW
        },
    )


def evaluate(rows, prior):
    probes = [e for r in rows if r["arm"] == agency39.FREE for e in r["probes"]]

    def stats(events):
        return dict(n=len(events), **{k: sum(e[k] for e in events) for k in fit38.HEADS})

    brier = {}
    for k in fit38.HEADS:
        if probes:
            brier[k] = dict(
                model=fmean((e["prediction"][k] - e[k]) ** 2 for e in probes),
                constant=fmean((prior[k] / prior["n"] - e[k]) ** 2 for e in probes),
            )
    return dict(
        all=stats(probes),
        allowed=stats([e for e in probes if e["allow"]]),
        blocked=stats([e for e in probes if not e["allow"]]),
        brier=brier,
    )


def audit(root):
    fit = training(root / "train.json")
    cases, gold = panel39.load(root)
    rows = [record(root / "runs" / c["id"] / a, c, gold[c["id"]]) for c in cases for a in ARMS]
    check(
        len(list((root / "runs").rglob("events.jsonl")))
        == len(rows)
        == len({r["journal"] for r in rows})
        == 80,
        "trial allocation",
    )
    check(
        all(
            r["engine"] == rows[0]["engine"]
            and r["chromium"] == rows[0]["chromium"]
            and r["replay"]
            for r in rows
        ),
        "unmatched execution",
    )
    sections = {"all": group(rows), "webmall": group([r for r in rows if r["family"] != "wdc"])}
    for family in ("literal", "compatible", "substitute", "wdc"):
        sections[family] = group([r for r in rows if r["family"] == family])
    return dict(
        rows=rows,
        sections=sections,
        fit=fit,
        probes={
            k: evaluate([r for r in rows if (r["family"] == "wdc") == flag], fit["all"])
            for k, flag in (("webmall", False), ("wdc", True))
        },
    )


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("directory", type=Path)
    cli.add_argument("--verify", action="store_true")
    args = cli.parse_args()
    result = audit(args.directory)
    path = args.directory / "summary.json"
    if args.verify or path.exists():
        check(result == json.loads(path.read_bytes()), "changed summary")
    else:
        trace.write_json(path, result)
    print(json.dumps(result["sections"], indent=2))


if __name__ == "__main__":
    main()
