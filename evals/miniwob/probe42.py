"""Component-only shadow test. Exclude the browser tasks' entities before candidate retrieval."""

from __future__ import annotations

import argparse
import json
import math
from collections import Counter, defaultdict
from pathlib import Path
from urllib.parse import urlsplit

from browserops_agent import entity42 as e
from browserops_agent import trace
from evals.miniwob import rank37, run42, train42
from evals.miniwob import wdc38 as w

CLUSTERS = "7c458fad0085c6136b2b7d6cafa8b761a229f6dc7018a709c1f5201badf9bbbc"
check = run42.check


def excluded(root, labels):
    seen = set()
    families = defaultdict(set)
    for url, label in labels.items():
        families[label].add(url)
    for _, case, gold in run42.assignments(root):
        if case["family"] == "literal":
            continue
        (ref,) = run42.native35.references(case["goal"])
        label = labels[ref]
        answers = {u for u in families[label] if urlsplit(u).netloc != urlsplit(ref).netloc}
        check(set(gold) == answers and label not in seen, "entity leakage or missing counterpart")
        seen.add(label)
    check(len(seen) == 48, "browser partition")
    from evals.miniwob import fusion42

    for case, gold in fusion42.cases(root):
        (ref,) = run42.native35.references(case["goal"])
        k = labels[ref]
        check(
            k not in seen
            and set(gold) == {u for u in families[k] if urlsplit(u).netloc != urlsplit(ref).netloc},
            "secondary partition",
        )
        seen.add(k)
    check(len(seen) == 72, "probe leakage")
    return seen


def ranks(order, answers):
    matches = [i for i, url in enumerate(order, 1) if url in answers]
    return dict(
        top1=int(1 in matches),
        top5=sum(i <= 5 for i in matches),
        rr=1 / matches[0] if matches else 0.0,
        ap=math.fsum(j / i for j, i in enumerate(matches, 1)) / len(answers),
    )


def probe(root):
    labels = root / "probe/clusters.json"
    catalog = root / "panel/catalog.json"
    check(run42.p.sha(labels) == CLUSTERS and run42.p.sha(catalog) == run42.CATALOG, "changed data")
    labels = json.loads(labels.read_bytes())
    catalog = json.loads(catalog.read_bytes())
    check(catalog.keys() == labels.keys() and len(set(labels.values())) == 600, "label coverage")
    used = excluded(root, labels)
    vectors = {}
    for line in (root / "probe/vectors.jsonl").read_text().splitlines():
        vectors.update(json.loads(line))
    with rank37.capture(vectors, replay=True):
        encodings = dict(
            zip(catalog, rank37.vectors([x["title"] for x in catalog.values()]), strict=True)
        )
    entities = defaultdict(list)
    subset = {}
    for u, label in labels.items():
        if label not in used:
            entities[label].append(u)
            subset[u] = catalog[u]
    store = w.Storefront(subset)
    models = {k: e.load(k) for k in e.PROFILES}
    scored = defaultdict(list)
    totals = defaultdict(Counter)
    rows = []
    for urls in entities.values():
        ref = min(urls)
        origin = "http://" + urlsplit(ref).netloc
        truth = {u for u in urls if not u.startswith(origin + "/")}
        if not truth:
            continue
        query = catalog[ref]["title"][:155]
        candidates = [
            u for site in w.SHOPS.values() if site != origin for u in store.results(site, query)[:8]
        ]
        items = {}
        for url in candidates:
            cosine = math.fsum(a * b for a, b in zip(encodings[ref], encodings[url], strict=True))
            features = e.features(catalog[ref]["title"], catalog[url]["title"], cosine)
            items[url] = {k: e.score(features, model)["probability"] for k, model in models.items()}
            items[url]["raw"] = e.score(features, models["full"])["raw"]
            for k, v in items[url].items():
                scored[k].append((v, int(url in truth)))
        result = {}
        for k in models:
            ranking = sorted(candidates, key=lambda u: -items[u][k])
            result[k] = ranks(ranking, truth)
            totals[k].update(result[k])
        rows.append(
            dict(
                reference=ref,
                required=len(truth),
                visible=len(truth.intersection(candidates)),
                candidates=len(candidates),
                metrics=result,
            )
        )
    n = len(rows)
    return dict(
        entities=len(entities),
        eligible=n,
        same_store=len(entities) - n,
        required=sum(v["required"] for v in rows),
        visible=sum(v["visible"] for v in rows),
        metrics={
            k: dict(top1=v["top1"], top5=v["top5"], mrr=v["rr"] / n, mean_ap=v["ap"] / n)
            for k, v in totals.items()
        },
        calibration={k: train42.metrics(v) for k, v in scored.items()},
        rows=rows,
    )


def main():
    cli = argparse.ArgumentParser()
    cli.add_argument("root", type=Path)
    cli.add_argument("--verify", action="store_true")
    args = cli.parse_args()
    report = probe(args.root)
    path = args.root / "probe/summary.json"
    if path.exists() or args.verify:
        check(json.loads(path.read_bytes()) == report, "changed shadow report")
    else:
        trace.write_json(path, report)
    print({k: v for k, v in report.items() if k != "rows"})


if __name__ == "__main__":
    main()
