"""Rebuild the R38 replan value model from replay-verified R33–37 WebMall runs.

Only actually executed probes have labels. The stored per-probe feature vectors and
labels suffice to reproduce every out-of-fold prediction without historical bundles.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from evals.miniwob import train37, value38
from evals.miniwob.gate34 import normalize

SOURCES = {
    **train37.SOURCES,
    "BrowserOps_R36_20261223": "e615d271aca0b51fa9e50bece98dd4a8106d2efb9b1d7da81340fa2049a21c59",
    "BrowserOps_R37_20261223": "38ecc7dd1ebbefa17c45843e073b006f139c9d131cbaea5e59ae5abc28954020",
}
HEADS = ("discovery", "contribution", "wrong")
SHRINK = 8


def events(frames, refs, task):
    """Attribute a submitted URL only to the listing that first exposed it."""
    submitted = set()
    if frames[-1]["action"] == "submit":
        if len(frames) < 2 or frames[-2]["action"] != "fill_answer":
            raise ValueError("missing form")
        submitted = set(frames[-2]["text"].split("###")) - {""}
    for probe in train37.probes(frames, refs, task):
        i = probe["at"]
        seen = {
            item["url"]
            for f in frames[:i]
            if f["action"] in ("search", "next_page")
            for item in f["items"]
        }
        novel = {item["url"] for item in frames[i]["items"]} - seen
        credited = submitted & novel
        # Keep inference inputs independent of any details or subsequent pages.
        repeat = probe["move"] == "retry" and any(
            f["action"] == "search"
            and str(f["shop"]) == probe["site"]
            and normalize(f["query"]) == probe["term"]
            for f in frames[:i]
        )
        discovery = probe.pop("gain")
        yield dict(
            **probe,
            repeat=repeat,
            contribution=int(bool(credited & refs)),
            wrong=int(bool(credited - refs)),
            discovery=discovery,
        )


def historical(outputs):
    samples, counts, answers = {}, {}, {}
    for name, expected in SOURCES.items():
        root = outputs / name
        raw = (root / "SHA256SUMS").read_bytes()
        if hashlib.sha256(raw).hexdigest() != expected:
            raise ValueError("unregistered manifest")
        manifest = {f: d for d, f in (s.split("  ", 1) for s in raw.decode().splitlines())}
        key = "mall.json" if name.startswith("BrowserOps_R37_") else "audit.json"
        rows = train37._verified(root, key, manifest)["rows"]
        stats = counts[name] = dict(episodes=0, raw=0, repeated=0, duplicate=0, kept=0)
        for row in rows:
            if row["suite"] != "webmall":
                continue
            task, directory = row["task"], row["directory"]
            if not row["verdict_match"] or not row["engine"].startswith("local"):
                raise ValueError("unverified or nonlocal trial")
            stats["episodes"] += 1
            proof = train37._verified(root, directory + "/replay.json", manifest)
            refs = set(proof["references"])
            if refs != answers.setdefault(task, refs) or len(refs) != row["required"]:
                raise ValueError("inconsistent references")
            probes = list(events(row["trace"], refs, task))
            if len(probes) != row["replans"]:
                raise ValueError("incomplete trajectory")
            for probe in probes:
                stats["raw"] += 1
                if probe.pop("repeat"):
                    stats["repeated"] += 1
                    continue
                signature = tuple(probe[k] for k in ("task", "site", "move", "before", "term"))
                if signature in samples:
                    stats["duplicate"] += 1
                    continue
                # First observed, never the best arm. Retain source pointers
                # and features without storing raw query text or answer URLs.
                samples[signature] = dict(
                    source=name + "/" + directory,
                    **{k: probe[k] for k in ("task", "site", "at", "move", "features", *HEADS)},
                )
                stats["kept"] += 1
    return list(samples.values()), counts


def fit(samples):
    """Two ridge logits and shrinkage on rare conditional conversion labels."""

    def labels(k):
        return [dict(features=r["features"], gain=r[k]) for r in samples]

    positive = [r for r in samples if r["discovery"]]
    if any(
        r["contribution"] > r["discovery"]
        or r["contribution"] not in (0, 1)
        or r["move"] not in value38.COST
        or r["features"]["page"] != int(r["move"] == "next_page")
        for r in samples
    ):
        raise ValueError("invalid outcome")
    # Laplace smoothing, then shrink movement-specific rates to the pooled
    # rate with a fixed eight-observation prior. Refit inside every fold.
    pooled = (1 + sum(r["contribution"] for r in positive)) / (2 + len(positive))
    conversion, effective_n = {}, {}
    for move in value38.COST:
        subset = [r["contribution"] for r in positive if r["move"] == move]
        effective_n[move] = len(subset) + SHRINK
        conversion[move] = round((sum(subset) + SHRINK * pooled) / (len(subset) + SHRINK), 10)
    return dict(
        discovery=train37.fit(labels("discovery")),
        wrong=train37.fit(labels("wrong")),
        conversion=conversion,
        effective_n=effective_n,
    )


def crossfit(samples):
    scores = []
    for task in sorted({r["task"] for r in samples}):
        train = [r for r in samples if r["task"] != task]
        model = fit(train)
        prior = {k: round(sum(r[k] for r in train) / len(train), 10) for k in HEADS}
        for i, r in enumerate(samples):
            if r["task"] != task:
                continue
            out = value38.utility(model, r["features"])
            predicted = dict(
                discovery=out["discovery"], wrong=out["risk"], contribution=out["contribution"]
            )
            scores.append(
                dict(
                    index=i,
                    prior=prior,
                    prediction=predicted,
                    value=out["value"],
                    expected=out["expected"],
                    bonus=out["bonus"],
                    cost=out["cost"],
                    allow=out["value"] > out["cost"],
                )
            )
    return scores


def report(samples, scores):
    def result(rows):
        outcomes = {k: sum(r[k] for r in rows) for k in HEADS}
        actions = sum(value38.COST[r["move"]] for r in rows)
        estimate = (
            value38.CREDIT * outcomes["discovery"]
            + (1 - value38.CREDIT) * outcomes["contribution"]
            - value38.WRONG * outcomes["wrong"]
            - value38.PER_ACTION * actions
        )
        return dict(n=len(rows), **outcomes, action_ceiling=actions, net=round(estimate, 8))

    brier = {
        k: {
            pred: round(
                sum((s[pred][k] - samples[s["index"]][k]) ** 2 for s in scores) / len(scores), 9
            )
            for pred in ("prediction", "prior")
        }
        for k in HEADS
    }
    return dict(
        tasks=len({r["task"] for r in samples}),
        contributing_tasks=len({r["task"] for r in samples if r["contribution"]}),
        brier=brier,
        # This is a tuning diagnostic. Multipliers were compared on these
        # historical folds before choosing one SD for prospective evaluation.
        multiplier_sweep={
            str(scale): result(
                [
                    samples[s["index"]]
                    for s in scores
                    if s["expected"] + scale * s["bonus"] > s["cost"]
                ]
            )
            for scale in (0, 0.5, 1, 1.645, 2)
        },
        all=result(samples),
        admitted=result([samples[s["index"]] for s in scores if s["allow"]]),
        rejected=result([samples[s["index"]] for s in scores if not s["allow"]]),
    )


def build(samples) -> dict:
    model = fit(samples)
    scores = crossfit(samples)
    return dict(model=model, scores=scores, summary=report(samples, scores))


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("outputs", type=Path)
    cli.add_argument("dest", type=Path)
    args = cli.parse_args()
    samples, counts = historical(args.outputs)
    evidence = build(samples)
    evidence.update(
        samples=samples,
        counts=counts,
        sources=SOURCES,
        cost=dict(
            actions=value38.COST,
            per_action=value38.PER_ACTION,
            discovery_only=value38.CREDIT,
            wrong=value38.WRONG,
        ),
        ridge=train37.RIDGE,
        shrink=SHRINK,
        optimism=value38.OPTIMISM,
        limitation="Observed probes only. Held-out action scores do not simulate "
        "later policy changes or give counterfactual success rates. The exploration multiplier "
        "was chosen after comparing historical folds. These are tuning diagnostics.",
    )
    args.dest.mkdir(exist_ok=True, parents=True)
    with (args.dest / "fit.json").open("x") as f:
        json.dump(evidence, f, sort_keys=True, indent=2)
        f.write("\n")
    print(evidence["model"], evidence["summary"])


if __name__ == "__main__":
    main()
