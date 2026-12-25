"""Offline reconstruction of the 2 x 2 matched panel and the separate failure retest."""

from __future__ import annotations

import argparse
import csv
import io
import json
from pathlib import Path

from browserops_agent import trace
from evals.miniwob import audit38, native35, panels38, quality39, wdc38
from evals.miniwob import run40 as r

SUMS = (
    "strict",
    "required",
    "visible",
    "opened",
    "correct",
    "wrong",
    "actions",
    "replans",
    "calls",
    "shared",
    "invalid",
    "input_tokens",
    "output_tokens",
    "empty",
)
CHECKS = {
    "inventory.json": "4ea67fc11432c1a60f5a5c0c4fd5f1e02021925072bffbf4ad2b66f008fbf2ce",
    "live.json": "2049d09548e3fec3af183382b494cd77c77f854dd251d7925b7642d5b089f6a3",
}


def inspect_panel(root):
    panel = root / "panel"
    r.check(all(panels38.sha(panel / k) == v for k, v in CHECKS.items()), "panel pages changed")
    live = json.loads((panel / "live.json").read_bytes())
    inventory = json.loads((panel / "inventory.json").read_bytes())
    local = [
        (c, g) for group, c, g in r.assignments(root) if group == "panel" and c["family"] != "wdc"
    ]
    seen = set()
    for (case, answers), items in zip(local, inventory, strict=True):
        refs = native35.references(case["goal"])
        urls = {i["url"] for i in items}
        r.check(
            not urls & seen and len(urls) == len(items) and set(answers + refs) <= urls, "inventory"
        )
        seen.update(urls)
        for item in items:
            view = live[item["url"]]
            r.check(
                not item["prior"]
                and view["status"] == 200
                and view["price"] == item["price"]
                and quality39.norm(view["title"]) == quality39.norm(item["name"]),
                "product drift",
            )
        if case["family"] == "compatible":
            r.check(
                len(refs) == 1 and quality39.board_title(live[refs[0]]["title"]), "wrong reference"
            )
    r.check(seen == set(live) and len(seen) == 33, "missing page")
    r.check(len(wdc38._catalogue(root / "wdc")) == 1000, "different store")


def record(root, group, case, answers, arm):
    folder = root / "runs" / case["id"] / arm
    h, row, journal, counts = r.confirmed(folder, group, case, answers)
    decisions = row["decisions"]
    shared = sum(t["shared"] for t in decisions)
    r.check(
        (not shared or arm in (r.COVER, r.JUDGE)) and decisions[0]["stage"] == "plan",
        "parent leakage",
    )
    urls = row["host"]["submitted"]
    return dict(
        id=case["id"],
        group=group,
        family=case["family"],
        arm=arm,
        **counts,
        actions=len(row["trace"]) - 1,
        calls=len(decisions) - shared,
        shared=shared,
        invalid=sum(bool(t.get("error")) for t in decisions),
        empty=urls in ("", "Done"),
        input_tokens=sum(t["input_tokens"] for t in decisions),
        output_tokens=sum(t["output_tokens"] for t in decisions),
        journal=journal,
        engine=h["engine"],
        chromium=h["chromium"],
    )


def aggregate(rows, arms):
    data = {a: [v for v in rows if v["arm"] == a] for a in arms}
    totals = {}
    for arm, items in data.items():
        r.check(len(items) == len({v["id"] for v in items}) > 0, "unmatched task")
        sums = {k: sum(v[k] for v in items) for k in SUMS}
        totals[arm] = dict(n=len(items), **sums)
    comparisons = {
        arm: audit38.compare(data[r.NEW], items) for arm, items in data.items() if arm != r.NEW
    }
    return dict(totals=totals, paired=comparisons)


def audit(root):
    inspect_panel(root)
    rows = []
    for group, case, answers in r.assignments(root):
        arms = r.ARMS if group == "panel" else (r.OLD, r.NEW)
        rows.extend(record(root, group, case, answers, a) for a in arms)
    for name in ("events.jsonl", "replay.json"):
        r.check(len(list((root / "runs").rglob(name))) == len(rows) == 98, "missing trial")
    r.check(
        len({v["journal"] for v in rows}) == 98
        and all(
            v["engine"] == rows[0]["engine"] and v["chromium"] == rows[0]["chromium"] for v in rows
        ),
        "unmatched runtime",
    )
    primary = [v for v in rows if v["group"] == "panel"]
    sections = {
        "panel": aggregate(primary, r.ARMS),
        "webmall": aggregate([v for v in primary if v["family"] != "wdc"], r.ARMS),
        "regression": aggregate([v for v in rows if v["group"] == "regression"], (r.OLD, r.NEW)),
    }
    for kind in ("wdc", "literal", "storage", "compatible"):
        sections[kind] = aggregate([v for v in primary if v["family"] == kind], r.ARMS)
    return dict(rows=rows, sections=sections)


def export(rows):
    out = io.StringIO()
    fields = ["group", "id", "family", "arm", *SUMS, "journal"]
    writer = csv.DictWriter(out, fieldnames=fields, extrasaction="ignore")
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue().encode("utf-8-sig")


def main():
    cli = argparse.ArgumentParser()
    cli.add_argument("directory", type=Path)
    cli.add_argument("--verify", action="store_true")
    args = cli.parse_args()
    data = audit(args.directory)
    file = args.directory / "summary.json"
    table = args.directory / "trials.csv"
    if args.verify or file.exists() or table.exists():
        r.check(
            json.loads(file.read_bytes()) == data and table.read_bytes() == export(data["rows"]),
            "changed report",
        )
    else:
        trace.write_json(file, data)
        table.write_bytes(export(data["rows"]))
    print(json.dumps(data["sections"], indent=2))


if __name__ == "__main__":
    main()
