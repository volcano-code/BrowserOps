"""Secondary test of a post-review decision, separate from the frozen primary study."""

from __future__ import annotations

import json
import math
from contextlib import contextmanager

from browserops_agent import entity42
from evals.miniwob import agency42
from evals.miniwob import run42 as r

NAME = "fusion42"
LOCK = {
    "tasks.json": "248a665bec597ec4a724baf847bd2957eb3343f912921b331352d29f2dc1bbca",
    "gold.json": "f483a7e7bd169c606847824a48d09cee04eea1fa2831486cc03da5003f066a96",
}


@contextmanager
def study():
    """Registration is scoped to this single-purpose evaluation process."""
    r.check("support" not in r.LOCK, "already registered")
    r.LOCK["support"] = LOCK
    try:
        yield
    finally:
        del r.LOCK["support"]


def cases(root):
    folder = root / "support"
    r.check(r.p.manifest(folder) == LOCK, "changed secondary tasks")
    labels = json.loads((folder / "gold.json").read_bytes())
    for c in json.loads((folder / "tasks.json").read_bytes()):
        g = labels[c["id"]]
        r.Offline(folder, c, g)
        yield c, g


def logodds(p):
    p = max(1e-6, min(1.0 - 1e-6, p))
    return math.log(p / (1 - p))


def fit(rows):
    """Regularize the vote-specific log-odds adjustment toward zero, preserving score order."""
    result = {}
    for name in ("eligible", "different", "unknown"):
        examples = [(logodds(p), y) for p, v, y in rows if v == name]
        b = 0.0
        for _ in range(20):
            predicted = [entity42.sigmoid(x + b) for x, _ in examples]
            grad = math.fsum(predicted) - sum(y for _, y in examples) + 2 * b
            curvature = math.fsum(q * (1 - q) for q in predicted) + 2.0
            b -= grad / curvature
        result[name] = dict(offset=round(b, 8), n=len(examples), hits=sum(y for _, y in examples))
    return result


def learn(root):
    metadata = json.loads((root / "probe/clusters.json").read_bytes())
    reserved = {metadata[u] for _, g in cases(root) for u in g}
    r.check(len(reserved) == 24, "repeated secondary entity")
    examples = []
    omitted = 0
    journals = {}
    for group, c, g in r.assignments(root):
        if len(r.arms_for(c)) == 2:
            continue
        _, row, key, _ = r.confirmed(root / "runs" / c["id"] / r.NEW, group, c, g)
        journals[c["id"]] = key
        r.check(not reserved.intersection(metadata[u] for u in g), "overlap")
        log = row["verification"]
        opened = [f["item"]["url"] for f in row["trace"] if f["action"] == "inspect"]
        for i, u in enumerate(opened, 1):
            k = f"r{i}"
            if k not in log["challenge"]:
                continue
            if metadata[u] in reserved:
                omitted += 1
                continue
            examples.append((log["checks"][k]["probability"], log["challenge"][k], int(u in g)))
    return dict(journals=journals, excluded=omitted, table=fit(examples))


def adjudicate(ask, log, table):
    def call(req, stage, at, feedback):
        original = ask(req, stage, at, feedback)
        if stage != "challenge":
            return original
        log["model_verdicts"] = original.copy()
        adjusted = {}
        for k, vote in original.items():
            p = log["checks"][k]["probability"]
            revised = entity42.sigmoid(logodds(p) + table[vote]["offset"])
            log["checks"][k]["combined"] = round(revised, 8)
            adjusted[k] = "eligible" if revised >= 0.5 else "unknown"
        return adjusted

    return call


def research(goal, browser, ask, log, table):
    return agency42.research(goal, r.NEW, browser, adjudicate(ask, log, table), log)
