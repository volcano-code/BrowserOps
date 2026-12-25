"""Recompute paired metrics from all R32 journals, browser replays and images."""

from __future__ import annotations

import argparse
import csv
import hashlib
from pathlib import Path
from statistics import mean

from browserops_agent import trace
from evals.miniwob import (
    audit30,
    replay32,
    report,
    wmreplay32,
)
from evals.miniwob import (
    panels32 as p,
)

check = replay32.check


def summaries(row, replay, native):
    host = row.get("host", {})
    steps = row["steps"]
    if native:
        first = row["trace"][0]
        initial = first["url"]
        actions = len(row["trace"]) - 1
        win = host["success"]
        multi = None
        frames = actions + 1
        action_errors = int(row["outcome"].startswith("browser_"))
    else:
        first = row["frames"][0]
        initial = first["page"]
        frames = len(row["frames"])
        actions = frames - 1
        win = report.Episode.model_validate(row).full_credit
        multi = sum(
            (
                len(s["view"]["options"]) > 1
                if "view" in s
                else sum(len(ids) for ids in s["scope"].values()) > 1
            )
            for s in steps
            if "command" in s
        )
        action_errors = sum(s.get("action_error", False) for s in steps)
    fields = [v for post in host.get("correct", []) for v in post.values()]
    return dict(
        goal=row["goal"],
        initial_page_sha256=hashlib.sha256(initial.encode()).hexdigest(),
        initial_image_sha256=first["image"],
        outcome=row["outcome"],
        full_credit=win,
        calls=len(steps),
        actions=actions,
        frames=frames,
        multiple_options=multi,
        has_plan=any(s.get("plan") and "command" in s for s in steps) if not native else None,
        action_errors=action_errors,
        gateway_errors=int(row["outcome"].startswith("gateway_")),
        rejections=sum(s.get("verify") == "invalid_proposal" for s in steps),
        input_tokens=sum(s.get("input_tokens") or 0 for s in steps),
        output_tokens=sum(s.get("output_tokens") or 0 for s in steps),
        correct_fields=sum(fields),
        fields=len(fields),
        searched_all=host.get("searched_all"),
        searches=len(host.get("searched", [])),
        details=sum(f["action"] == "inspect" for f in row.get("trace", [])),
        score=host.get("score"),
        verdict_match=replay["verdict_match"],
        exact=not replay["differences"],
        confirmed_wins=win and replay["verdict_match"],
    )


def aggregate(rows):
    metrics = {
        k: sum(row[k] for row in rows)
        for k, v in rows[0].items()
        if isinstance(v, (int, bool)) and k != "score"
    }
    scores = [r["score"] for r in rows if r.get("score") is not None]
    return dict(episodes=len(rows), **metrics, mean_checkpoint=mean(scores) if scores else None)


def compare_size(data):
    result = {}
    for panel, arms in p.BRIDGE.items():
        for arm in arms:
            rows = []
            for i, c in enumerate(p.cases(panel)):
                rows.append(
                    dict(
                        **c,
                        arms={
                            size: data[size][panel]["cases"][i]["arms"][arm]
                            for size in ("8b", "14b")
                        },
                    )
                )
            result[f"{panel}/{arm}"] = audit30.paired(rows, "8b", "14b")
    return result


def audit(root, *, native=True):
    cohorts = {"14b": p.ARMS, "8b": p.BRIDGE}
    if native:
        cohorts["native"] = {panel: p.SHOPS for panel in p.NATIVE}
    groups = {}
    flat = []
    settings = {}
    chromium = set()
    for name, panels in cohorts.items():
        live = name == "native"
        groups[name] = {}
        for panel, arms in panels.items():
            cases = [dict(**row, arms={}) for row in p.cases(panel)]
            group: dict = dict(cases=cases, arms={})
            groups[name][panel] = group
            for arm in arms:
                directory = root / name / panel / arm
                h, rows, checks = (wmreplay32 if live else replay32).load(directory)
                model = p.SMALL if name == "8b" else p.LARGE
                check((h["panel"], h["strategy"], h["model"]) == (panel, arm, model), "wrong arm")
                setting = {k: h[k] for k in ("digest", "ollama")}
                check(settings.setdefault(model, setting) == setting, "changed model")
                chromium.add(h["chromium"])
                scores = []
                for c, row, proof in zip(cases, rows, checks, strict=True):
                    metrics = summaries(row, proof, live)
                    c["arms"][arm] = metrics
                    scores.append(metrics)
                    flat.append(
                        dict(
                            cohort=name,
                            panel=panel,
                            arm=arm,
                            model=model,
                            task=c["task"],
                            seed=c["seed"],
                            **metrics,
                        )
                    )
                group["arms"][arm] = aggregate(scores)
            group["pairs"] = [audit30.paired(cases, a, p.MAIN) for a in arms if a != p.MAIN]
    check(len(chromium) == 1, "different browser versions")
    check(
        len({(e["model"], e["task"], e["seed"], e["arm"]) for e in flat}) == len(flat),
        "reused experiments",
    )
    total = {
        k: sum(e[k] for e in flat)
        for k in (
            "actions",
            "frames",
            "calls",
            "gateway_errors",
            "action_errors",
            "verdict_match",
            "exact",
            "full_credit",
            "confirmed_wins",
        )
    }
    total.update(episodes=len(flat), cases=len({(e["task"], e["seed"]) for e in flat}))
    return dict(
        cohorts=groups,
        model_pairs=compare_size(groups),
        models=settings,
        chromium=chromium.pop(),
        total=total,
    ), flat


def export(path, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        for row in rows:
            writer.writerow(
                {
                    k: (
                        "'" + v
                        if isinstance(v, str) and v.lstrip().startswith(("=", "+", "-", "@"))
                        else v
                    )
                    for k, v in row.items()
                }
            )


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("directory", type=Path)
    cli.add_argument("--output", type=Path, required=True)
    cli.add_argument("--csv", type=Path, required=True)
    cli.add_argument("--without-native", action="store_true")
    args = cli.parse_args()
    if args.output.exists() or args.csv.exists() or args.output.resolve() == args.csv.resolve():
        cli.error("select new destinations")
    data, rows = audit(args.directory, native=not args.without_native)
    trace.write_json(args.output, data)
    export(args.csv, rows)
    print(data["total"])
