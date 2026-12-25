"""Offline paired R35 analysis. All four strategies and their replays are required."""

from __future__ import annotations

import argparse
import json
from math import comb
from pathlib import Path
from statistics import mean

from browserops_agent import trace
from evals.miniwob import (
    audit33,
    budget35,
    catalog31,
    native32,
    replay33,
    replay35,
    run33,
    selection35,
)
from evals.miniwob import panels35 as p

check = replay35.check


class PriceReplay(replay35.Tape):
    def submit(self, urls):
        # Never dispatch a revised list to WebMall or the official grader.
        return urls


def price_guard(episode):
    if episode["trace"][-1]["action"] != "submit":
        return dict(completed=False, explicit=bool(budget35.limits(episode["goal"])))
    tape = PriceReplay(episode, p.NEW)
    choices = replay33.Decisions(episode["decisions"])
    log = {}
    revised = budget35.research(episode["goal"], tape, choices, log)
    check(
        tape.executed + 1 == len(episode["operations"])
        and choices.used == len(episode["decisions"]),
        "different price intervention history",
    )
    before = episode["operations"][-1]["args"][0]
    return dict(
        completed=True,
        explicit=bool(budget35.limits(episode["goal"])),
        blocked=log["price_guard"],
        changed=before != revised,
        before=before,
        after=revised,
    )


def diagnostics(row):
    """Decompose errors and distinguish model proposals from automatic fallback."""
    required, visible, opened, correct = (
        row[k] for k in ("required", "visible", "opened", "correct")
    )
    check(required >= visible >= opened >= correct >= 0, "invalid discovery funnel")
    steps = [] if row["arm"] == p.OLD else row["verification"].get("steps", [])
    proposals = [event for event in steps if "requested" in event]
    adaptive = sum(e["move"] == e["requested"] != "advance" for e in proposals)
    forced = sum(e["requested"] == "advance" and e["move"] == "retry" for e in proposals)
    counts = dict(supported=0, unknown=0, conflict=0)
    if row["relation"] in ("substitute", "compatible", "same"):
        log = row["verification"]
        for key in log.get("selected", []):
            counts[log["checks"][key]["status"]] += 1
        check(not counts["conflict"], "submitted a conflicting item")
    if row["arm"] != p.OLD and row["trace"][-1]["action"] == "submit":
        check(row["replans"] == adaptive + forced, "extra listing without a decision")
    return dict(
        not_listed=required - visible,
        not_opened=visible - opened,
        not_submitted=opened - correct,
        consulted=len(proposals),
        model_moves=adaptive,
        forced_moves=forced,
        supported_selected=counts["supported"],
        unknown_selected=counts["unknown"],
    )


def summarize(rows):
    data = audit33.summarize(rows)
    for field in (
        "barren",
        "repeat",
        "no_new_urls",
        "prefix_credits",
        "visible",
        "visited",
        "opened",
        "references",
        "reads",
        "switches",
        "not_listed",
        "not_opened",
        "not_submitted",
        "model_moves",
        "forced_moves",
        "consulted",
        "supported_selected",
        "unknown_selected",
    ):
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
    prices = {}
    selection = {}
    identities = {}
    seen = set()
    answers = {}
    rows = []
    chromium = set()
    tasks = catalog31.tasks(webmall) if webmall is not None else None
    for panel, arm, idx, case in p.registry():
        folder = run33.folder_for(root, p.ENGINE, panel, arm, idx)
        h, episode, replay, stats = replay35.load(folder)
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
        row.update(diagnostics(row))
        if arm == p.NEW:
            prices[name] = price_guard(episode)
            if variation := selection35.compare(episode, refs):
                selection[name] = variation
        rows.append(row)
    check(len(chromium) == 1, "inconsistent Chromium")
    for name in ("events.jsonl", "replay.json"):
        check({f.parent for f in root.glob("*/*/*/*/" + name)} == seen, "unexpected trial")
    cohorts = []
    groups = {key: [r for r in rows if r["panel"] == key] for key in p.CASES}
    groups["unseen"] = [r for r in rows if r["panel"] != "review"]
    groups["linked"] = [r for r in groups["unseen"] if r["references"]]
    groups["unlinked"] = [r for r in groups["unseen"] if not r["references"]]
    for panel, group in groups.items():
        if not group:
            continue
        arms = {arm: summarize([r for r in group if r["arm"] == arm]) for arm in p.ARMS}
        pairs = [paired(group, arm) for arm in p.ARMS if arm != p.NEW]
        cohorts.append(
            dict(
                engine=p.ENGINE,
                panel=panel,
                arms=arms,
                pairs=pairs,
            )
        )
    return dict(
        models=identities,
        chromium=chromium.pop(),
        cohorts=cohorts,
        rows=rows,
        negative_control=control(groups["unlinked"]),
        price_guard=prices,
        selection_sensitivity=selection,
    )


def control(rows):
    """Test repeatability where suppressing the reference tool should have no effect."""
    enabled = {r["task"]: r for r in rows if r["arm"] == p.NEW}
    disabled = {r["task"]: r for r in rows if r["arm"] == "no_ref35"}
    check(
        enabled.keys() == disabled.keys() and not any(r["references"] for r in rows),
        "bad negative control",
    )

    def actions(r):
        return [{k: v for k, v in f.items() if k != "image"} for f in r["trace"]]

    return dict(
        n=len(enabled),
        same_trajectory=sum(actions(a) == actions(disabled[k]) for k, a in enabled.items()),
        same_verdict=sum(a["success"] == disabled[k]["success"] for k, a in enabled.items()),
    )


def export(path, rows):
    audit33.export(
        path,
        [
            dict(
                row,
                verification=trace.canonical_json(row["verification"]),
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
