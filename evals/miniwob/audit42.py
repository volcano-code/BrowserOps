"""Rebuild strict outcomes, candidate calibration and matched component comparisons offline."""

from __future__ import annotations

import argparse
import csv
import io
import json
import math
from collections import Counter
from pathlib import Path

from browserops_agent import trace
from evals.miniwob import audit38, audit41, quality39, train42
from evals.miniwob import run42 as r

SUMS = (
    "strict",
    "required",
    "visible",
    "opened",
    "correct",
    "wrong",
    "actions",
    "actual",
    "shared",
    "invalid",
    "input_tokens",
    "output_tokens",
    "challenge_calls",
    "reviewed",
    "rejected_by_review",
    "auto_accept",
    "auto_wrong",
    "pre_reject",
    "pre_reject_gold",
    "top1",
    "top5",
    "rankable",
)
PINS = {
    "inventory.json": "392983072681a44b28a018a3b3ad3b92ca77f2742267574f496026033934d68b",
    "live.json": "206afa929a3525a89c96080b6e0bbc314ba63716038977125bc85afbc7f49049",
    "catalog.json": r.CATALOG,
}
check = r.check


def inspect_panel(root):
    path = root / "panel"
    check(all(r.p.sha(path / k) == v for k, v in PINS.items()), "changed catalogue")
    catalog = json.loads((path / "catalog.json").read_bytes())
    inventory = json.loads((path / "inventory.json").read_bytes())
    live = json.loads((path / "live.json").read_bytes())
    dev = (root / "model/development.json").read_bytes()
    import hashlib

    from browserops_agent import entity42

    weights = json.loads(entity42.WEIGHTS.read_bytes())
    check(
        weights["training"] == hashlib.sha256(dev).hexdigest()
        and weights["embedding"] == r.rank37.DIGEST,
        "training provenance",
    )
    seen = set()
    for group, pairs in json.loads(dev).items():
        names = {quality39.norm(t) for pair in pairs for t in pair}
        check(not seen.intersection(names), "training split overlap: " + group)
        seen.update(names)
    check(
        len(catalog) == 1800
        and not seen.intersection(quality39.norm(x["title"]) for x in catalog.values()),
        "development title reuse",
    )
    counts = Counter()
    mall = []
    for _, c, g in r.assignments(root):
        counts[c["family"]] += 1
        if c["family"] == "literal":
            mall.append((c, g))
        else:
            check((len(g) > 1) == (c["family"] == "multi"), "family drift")
            r.Offline(root, c, g)
    check(counts == dict(single=32, multi=16, literal=6), "assignment counts")
    urls = set()
    for (_, g), batch in zip(mall, inventory, strict=True):
        check(set(g) <= {x["url"] for x in batch}, "wrong shop")
        for v in batch:
            u = v["url"]
            obs = live[u]
            check(
                not v["prior"]
                and u not in urls
                and obs["status"] == 200
                and obs["price"] == v["price"]
                and quality39.norm(obs["title"]) == quality39.norm(v["name"]),
                "page drift",
            )
            urls.add(u)
    check(urls == set(live) and len(live) == 17, "missing shop page")


def ranking(row, gold):
    log = row["verification"]
    ranked = log.get("controller") == "entity42"
    pool = log["pool"] if ranked else []
    probs = [v["probability"] for v in pool]
    check(all(0 <= p <= 1 for p in probs) and probs == sorted(probs, reverse=True), "ranking")
    keys = [x["url"] for x in pool]
    check(len(keys) == len(set(keys)), "duplicate candidate")
    scored = [(x["probability"], int(x["url"] in gold)) for x in pool]
    order = [i for i, u in enumerate(keys, 1) if u in gold]
    reject = [x["url"] for x in pool if x["action"] == "reject"]
    opened = [f["item"]["url"] for f in row["trace"] if f["action"] == "inspect"]
    auto = [
        u
        for i, u in enumerate(opened, 1)
        if log["checks"].get(f"r{i}", {}).get("action") == "accept"
    ]
    if ranked:
        check(not set(reject).intersection(opened) and set(opened) <= set(keys), "review mismatch")
    return dict(
        rankable=ranked,
        top1=int(1 in order),
        top5=sum(i <= 5 for i in order),
        rr=1 / order[0] if order else 0.0,
        auto_accept=len(auto),
        auto_wrong=len(set(auto) - set(gold)),
        pre_reject=len(reject),
        pre_reject_gold=len(set(reject) & set(gold)),
    ), scored


def record(root, group, c, g, arm):
    h, row, key, counts = r.confirmed(root / "runs" / c["id"] / arm, group, c, g)
    turns = row["decisions"]
    shared = sum(t["shared"] for t in turns)
    check((not shared or arm in r.ARMS[2:]) and turns[0]["stage"] == "plan", "decision leakage")
    stats, scored = ranking(row, g)
    log = row["verification"]
    check(
        (log.get("controller") == "entity42") == (arm != r.OLD and c["family"] != "literal"),
        "unexpected path",
    )
    return dict(
        id=c["id"],
        family=c["family"],
        arm=arm,
        ablation=len(r.arms_for(c)) > 2,
        **counts,
        **audit41.diagnostics(row, g),
        **stats,
        actions=len(row["trace"]) - 1,
        actual=len(turns) - shared,
        shared=shared,
        invalid=sum(bool(t.get("error")) for t in turns),
        input_tokens=sum(t["input_tokens"] for t in turns),
        output_tokens=sum(t["output_tokens"] for t in turns),
        journal=key,
        engine=h["engine"],
        chromium=h["chromium"],
    ), scored


def section(rows, arms):
    by_arm = {arm: [row for row in rows if row["arm"] == arm] for arm in arms}
    metrics = {}
    for arm, batch in by_arm.items():
        check(len(batch) == len({x["id"] for x in batch}) > 0, "unmatched arm")
        totals = {k: sum(x[k] for x in batch) for k in SUMS}
        n = totals["rankable"]
        metrics[arm] = dict(
            n=len(batch), **totals, mrr=math.fsum(x["rr"] for x in batch) / n if n else None
        )
    paired = {k: audit38.compare(by_arm[r.NEW], v) for k, v in by_arm.items() if k != r.NEW}
    return dict(totals=metrics, paired=paired)


def audit(root):
    inspect_panel(root)
    rows = []
    panel = []
    subset = {arm: [] for arm in r.ARMS[1:]}
    for group, c, g in r.assignments(root):
        for arm in r.arms_for(c):
            row, scored = record(root, group, c, g, arm)
            rows.append(row)
            if arm == r.NEW:
                panel.extend(scored)
            if row["ablation"] and arm != r.OLD:
                subset[arm].extend(scored)
    for name in ("events.jsonl", "replay.json"):
        check(len(list((root / "runs").rglob(name))) == len(rows) == 204, "trial count")
    check(
        len({v["journal"] for v in rows}) == 204
        and all(
            v["engine"] == rows[0]["engine"] and v["chromium"] == rows[0]["chromium"] for v in rows
        ),
        "engine mismatch",
    )
    sections = {
        "panel": section(rows, r.ARMS[:2]),
        "identity": section([v for v in rows if v["family"] != "literal"], r.ARMS[:2]),
        "ablation": section([v for v in rows if v["ablation"]], r.ARMS),
    }
    for kind in ["single", "multi", "literal"]:
        sections[kind] = section([v for v in rows if v["family"] == kind], r.ARMS[:2])
    # Candidate frequencies differ from the development hard-negative mix.
    calibration = {k: train42.metrics(v) for k, v in subset.items()}
    return dict(
        rows=rows,
        sections=sections,
        calibration=calibration,
        candidate_panel=train42.metrics(panel),
    )


def export(rows):
    out = io.StringIO()
    fields = ["id", "family", "arm", "ablation", "route", "rr", *SUMS, "journal"]
    writer = csv.DictWriter(out, fieldnames=fields, extrasaction="ignore")
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue().encode("utf-8-sig")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    parser.add_argument("--verify", action="store_true")
    args = parser.parse_args()
    data = audit(args.directory)
    summary = args.directory / "summary.json"
    table = args.directory / "trials.csv"
    if args.verify or summary.exists() or table.exists():
        check(
            json.loads(summary.read_bytes()) == data and table.read_bytes() == export(data["rows"]),
            "changed report",
        )
    else:
        trace.write_json(summary, data)
        table.write_bytes(export(data["rows"]))
    print(json.dumps(data["sections"], indent=2))


if __name__ == "__main__":
    main()
