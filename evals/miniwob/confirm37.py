"""Second, disjoint ESCI sample. Score ranking and gate forecasts, no chat decisions."""

from __future__ import annotations

import argparse
import json
import random
from pathlib import Path
from statistics import fmean

from browserops_agent import trace
from evals.miniwob import cache37, external37, learnrank37, score37, shop37, verify37, yield37
from evals.miniwob import panels37 as p

RESERVATION = "46e48305beee8f7e4e0f029920d7fd9770bab30f8bdfe8e952d9a908b114e5ab"
ARMS = ("bm25", "hybrid", "lexical_only", "learned")


def rankings(case, scores, models):
    items = case["items"]
    features = learnrank37.features(case["query"], items, scores)
    orders = dict(
        hybrid=[s["index"] for s in scores],
        bm25=[s["index"] for s in sorted(scores, key=lambda s: (-s["lexical"], s["index"]))],
    )
    for name in ("lexical_only", "learned"):
        orders[name] = learnrank37.order(models[name], features)
    return {name: [items[i]["id"] for i in order] for name, order in orders.items()}


def paired(deltas):
    rng = random.Random(370128)
    draws = sorted(fmean(rng.choices(deltas, k=len(deltas))) for _ in range(5000))
    return dict(delta=fmean(deltas), ci=[draws[124], draws[4874]])


def evaluate(case, truth, orders):
    ids = [x["id"] for x in case["items"]]
    if len(ids) != len(truth) or set(ids) != truth.keys() or not set(truth.values()) <= set("ESCI"):
        raise ValueError("incorrectly labelled group")
    exact = {k for k, v in truth.items() if v == "E"}
    values = {}
    for arm in ARMS:
        order = orders[arm]
        if sorted(order) != sorted(ids):
            raise ValueError("invalid order")
        values[arm] = dict(
            hit=int(order[0] in exact),
            top5=len(set(order[:5]) & exact),
            ndcg=score37.ndcg(order, truth, score37.GAINS["linear"]),
            script=score37.ndcg(order, truth, score37.GAINS["script"]),
            order=order,
        )
    return dict(id=case["id"], n=len(ids), e=len(exact), arms=values)


def opportunity(cases, labels):
    scores = []
    missed = 0
    for c in cases:
        history = []
        active = True
        for i in range(0, len(c["items"]), p.SIZE):
            batch = c["items"][i : i + p.SIZE]
            if history:
                f = yield37.forecast(
                    history, "1", c["query"], "next_page", True, 1, model=shop37.MODEL
                )
                active = active and f["allow"]
                exact = sum(labels[c["id"]][x["id"]] == "E" for x in batch)
                scores.append(
                    dict(
                        id=c["id"],
                        page=len(history) + 1,
                        value=f["value"],
                        allow=f["allow"],
                        reached=active,
                        gain=int(exact > 0),
                    )
                )
                if not active:
                    missed += exact
            history.append(
                dict(
                    shop="1", term=c["query"], cards=len(batch), titles=[x["title"] for x in batch]
                )
            )
    return dict(
        n=len(scores),
        positive=sum(r["gain"] for r in scores),
        skipped_e=missed,
        skipped=sum(not r["reached"] for r in scores),
        useful_skipped=sum(not r["reached"] and r["gain"] for r in scores),
        brier=fmean((r["value"] - r["gain"]) ** 2 for r in scores),
        prior_brier=fmean((score37.PRIOR - r["gain"]) ** 2 for r in scores),
        scores=scores,
    )


def aggregate(rows):
    summary = {}
    for arm in ARMS:
        samples = [r["arms"][arm] for r in rows]
        summary[arm] = dict(
            hit=sum(s["hit"] for s in samples),
            top5=sum(s["top5"] for s in samples),
            ndcg=fmean(s["ndcg"] for s in samples),
            script=fmean(s["script"] for s in samples),
        )
    intervals = {
        arm: paired([r["arms"]["learned"]["ndcg"] - r["arms"][arm]["ndcg"] for r in rows])
        for arm in ARMS[:-1]
    }
    return dict(
        n=len(rows),
        items=sum(r["n"] for r in rows),
        exact=sum(r["e"] for r in rows),
        with_e=sum(r["e"] > 0 for r in rows),
        summary=summary,
        intervals=intervals,
    )


def audit(root, *, refit=True):
    models = json.loads((root / "weights.json").read_text())
    if refit and learnrank37.train(root) != models:
        raise ValueError("different ranker")
    folder = root / "confirm"
    reserve = json.loads(verify37.checked(folder / "reservation.json", RESERVATION))
    header = json.loads(
        verify37.checked(
            folder / "manifest.json",
            "e960afb45d036eb6a332ede8e665c4b885e808f5418b53ea2ff725651a64b301",
        )
    )
    for name in ("test.jsonl", "test-labels.json"):
        verify37.checked(folder / name, header["sha256"][name])
    groups = cache37.cache(root, "confirm", offline=True)
    cases = [c for c, _, _ in groups]
    if [c["id"] for c in cases] != reserve["ids"]["test"]:
        raise ValueError("unregistered confirmation sample")
    prior = external37.cases(root / "esci") + [
        json.loads(line) for line in (root / "esci" / "train.jsonl").read_bytes().splitlines()
    ]
    for key in ("id", "query"):
        old = {c[key].casefold() for c in prior}
        new = {c[key].casefold() for c in cases}
        if len(new) != 128 or new & old:
            raise ValueError("overlapping panel")
    order = [rankings(c, s, models) for c, s, _ in groups]
    labels = json.loads((folder / "test-labels.json").read_text())
    if labels.keys() != {c["id"] for c in cases}:
        raise ValueError("wrong label set")
    rows = [evaluate(c, labels[c["id"]], o) for c, o in zip(cases, order, strict=True)]
    return dict(
        **aggregate(rows),
        vectors=sum(n for _, _, n in groups),
        opportunity=opportunity(cases, labels),
        rows=rows,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    args = parser.parse_args()
    result = audit(args.root)
    dest = args.root / "confirm.json"
    if dest.exists():
        raise FileExistsError(dest)
    trace.write_json(dest, result)
    print(result["summary"], result["intervals"])


if __name__ == "__main__":
    main()
