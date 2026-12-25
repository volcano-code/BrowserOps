"""Fit compact models on disjoint development entities, using recorded BGE-M3 features."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path

from browserops_agent import entity42 as e
from evals.miniwob import rank37

COSTS = {"accept": (3.0, 0.0), "reject": (0.0, 1.0), "review": (0.18, 0.18)}


def pairs(groups):
    """Within-split hard negatives. No offer id, shop, label or URL is a feature."""
    titles = [s for pair in groups for s in pair]
    vectors = rank37.vectors(titles)
    words = [e.document(s)["words"] for s in titles]
    for i, title in enumerate(titles):
        others = [j for j in range(len(titles)) if j // 2 != i // 2]
        others.sort(key=lambda j: -e.dice(words[i], words[j]))
        for j in [i ^ 1, *others[:7]]:
            dot = math.fsum(a * b for a, b in zip(vectors[i], vectors[j], strict=True))
            yield e.features(title, titles[j], dot), int(j == i ^ 1)


def logistic(data, profile):
    cols = e.PROFILES[profile]
    n = len(data)
    mean = [math.fsum(x[j] for x, _ in data) / n for j in cols]
    scale = [
        max(0.04, math.sqrt(math.fsum((x[j] - m) ** 2 for x, _ in data) / n))
        for m, j in zip(mean, cols, strict=True)
    ]
    rows = [
        ([1.0] + [(x[j] - m) / s for j, m, s in zip(cols, mean, scale, strict=True)], y)
        for x, y in data
    ]
    w = [0.0] * (len(cols) + 1)
    # Positive weighting keeps the rare matches in the shortlist. Restore prevalence later.
    for _ in range(100):
        grad = [0.0] * len(w)
        for row, y in rows:
            d = (e.sigmoid(sum(a * b for a, b in zip(row, w, strict=True))) - y) * (4 if y else 1)
            for k, v in enumerate(row):
                grad[k] += v * d
        for k, g in enumerate(grad):
            w[k] -= 0.34 * (g / n + (0.004 * w[k] if k else 0))
    return dict(mean=mean, bias=w[0], weights=[a / b for a, b in zip(w[1:], scale, strict=True)])


def platt(rows):
    """Two-parameter logistic recalibration with a positive monotonic slope."""
    a, b = 1.0, 0.0
    if {y for _, y in rows} != {0, 1}:
        raise ValueError("calibration requires both classes")
    for _ in range(40):
        da = db = ab = 0.0
        aa = bb = 0.001
        for z, y in rows:
            p = e.sigmoid(a * z + b)
            v = p * (1 - p)
            da += (p - y) * z
            db += p - y
            aa += v * z * z
            bb += v
            ab += v * z
        det = aa * bb - ab * ab
        a = max(0.001, a - max(-1.0, min(1.0, (bb * da - ab * db) / det)))
        b -= max(-1.0, min(1.0, (aa * db - ab * da) / det))
    return dict(slope=a, offset=b)


def loss(n, hits):
    return min(((n - hits) * neg + hits * pos, name) for name, (neg, pos) in COSTS.items())


def tree(rows, depth=0):
    """Minimize held-out decision cost. Review is a budget proxy, not an oracle score."""
    n = len(rows)
    hits = sum(y for _, y in rows)
    risk, action = loss(n, hits)
    node = dict(n=n, hits=hits, action=action)
    if depth >= 4 or n < 40 or risk < 1.5:
        return node
    best = risk - 1.5
    split = None
    for j in range(len(rows[0][0])):
        ordered = sorted(rows, key=lambda r: r[0][j])
        positives = 0
        for i, (x, y) in enumerate(ordered[:-1], 1):
            positives += y
            value = x[j]
            after = ordered[i][0][j]
            if i < 20 or n - i < 20 or value == after:
                continue
            cost = loss(i, positives)[0] + loss(n - i, hits - positives)[0]
            if cost < best:
                best = cost
                split = j, (value + after) / 2
    if split is None:
        return node
    j, cut = split
    return dict(
        feature=j,
        cut=cut,
        n=n,
        hits=hits,
        left=tree([r for r in rows if r[0][j] <= cut], depth + 1),
        right=tree([r for r in rows if r[0][j] > cut], depth + 1),
    )


def metrics(scored):
    n = len(scored)
    brier = math.fsum((p - y) ** 2 for p, y in scored) / n
    bins = [[(p, y) for p, y in scored if min(9, int(p * 10)) == b] for b in range(10)]
    ece = math.fsum(abs(math.fsum(p - y for p, y in group)) for group in bins) / n
    return dict(n=n, brier=brier, ece=ece)


def train(directory):
    raw = (directory / "development.json").read_bytes()
    groups = json.loads(raw)
    vectors = {}
    for line in (directory / "vectors.jsonl").read_text().splitlines():
        vectors.update(json.loads(line))
    with rank37.capture(vectors, replay=True):
        data = {k: list(pairs(v)) for k, v in groups.items()}
    profiles = {}
    results = {}
    for profile, cols in e.PROFILES.items():
        fit = logistic(data["train"], profile)
        cal = platt([(e.logit([x[j] for j in cols], fit), y) for x, y in data["calibration"]])
        model: dict = dict(profile=profile, fit=fit, calibration=cal)
        policy = [
            (e.route_inputs(x, e.score(x, model)["probability"], profile), y)
            for x, y in data["policy"]
        ]
        model["tree"] = tree(policy)
        profiles[profile] = model
        results[profile] = {
            k: metrics([(e.score(x, model)[k], y) for x, y in data["validation"]])
            for k in ("raw", "probability")
        }
    return dict(
        fields=list(e.FIELDS),
        profiles=profiles,
        embedding=rank37.DIGEST,
        training=hashlib.sha256(raw).hexdigest(),
        costs=COSTS,
    ), results


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    parser.add_argument("--verify", action="store_true")
    args = parser.parse_args()
    params, report = train(args.directory)
    for path, obj in ((e.WEIGHTS, params), (args.directory / "validation.json", report)):
        saved = json.dumps(obj, sort_keys=True, indent=2, allow_nan=False) + "\n"
        if args.verify:
            if path.read_text() != saved:
                raise ValueError("fit mismatch")
        else:
            path.write_text(saved)
    print(json.dumps(report))


if __name__ == "__main__":
    main()
