"""Offline audit of both matched panels, without calling a model or a website."""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
from statistics import fmean

from browserops_agent import trace
from evals.miniwob import (
    catalog31,
    fit38,
    replay38,
    transfer38,
    value38,
    wdc38,
)
from evals.miniwob import panels38 as p

check = replay38.check
FIT_SHA = "5f303c0f9b307abec348e407de31812a205b2ebaea2677d83ab5854da99e24e0"
TOTALS = (
    "strict",
    "required",
    "visible",
    "opened",
    "correct",
    "wrong",
    "actions",
    "calls",
    "shared",
    "replans",
    "barren",
    "extra_correct_visible",
    "extra_correct_submitted",
    "blocked",
    "repeat",
    "turns",
    "replay",
    "invalid",
    "input_tokens",
    "output_tokens",
    "aborted",
    "stores_complete",
    "references",
    "plans",
    "revisions",
    "challenges",
    "commits",
)


def training(directory):
    path = directory / "value/fit.json"
    check(p.sha(path) == FIT_SHA, "different training inputs")
    obj = json.loads(path.read_bytes())
    built = fit38.build(obj["samples"])
    check(
        all(obj[k] == built[k] for k in built)
        and obj["model"] == value38.MODEL
        and obj["sources"] == fit38.SOURCES,
        "different value model",
    )
    return obj["summary"]


def probes(row, refs, submitted):
    frames = row["trace"]
    probes = []
    for step in row["verification"].get("forecasts", []):
        if not step["executed"] or "contribution" not in step:
            continue
        start = step["at"] + 1
        seen = {v["url"] for f in frames[:start] for v in f.get("items", [])}
        page = next((f for f in frames[start:] if f["action"] in ("next_page", "search")), None)
        if not page and row["outcome"].startswith(("invalid_", "browser_")):
            continue
        if page is None:
            raise ValueError("missing extra operation")
        check(
            page["query"] == step["term"]
            and str(page["shop"]) == step["site"]
            and (page["action"] == "next_page") == (step["move"] == "next_page"),
            "different probe",
        )
        novel = {v["url"] for v in page["items"]} - seen
        sent = novel & submitted
        probes.append(
            dict(
                at=step["at"],
                allow=step["allow"],
                move=step["move"],
                expected=step["expected"],
                bonus=step["bonus"],
                cost=step["cost"],
                prediction=dict(
                    discovery=step["discovery"],
                    wrong=step["risk"],
                    contribution=step["contribution"],
                ),
                discovery=int(bool(novel & refs)),
                wrong=int(bool(sent - refs)),
                contribution=int(bool(sent & refs)),
            )
        )
    return probes


def record(folder, case, answers, assets, lock):
    h, row, digest, counts = replay38.confirmed(folder, case, answers, assets, lock)
    turns = row["decisions"]
    frames = row["trace"]
    details = row["verification"]
    raw = row["host"]["submitted"]
    urls = [] if raw in ("", "Done") else raw.split("###")
    aborted = row["outcome"].startswith(("invalid_", "browser_"))
    check(bool(turns) and turns[0]["stage"] == "plan", "missing initial 32B decision")
    if h["arm"] in (p.OLD, p.NEW):
        check(not any(v["shared"] for v in turns), "non-independent primary calls")
    return dict(
        id=case["id"],
        family=case["family"],
        arm=h["arm"],
        journal=digest,
        chromium=h["chromium"],
        engine=h["engine"],
        refs=answers,
        submitted=urls,
        goal=row["goal"],
        trace=frames,
        decisions=turns,
        verification=details,
        outcome=row["outcome"],
        **counts,
        actions=len(frames) - 1,
        calls=sum(not t["shared"] for t in turns),
        shared=sum(t["shared"] for t in turns),
        plans=sum(t["stage"] == "plan" for t in turns),
        revisions=sum(t["stage"] == "revise" for t in turns),
        challenges=sum(t["stage"] == "challenge" for t in turns),
        commits=sum(t["stage"] == "submit" for t in turns),
        blocked=sum(not f["executed"] for f in details.get("forecasts", [])),
        invalid=sum(bool(t.get("error")) for t in turns),
        input_tokens=sum(t["input_tokens"] for t in turns),
        output_tokens=sum(t["output_tokens"] for t in turns),
        aborted=int(aborted),
        stores_complete=int(counts["shops"] == 4),
        references=sum(f["action"] == "reference" for f in frames),
        probes=probes(row, set(answers), set(urls)),
    )


def aggregate(rows):
    check(len({r["id"] for r in rows}) == len(rows) > 0, "not one trial per task")
    return dict(
        n=len(rows),
        **{k: sum(r[k] for r in rows) for k in TOTALS},
        mean=fmean(r["exact_score"] for r in rows),
    )


def compare(rows, baseline):
    """Exact two-sided McNemar on discordant tasks only."""
    a = {r["id"]: bool(r["strict"]) for r in rows}
    b = {r["id"]: bool(r["strict"]) for r in baseline}
    check(len(rows) == len(a) == len(b) == len(baseline) and a.keys() == b.keys(), "not paired")
    plus = [i for i in a if a[i] and not b[i]]
    minus = [i for i in a if not a[i] and b[i]]
    n = len(plus) + len(minus)
    tail = sum(math.comb(n, k) for k in range(min(len(plus), len(minus)) + 1))
    return dict(
        win=plus,
        loss=minus,
        both=sum(a[k] and b[k] for k in a),
        neither=sum(not a[k] and not b[k] for k in a),
        p=min(1.0, 2 * tail / 2**n),
    )


def group(rows, arms):
    by = {a: [r for r in rows if r["arm"] == a] for a in arms}
    return dict(
        totals={a: aggregate(batch) for a, batch in by.items()},
        paired={a: compare(by[p.NEW], batch) for a, batch in by.items() if a != p.NEW},
    )


def evaluate_probes(rows, historical):
    events = [e for r in rows if r["arm"] == p.FREE for e in r["probes"]]

    def outcomes(batch):
        return dict(n=len(batch), **{k: sum(v[k] for v in batch) for k in fit38.HEADS})

    brier = {}
    if events:
        for k in fit38.HEADS:
            constant = historical[k] / historical["n"]
            brier[k] = dict(
                model=fmean((e["prediction"][k] - e[k]) ** 2 for e in events),
                prior=fmean((constant - e[k]) ** 2 for e in events),
            )
    return dict(
        all=outcomes(events),
        admitted=outcomes([e for e in events if e["allow"]]),
        blocked=outcomes([e for e in events if not e["allow"]]),
        brier=brier,
    )


def audit(directory: Path):
    stats = training(directory)
    cases, gold = p.load(directory / "panel", p.LOCK)
    others, labels = wdc38.load(directory / "wdc")
    mall = [
        record(directory / "mall" / uid / arm, case, gold[uid], catalog31.MANIFEST, p.LOCK)
        for uid, case in cases.items()
        for arm in p.ARMS
    ]
    external = [
        record(
            directory / "transfer" / case["id"] / arm,
            case,
            labels[case["id"]],
            transfer38.assets(),
            transfer38.lock(),
        )
        for case in others
        for arm in transfer38.ARMS
    ]
    for name, rows in (("mall", mall), ("transfer", external)):
        check(
            len(list((directory / name).rglob("events.jsonl"))) == len(rows), "extra trajectories"
        )
    check(
        all(
            (r["engine"], r["chromium"]) == (mall[0]["engine"], mall[0]["chromium"])
            for r in mall + external
        ),
        "unmatched runtime",
    )
    sections = dict(mall=group(mall, p.ARMS), wdc=group(external, transfer38.ARMS))
    for key, keys in (("development", p.IDS[:6]), ("confirmation", p.IDS[6:])):
        sections[key] = group([r for r in mall if r["id"] in keys], p.ARMS)
    return dict(
        mall=mall,
        wdc=external,
        sections=sections,
        training=stats,
        probes=evaluate_probes(mall, stats["all"]),
    )


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("directory", type=Path)
    cli.add_argument("--verify", action="store_true")
    args = cli.parse_args()
    result = audit(args.directory)
    path = args.directory / "summary.json"
    if args.verify or path.exists():
        check(json.loads(path.read_bytes()) == result, "different summary")
    else:
        trace.write_json(path, result)
    print(json.dumps(result["sections"], indent=2))


if __name__ == "__main__":
    main()
