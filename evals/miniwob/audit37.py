"""Paired WebMall regression audit. Keep the independent ESCI benchmark separate."""

from __future__ import annotations

import argparse
from math import comb
from pathlib import Path
from statistics import mean

from browserops_agent import trace
from evals.miniwob import (
    audit33,
    audit36,
    catalog31,
    native32,
    rank37,
    recovery34,
    replay37,
    research31,
    run33,
)
from evals.miniwob import panels37 as p

check = replay37.check
CUTOFFS = (10, 20, 32)


def ranks(row, refs):
    """Report ranks before the model shortlist, only for policies with a global ranking."""
    log = row["verification"]
    result = dict(first_rank=None, **{f"ranked{k}": None for k in CUTOFFS})
    if "ranking" not in log:
        check(row["arm"] == p.OLD or row["aborted"], "missing global ranking")
        return result
    check(row["arm"] != p.OLD, "unexpected baseline ranking")
    pool = [card["url"] for card in log["pool"]]
    visible = {c["url"] for f in row["trace"] for c in f.get("items", [])}
    check(len(pool) == len(set(pool)) and set(pool) == visible, "incomplete candidate pool")
    order = [r["index"] for r in log["ranking"]]
    if row["aborted"] and not order:
        return result
    check(sorted(order) == list(range(len(pool))), "invalid candidate permutation")
    positions = [n for n, i in enumerate(order, 1) if pool[i] in refs]
    check(len(positions) == row["visible"], "different ranking coverage")
    return dict(
        first_rank=positions[0] if positions else None,
        **{f"ranked{k}": sum(n <= k for n in positions) for k in CUTOFFS},
    )


def diagnostics(row, refs) -> tuple[dict, list]:
    """Blind prefix scores are evaluated only on the queries and pages actually opened."""
    required, visible, opened, correct = (
        row[k] for k in ("required", "visible", "opened", "correct")
    )
    check(required >= visible >= opened >= correct >= 0, "invalid discovery funnel")
    check(row["turns"] <= row["replans"], "invalid replan count")
    check(row["arm"] != "single37" or not row["turns"], "forbidden page turn")
    forecasts = row["verification"].get("forecasts", [])
    for event in forecasts:
        threshold = 0.55 if row["arm"] in (p.OLD, "rule37") else event["threshold"]
        check(
            0 <= event["value"] <= 1
            and event["allow"] == (threshold is not None and event["value"] >= threshold)
            and event["executed"] == event["allow"],
            "invalid replan threshold",
        )
    measured = audit36.observations(row, refs)
    check(len(measured) == row["replans"], "incomplete forecast audit")
    check(sum(e["gain"] == 0 for e in measured) == row["barren"], "different forecast yield")
    check(
        sum(e["gain"] for e in measured) == row["extra_correct_visible"],
        "different novel product count",
    )
    aborted = row["trace"][-1]["action"] != "submit"
    allowed = sum(e["allow"] for e in forecasts)
    if not aborted:
        check(allowed == len(measured), "unbound extra search")
        check(
            sum(e["submitted_gain"] for e in measured) == row["extra_correct_submitted"],
            "different submitted count",
        )
    return dict(
        not_listed=required - visible,
        not_opened=visible - opened,
        not_submitted=opened - correct,
        forecasts=len(forecasts),
        allowed=allowed,
        blocked=len(forecasts) - allowed,
        retries=row["replans"] - row["turns"],
        aborted=aborted,
        abstentions=not (correct or row["wrong"]),
        **ranks(dict(row, aborted=aborted), refs),
    ), measured


def summarize(rows):
    result: dict = audit33.summarize(rows)
    for field in (
        "visible",
        "opened",
        "not_listed",
        "not_opened",
        "not_submitted",
        "forecasts",
        "blocked",
        "allowed",
        "barren",
        "no_new_urls",
        "repeat",
        "retries",
        "abstentions",
        "aborted",
        "prefix_credits",
        "vectors",
    ):
        result[field] = sum(r[field] for r in rows)
    result["mean_exact_score"] = mean(r["exact_score"] for r in rows)
    for k in CUTOFFS:
        values = [r[f"ranked{k}"] for r in rows]
        result[f"ranked{k}"] = None if None in values else sum(values)
    return result


def paired(rows, arm):
    data: dict = audit33.paired(rows, arm, p.NEW)
    check(not data["unpaired"], "different initial observations")
    a, b = data["old_only"], data["new_only"]
    data["sign_p"] = min(1.0, 2 * sum(comb(a + b, i) for i in range(min(a, b) + 1)) / 2 ** (a + b))
    return data


def same_prefix(rows, arm):
    """Distinguish receiving an identical planning request from returning an identical plan."""

    def index(which):
        return {(r["task"], r["seed"]): r for r in rows if r["arm"] == which}

    def searches(row):
        return [
            (f["action"], f["shop"], f["query"])
            for f in row["trace"]
            if f["action"] in ("search", "next_page")
        ]

    def plan(row):
        return [d for d in row["decisions"] if d["stage"] == "plan" and not d.get("error")]

    full, ablation = index(p.NEW), index(arm)
    check(full.keys() == ablation.keys(), "different assignments")
    summary = dict(n=len(full), same_request=0, same_plan=0, same_searches=0, same_pool=0)
    for key, a in full.items():
        b = ablation[key]
        left, right = plan(a), plan(b)
        if left and right:
            summary["same_request"] += int(left[0]["request"] == right[0]["request"])
            summary["same_plan"] += int(left[0]["reply"] == right[0]["reply"])
        summary["same_searches"] += int(searches(a) == searches(b))
        summary["same_pool"] += int(
            "pool" in a["verification"]
            and a["verification"]["pool"] == b["verification"].get("pool")
        )
    return summary


def fixed_pool(rows, answers) -> dict:
    """Post-hoc BM25 contrast on the full policy's own pool. No new choices or submissions."""
    trials = []
    for row in rows:
        if row["arm"] != p.NEW or row["aborted"]:
            continue
        log = row["verification"]
        task = recovery34.isolate(research31.brief(row["goal"]))
        sparse = rank37.rank(task, log["pool"], dense=False)
        alternative = dict(row, verification=dict(log, ranking=sparse))
        refs = answers[row["task"]]
        trials.append(
            dict(
                panel=row["panel"],
                task=row["task"],
                visible=row["visible"],
                required=row["required"],
                hybrid37=ranks(row, refs),
                sparse37=ranks(alternative, refs),
            )
        )

    def aggregate(arm):
        values = [r[arm] for r in trials]
        return dict(
            **{f"ranked{k}": sum(v[f"ranked{k}"] for v in values) for k in CUTOFFS},
            mrr=mean(1 / v["first_rank"] if v["first_rank"] else 0.0 for v in values)
            if values
            else None,
        )

    return dict(
        n=len(trials),
        required=sum(r["required"] for r in trials),
        visible=sum(r["visible"] for r in trials),
        hybrid37=aggregate(p.NEW),
        sparse37=aggregate("sparse37"),
        rows=trials,
    )


def audit(root: Path, webmall: Path | None = None) -> dict:
    answers = {}
    seen = set()
    rows = []
    events = []
    chromium = set()
    tasks = catalog31.tasks(webmall) if webmall is not None else None
    for panel, arm, idx, case in p.registry():
        folder = run33.folder_for(root, p.ENGINE, panel, arm, idx)
        h, episode, proof, stats, refs = replay37.load(folder)
        check(
            (h["panel"], h["arm"], h["case"], h["engine"]) == (panel, arm, case, p.ENGINE),
            "incorrect assignment",
        )
        check(folder not in seen, "duplicate case")
        seen.add(folder)
        chromium.add(h["chromium"])
        name = case["task"]
        check(answers.setdefault(name, refs) == refs, "answer set changed across arms")
        if tasks is not None:
            check(native32.local(tasks[name]["goal"]) == episode["goal"], "modified goal")
            check([native32.local(a) for a in tasks[name]["answers"]] == refs, "reference mismatch")
        row = audit33.project(h, episode, proof, stats, folder.relative_to(root))
        row["vectors"] = len(episode["vectors"])
        info, measured = diagnostics(row, refs)
        row.update(info)
        rows.append(row)
        events.extend(measured)
    check(len(chromium) == 1, "inconsistent Chromium")
    for name in ("events.jsonl", "replay.json"):
        check({f.parent for f in (root / p.ENGINE).glob("*/*/*/" + name)} == seen, "extra trial")
    cohorts = []
    for panel in (*p.CASES, "regression"):
        group = [r for r in rows if panel == "regression" or panel == r["panel"]]
        cohorts.append(
            dict(
                panel=panel,
                engine=p.ENGINE,
                arms={a: summarize([r for r in group if r["arm"] == a]) for a in p.ARMS},
                pairs=[paired(group, a) for a in p.ARMS if a != p.NEW],
            )
        )
    return dict(
        model=p.MODEL,
        digest=p.DIGEST,
        embed=rank37.DIGEST,
        chromium=chromium.pop(),
        cohorts=cohorts,
        arms=cohorts[-1]["arms"],
        agreement={a: same_prefix(rows, a) for a in p.ARMS if a not in (p.OLD, p.NEW)},
        fixed_pool=fixed_pool(rows, answers),
        rows=rows,
        events=events,
    )


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("directory", type=Path)
    cli.add_argument("--webmall", type=Path, help="Check goals and references against WebMall")
    cli.add_argument("--output", type=Path, help="New destination directory")
    args = cli.parse_args()
    dest = args.output or args.directory
    dest.mkdir(exist_ok=True, parents=True)
    out = dest / "mall.json"
    if out.exists():
        cli.error("output exists")
    data = audit(args.directory, args.webmall)
    trace.write_json(out, data)
    print(len(data["rows"]), "WebMall replays")
    for arm, group in data["arms"].items():
        print(arm, group)


if __name__ == "__main__":
    main()
