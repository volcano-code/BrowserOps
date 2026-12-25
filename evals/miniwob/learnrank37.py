"""Secondary experiment. Query-balanced pairwise logistic learning to rank.

Use only displayed titles and query text, with no item, locale or query identifiers
as features. Fit the same regularized ranking function with and without BGE.
"""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

from evals.miniwob import cache37, rank37, run29, verify37

LEXICAL = (
    "bm25_normalized",
    "coverage",
    "precision",
    "id_coverage",
    "phrase",
    "trigram",
    "first_words",
)
FEATURES = (*LEXICAL, "cosine", "relative_cosine")
PENALTY = 0.015
ITERATIONS = 100
RATE = 0.8


def trigrams(words):
    text = " " + " ".join(words) + " "
    return {text[i : i + 3] for i in range(len(text) - 2)}


def features(query, items, scores):
    if not items or sorted(s["index"] for s in scores) != list(range(len(items))):
        raise ValueError("unbound rank features")
    q = rank37.tokens(query)
    wanted = set(q)
    identifiers = {w for w in wanted if any(c.isdigit() for c in w)}
    grams = trigrams(q)
    phrase = " " + " ".join(q) + " "
    best = max(s["lexical"] for s in scores) or 1.0
    low = min(s["semantic"] for s in scores)
    span = max(s["semantic"] for s in scores) - low
    vectors = []
    for item, s in zip(items, sorted(scores, key=lambda s: s["index"]), strict=True):
        tokens = rank37.tokens(item["title"][:300])
        present = set(tokens)
        hit = len(wanted & present)
        values = (
            s["lexical"] / best,
            hit / max(len(wanted), 1),
            hit / max(len(present), 1),
            len(present & identifiers) / max(len(identifiers), 1),
            float(bool(q) and phrase in " " + " ".join(tokens) + " "),
            len(grams & trigrams(tokens)) / max(1, len(grams)),
            len(wanted & set(tokens[:8])) / max(1, len(wanted)),
            s["semantic"],
            (s["semantic"] - low) / max(0.05, span),
        )
        if not all(math.isfinite(x) and -1.001 <= x <= 1.001 for x in values):
            raise ValueError("feature out of bounds")
        vectors.append(values)
    return vectors


def comparisons(groups, labels):
    if len(groups) != len(labels) or {c["id"] for c, _, _ in groups} != labels.keys():
        raise ValueError("unmatched training split")
    result = []
    used = 0
    for c, scores, _ in groups:
        items = c["items"]
        truth = labels[c["id"]]
        if (
            {t["id"] for t in items} != truth.keys()
            or len(truth) != len(items)
            or not set(truth.values()) <= {"E", "S", "C", "I"}
        ):
            raise ValueError("unmatched item group")
        x = features(c["query"], items, scores)
        exact = [i for i, t in enumerate(items) if truth[t["id"]] == "E"]
        others = [i for i in range(len(items)) if i not in exact]
        if not exact or not others:
            continue
        used += 1
        weight = 1 / (len(exact) * len(others))
        for i in exact:
            for j in others:
                result.append((weight, tuple(a - b for a, b in zip(x[i], x[j], strict=True))))
    if not used:
        raise ValueError("no within-query pairs")
    return result, used


def fit(pairs, n, fields):
    dims = len(fields)
    weights = [0.0] * dims
    for _ in range(ITERATIONS):
        delta = [0.0] * dims
        for importance, diff in pairs:
            dot = sum(weights[k] * diff[k] for k in range(dims))
            residual = importance / (1 + math.exp(dot))
            for k in range(dims):
                delta[k] += residual * diff[k]
        for k in range(dims):
            weights[k] += RATE * (delta[k] / n - PENALTY * weights[k])
    return {field: round(value, 10) for field, value in zip(fields, weights, strict=True)}


def order(weights, rows):
    if set(weights) not in (set(LEXICAL), set(FEATURES)):
        raise ValueError("unknown feature set")

    def score(i):
        return math.fsum(weights.get(key, 0) * x for key, x in zip(FEATURES, rows[i], strict=True))

    return sorted(range(len(rows)), key=lambda i: (-score(i), i))


def train(root):
    verify37.checked(root / "esci" / "train.jsonl", verify37.TRAIN)
    labels = json.loads(
        verify37.checked(root / "esci" / "train-labels.json", verify37.TRAIN_LABELS)
    )
    groups = cache37.cache(root, "train", offline=True)
    pairs, n = comparisons(groups, labels)
    return dict(
        source=run29.hashes("learnrank37.py", "rank37.py", "cache37.py"),
        train=verify37.TRAIN,
        queries=len(groups),
        usable=n,
        pairs=len(pairs),
        penalty=PENALTY,
        rate=RATE,
        iterations=ITERATIONS,
        learned=fit(pairs, n, FEATURES),
        lexical_only=fit(pairs, n, LEXICAL),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    args = parser.parse_args()
    result = train(args.root)
    with (args.root / "weights.json").open("x") as file:
        json.dump(result, file, sort_keys=True, indent=2)
    print(result)


if __name__ == "__main__":
    main()
