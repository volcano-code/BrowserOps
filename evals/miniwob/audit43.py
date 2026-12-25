"""Audit matched final submissions, including recoveries, regressions and false additions."""

from __future__ import annotations

import argparse
import csv
import io
import json
from collections import Counter
from pathlib import Path

from browserops_agent import strategy43
from evals.miniwob import audit38, train43, wdc38
from evals.miniwob import run43 as r


def sent(row):
    text = row["host"]["submitted"]
    return set() if text == "Done" else set(text.split("###"))


def prefix(row):
    stop = row["operations"][-1]
    r.check(stop["op"] == "submit", "incomplete operations")
    return (
        row["trace"][: stop["start"]],
        row["operations"][:-1],
        row["vectors"],
        row["verification"]["pool"],
        row["verification"]["challenge"],
        [(d["stage"], d["input_sha"], d["reply"]) for d in row["decisions"]],
    )


def records(root, group, c, g):
    base = root / "runs" / c["id"]
    parent = r.run38.read(base / r.OLD)[1]
    history = prefix(parent)
    original = sent(parent)
    gold = set(g)
    for arm in r.ARMS:
        h, row, digest, stats = r.confirmed(base / arm, group, c, g)
        turns = row["decisions"]
        r.check(
            all(x["shared"] == (arm != r.OLD) for x in turns) and prefix(row) == history,
            "unmatched evidence",
        )
        log = row["verification"]
        r.check(log["controller"] == (r.OLD if arm == r.OLD else r.NEW), "unexpected controller")
        submitted = sent(row)
        adds = submitted - original
        drops = original - submitted
        opened = [f["item"]["url"] for f in row["trace"] if f["action"] == "inspect"]
        uncertain = {
            u for i, u in enumerate(opened, 1) if log["challenge"].get(f"r{i}") == "unknown"
        }
        r.check(adds <= uncertain, "overrode explicit rejection")
        yield dict(
            id=c["id"],
            family=c["family"],
            arm=arm,
            objective=strategy43.objective(c["goal"]),
            rule=log.get("task_policy", {}).get("rule", "review"),
            **stats,
            unknown_gold=len(gold & uncertain),
            missed_open=stats["opened"] - stats["correct"],
            recovered=len(adds & gold),
            added_wrong=len(adds - gold),
            lost=len(drops & gold),
            prevented=len(drops - gold),
            abstained=int(not submitted),
            actual=sum(not t["shared"] for t in turns),
            shared=sum(t["shared"] for t in turns),
            input_tokens=sum(t["input_tokens"] for t in turns),
            output_tokens=sum(t["output_tokens"] for t in turns),
            journal=digest,
            model=h["engine"]["model"],
        )


def ratio(n, d):
    return round(n / d, 6) if d else None


def metrics(rows):
    fields = (
        "required",
        "visible",
        "opened",
        "correct",
        "wrong",
        "strict",
        "unknown_gold",
        "missed_open",
        "recovered",
        "added_wrong",
        "lost",
        "prevented",
        "abstained",
        "actual",
        "shared",
        "input_tokens",
        "output_tokens",
    )
    totals = {k: sum(x[k] for x in rows) for k in fields}
    good, extra, n = (totals[k] for k in ("correct", "wrong", "required"))
    return dict(
        n=len(rows),
        **totals,
        precision=ratio(good, good + extra),
        recall=ratio(good, n),
        f1=ratio(2 * good, n + good + extra),
        rules=dict(Counter(x["rule"] for x in rows)),
    )


def audit(root):
    data = json.loads((root / "model/development.json").read_bytes())
    r.check(len(data) == 72 and train43.fit(data) == strategy43.load(), "unreproducible task model")
    r.check(
        json.loads((root / "model/validation.json").read_bytes()) == train43.validation(data),
        "validation changed",
    )
    rows = [row for group, c, g in r.assignments(root) for row in records(root, group, c, g)]
    r.check(
        len(rows) == 48 * len(r.ARMS) and len({x["journal"] for x in rows}) == len(rows),
        "trial count",
    )
    by = {a: [x for x in rows if x["arm"] == a] for a in r.ARMS}
    report = dict(
        totals={a: metrics(batch) for a, batch in by.items()},
        paired={a: audit38.compare(by[r.NEW], by[a]) for a in by if a != r.NEW},
        strata={
            key: {
                a: metrics([x for x in batch if key in (x["objective"], x["family"])])
                for a, batch in by.items()
            }
            for key in (*strategy43.OBJECTIVES, "single", "multi")
        },
    )
    stream = io.StringIO()
    writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
    writer.writeheader()
    writer.writerows(rows)
    return {
        "summary.json": wdc38._encode(report),
        "trials.csv": stream.getvalue().encode("utf-8-sig"),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    for name, content in audit(args.root).items():
        path = args.root / name
        if args.check:
            r.check(path.read_bytes() == content, "summary mismatch")
        else:
            path.write_bytes(content)
