"""Post-hoc veto evaluation. Never recompute the official panel with patched decisions."""

import json
from collections import Counter
from itertools import combinations
from urllib.parse import urlsplit

from browserops_agent import part_numbers as pn
from evals.miniwob import panels38, run38, run40, wdc38

ENTITY_SHA = "5eccd227b929cefae97649c4b59a6cff8e6a5ecf2fd3fe311f25973a80639134"


def evaluate(root):
    path = root / "part_entities.json"
    run40.check(panels38.sha(path) == ENTITY_SHA, "different holdout")
    entities = json.loads(path.read_bytes())
    catalogue = wdc38._catalogue(root / "wdc")
    run40.check(
        len(entities) == 936 and set(Counter(entities.values()).values()) == {2}, "cluster mismatch"
    )
    codes = {k: pn.numbers(catalogue[k]["title"]) for k in entities}
    hosts = {u: urlsplit(u).netloc for u in entities}
    stats = {name: dict(total=0, comparable=0, blocked=0) for name in ("positive", "negative")}
    for a, b in combinations(entities, 2):
        if hosts[a] == hosts[b]:
            continue
        row = stats["positive" if entities[a] == entities[b] else "negative"]
        row["total"] += 1
        if codes[a].keys() & codes[b].keys():
            row["comparable"] += 1
            row["blocked"] += int(pn.conflict(catalogue[a]["title"], catalogue[b]["title"]))
    return stats


def diagnostic(root):
    vetoed = []
    for group, c, gold in run40.assignments(root):
        folder = root / "runs" / c["id"] / run40.NEW
        _, row, _ = run38.read(folder)
        refs = [f["item"]["title"] for f in row["trace"] if f["action"] == "reference"]
        opened = {
            f["item"]["url"]: f["item"]["title"] for f in row["trace"] if f["action"] == "inspect"
        }
        sent = row["host"]["submitted"]
        urls = [] if sent in ("", "Done") else sent.split("###")
        kept = pn.filter_same(row["verification"]["relation"], refs, opened, urls)
        if kept != urls:
            vetoed.append(
                dict(
                    group=group,
                    id=c["id"],
                    removed=len(urls) - len(kept),
                    removed_correct=len((set(urls) - set(kept)) & set(gold)),
                )
            )
    return dict(components=evaluate(root), posthoc=vetoed)
