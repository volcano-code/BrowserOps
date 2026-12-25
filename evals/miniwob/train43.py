"""Offline policy learning on historical WDC episodes, one loss per task and objective."""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

from browserops_agent import strategy43 as s
from evals.miniwob import run38, wdc38


def extract(root):
    examples = []
    for directory, prefix in ((root, "e"), (root / "support", "s")):
        path = (root / "panel" if directory == root else directory) / "gold.json"
        answers = json.loads(path.read_bytes())
        for uid, urls in sorted(answers.items()):
            if not uid.startswith(prefix):
                continue
            _, row, digest = run38.read(directory / "runs" / uid / "entity42")
            title = next(f["item"]["title"] for f in row["trace"] if f["action"] == "reference")
            opened = [f["item"] for f in row["trace"] if f["action"] == "inspect"]
            labels = [i for i, item in enumerate(opened) if item["url"] in urls]
            examples.append(
                dict(
                    journal=digest,
                    rows=s.evidence(title, opened, row["verification"]),
                    labels=labels,
                    required=len(urls),
                )
            )
    if len(examples) != 72 or len({x["journal"] for x in examples}) != 72:
        raise ValueError("wrong development set")
    return examples


def utility(case, picks, pref):
    """Exact set plus asymmetric losses. Missed retrieval counts as a miss too."""
    good = len(set(picks) & set(case["labels"]))
    extra = len(picks) - good
    missing = case["required"] - good
    fp, fn = {"precision": (2.0, 0.5), "balanced": (1.0, 1.0), "recall": (0.5, 2.0)}[pref]
    return float(extra + missing == 0) - (fp * extra + fn * missing) / case["required"]


def fit(data):
    ctx = [s.context(c["rows"]) for c in data]
    scores = [
        {
            p: {r: utility(c, s.choose(c["rows"], r, preference=p), p) for r in s.RULES}
            for p in s.OBJECTIVES
        }
        for c in data
    ]

    def best(indices):
        winners = {}
        value = 0.0
        for pref in s.OBJECTIVES:
            total = {r: math.fsum(scores[i][pref][r] for i in indices) for r in s.RULES}
            winners[pref] = max(total, key=total.__getitem__)
            value += total[winners[pref]]
        return winners, value

    def grow(indices, depth):
        rules, before = best(indices)
        node: dict = dict(tasks=len(indices), rules=rules)
        if depth >= 1 or len(indices) < 48:
            return node
        gain = 1.5
        split = None
        for feature in ctx[0]:
            values = sorted({ctx[i][feature] for i in indices})
            for a, b in zip(values, values[1:], strict=False):
                cut = (a + b) / 2
                left = [i for i in indices if ctx[i][feature] <= cut]
                right = [i for i in indices if ctx[i][feature] > cut]
                if min(len(left), len(right)) < 24:
                    continue
                extra = best(left)[1] + best(right)[1] - before
                if extra > gain + 1e-9:
                    gain = extra
                    split = feature, cut, left, right
        if split:
            feature, cut, left, right = split
            node.update(
                split=feature, cut=cut, left=grow(left, depth + 1), right=grow(right, depth + 1)
            )
        return node

    return dict(version=43, tree=grow(list(range(len(data))), 0))


def validation(data):
    results = []
    for k in range(6):
        model = fit([c for i, c in enumerate(data) if i % 6 != k])
        for c in data[k::6]:
            for pref in s.OBJECTIVES:
                for variant in ("review", "global", "tree"):
                    picks = (
                        s.choose(c["rows"], "review")
                        if variant == "review"
                        else s.select(c["rows"], pref, model, fixed=variant == "global")["selected"]
                    )
                    score = utility(c, picks, pref)
                    results.append((variant, pref, score))
    return {
        p: {
            v: round(
                math.fsum(x for method, pref, x in results if method == v and pref == p)
                / len(data),
                6,
            )
            for v in ("review", "global", "tree")
        }
        for p in s.OBJECTIVES
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("history", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    examples = extract(args.history)
    args.output.mkdir(exist_ok=True, parents=True)
    for name, obj in (
        ("development", examples),
        ("validation", validation(examples)),
        ("model43", fit(examples)),
    ):
        (args.output / (name + ".json")).write_bytes(wdc38._encode(obj))
