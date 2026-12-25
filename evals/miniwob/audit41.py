"""Offline reconstruction of the five-arm matched panel and the separate failure retest."""

from __future__ import annotations

import argparse
import csv
import io
import json
from pathlib import Path

from browserops_agent import trace
from evals.miniwob import audit38, native35, panels38, quality39, wdc38
from evals.miniwob import run41 as r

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
    "guarded",
    "challenge_calls",
    "reviewed",
    "rejected_by_review",
    "lost_after_open",
)
CHECKS = {
    "inventory.json": "30d125ba734f8e7fb7c621bce31f3a27ca314e2278d329b181dca36862fc7e66",
    "live.json": "1e4bd88f95850e392a8c7b5e7ae831d30aae0e3ea1d6c6492ce1916e0f2ff632",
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
    r.check(seen == set(live) and len(seen) == 25, "missing page")
    old = wdc38._catalogue(root / "wdc")
    r.check(panels38.sha(panel / "catalog.json") == r.CATALOG, "new catalogue drift")
    new = json.loads((panel / "catalog.json").read_bytes())
    r.check(len(old) == len(new) == 1000 and not old.keys() & new.keys(), "catalogue overlap")
    titles = {quality39.norm(i["title"]) for i in old.values()}
    r.check(all(quality39.norm(i["title"]) not in titles for i in new.values()), "reused title")


def diagnostics(row, answers):
    # Only explicit negative verdicts count. A price tie loss or missed search is different.
    log = row["verification"]
    verdicts = log.get("challenge", {})
    opened = [f["item"]["url"] for f in row["trace"] if f["action"] == "inspect"]
    missing = set(answers) - set(row["host"]["submitted"].split("###"))
    rejected = {
        url
        for i, url in enumerate(opened, 1)
        if url in missing and f"r{i}" in verdicts and verdicts[f"r{i}"] != "eligible"
    }
    return dict(
        route=log.get("route", "baseline"),
        relation=log.get("relation", ""),
        guarded=bool(log.get("guard")),
        challenge_calls=sum(t["stage"] == "challenge" for t in row["decisions"]),
        reviewed=len(verdicts),
        rejected_by_review=len(rejected),
        lost_after_open=len(missing.intersection(opened)),
    )


def record(root, group, case, answers, arm):
    folder = root / "runs" / case["id"] / arm
    h, row, journal, counts = r.confirmed(folder, group, case, answers)
    decisions = row["decisions"]
    shared = sum(t["shared"] for t in decisions)
    r.check(
        (not shared or arm in (r.PRIOR, r.FIXED, r.PLAIN)) and decisions[0]["stage"] == "plan",
        "parent leakage",
    )
    urls = row["host"]["submitted"]
    return dict(
        id=case["id"],
        group=group,
        family=case["family"],
        arm=arm,
        **counts,
        **diagnostics(row, answers),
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
        r.check(len(list((root / "runs").rglob(name))) == len(rows) == 116, "missing trial")
    r.check(
        len({v["journal"] for v in rows}) == 116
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
    for kind in ("wdc", "literal", "grouped", "compatible"):
        sections[kind] = aggregate([v for v in primary if v["family"] == kind], r.ARMS)
    return dict(rows=rows, sections=sections)


def export(rows):
    out = io.StringIO()
    fields = ["group", "id", "family", "arm", "route", "relation", *SUMS, "journal"]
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
