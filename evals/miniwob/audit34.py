"""Offline paired R34 analysis. All four strategies and their replays are required."""

from __future__ import annotations

import argparse
import json
from math import comb
from pathlib import Path
from statistics import mean

from browserops_agent import trace
from evals.miniwob import audit33, catalog31, native32, replay34, run33, shadow34
from evals.miniwob import panels34 as p

check = replay34.check


def summarize(rows):
    data = audit33.summarize(rows)
    for field in ("barren", "repeat", "no_new_urls", "prefix_credits", "visible", "visited"):
        data[field] = sum(r[field] for r in rows)
    data["mean_exact_score"] = mean(r["exact_score"] for r in rows)
    data["missed"] = data["required"] - data["correct"]
    data["abstentions"] = sum(not (r["correct"] or r["wrong"]) for r in rows)
    return data


def paired(rows, arm):
    data: dict = audit33.paired(rows, arm, p.NEW)
    check(not data["unpaired"], "goal or starting page differs between arms")
    a, b = data["old_only"], data["new_only"]
    # Exact two-sided sign test conditional on discordant outcomes.
    data["discordant"] = a + b
    data["sign_p"] = min(1.0, 2 * sum(comb(a + b, i) for i in range(min(a, b) + 1)) / 2 ** (a + b))
    return data


def audit(root: Path, webmall: Path | None = None):
    identities = {}
    seen = set()
    answers = {}
    rows = []
    chromium = set()
    tasks = catalog31.tasks(webmall) if webmall is not None else None
    for panel, arm, idx, case in p.registry():
        folder = run33.folder_for(root, p.ENGINE, panel, arm, idx)
        h, episode, replay, stats = replay34.load(folder)
        check((h["panel"], h["arm"], h["case"]) == (panel, arm, case), "incorrect assignment")
        check(folder not in seen, "duplicate case")
        seen.add(folder)
        identity = {k: h[k] for k in ("model", "digest", "context", "thinking")}
        check(identities.setdefault(p.ENGINE, identity) == identity, "model mismatch")
        chromium.add(h["chromium"])
        refs = json.loads((folder / "replay.json").read_text())["references"]
        name = case["task"]
        check(answers.setdefault(name, refs) == refs, "reference set changed across arms")
        if tasks is not None:
            check(native32.local(tasks[name]["goal"]) == episode["goal"], "modified goal")
            check([native32.local(a) for a in tasks[name]["answers"]] == refs, "reference mismatch")
        row = audit33.project(h, episode, replay, stats, folder.relative_to(root))
        row["shadow"] = shadow34.swap(episode, arm, refs)
        rows.append(row)
    check(len(chromium) == 1, "inconsistent Chromium")
    for name in ("events.jsonl", "replay.json"):
        check({f.parent for f in root.glob("*/*/*/*/" + name)} == seen, "unexpected trial")
    cohorts = []
    for panel in [*p.CASES, "unseen"]:
        group = [
            r
            for r in rows
            if (r["panel"] != "review" if panel == "unseen" else r["panel"] == panel)
        ]
        arms = {arm: summarize([r for r in group if r["arm"] == arm]) for arm in p.ARMS}
        pairs = [paired(group, arm) for arm in p.ARMS if arm != p.NEW]
        cohorts.append(
            dict(
                engine=p.ENGINE,
                panel=panel,
                arms=arms,
                pairs=pairs,
                fixed_trace=shadow34.summarize(group),
            )
        )
    return dict(models=identities, chromium=chromium.pop(), cohorts=cohorts, rows=rows)


def export(path, rows):
    audit33.export(
        path,
        [
            dict(
                row,
                verification=trace.canonical_json(row["verification"]),
                shadow=trace.canonical_json(row["shadow"]),
            )
            for row in rows
        ],
    )


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("directory", type=Path)
    cli.add_argument(
        "--webmall", type=Path, help="Also check against the pinned upstream task sets"
    )
    cli.add_argument("--output", type=Path)
    args = cli.parse_args()
    dest = args.output or args.directory
    dest.mkdir(exist_ok=True, parents=True)
    out, csv = dest / "audit.json", dest / "逐题结果.csv"
    if out.exists() or csv.exists():
        cli.error("choose an empty destination")
    data = audit(args.directory, args.webmall)
    trace.write_json(out, data)
    export(csv, data["rows"])
    print(len(data["rows"]), "audited runs with replays")
    for group in data["cohorts"]:
        print(group["panel"], [(k, v["success"], v["n"]) for k, v in group["arms"].items()])


if __name__ == "__main__":
    main()
