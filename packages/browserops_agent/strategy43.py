"""Select a submission policy for the entire observed set, without access to a catalogue."""

from __future__ import annotations

import json
import math
import re
from pathlib import Path

from browserops_agent import entity42

WEIGHTS = Path(__file__).with_name("data") / "model43.json"
# Minimum evidence for an eligible vote, uncertain vote and corroborated uncertain vote.
RULES = {
    "review": (0.0, 1.1, 1.1),
    "guarded": (0.68, 0.90, 0.72),
    "selective": (0.46, 0.82, 0.55),
    "recover": (0.30, 0.60, 0.35),
    "broad": (0.15, 0.46, 0.23),
    "leader": (0.33, 0.60, 0.35),
}
OBJECTIVES = ("precision", "balanced", "recall")


def objective(goal):
    high = bool(
        re.search(
            r"\b(?:prioritize precision|avoid false matches|precision first)\b|精确率优先|避免误报",
            goal,
            re.I,
        )
    )
    wide = bool(
        re.search(
            r"\b(?:prioritize recall|avoid missing genuine matches|recall first)\b|"
            r"召回率优先|避免漏报",
            goal,
            re.I,
        )
    )
    return "balanced" if high == wide else "precision" if high else "recall"


def evidence(title, opened, log):
    pool = {x["url"]: x for x in log["pool"]}
    result = []
    for i, item in enumerate(opened, 1):
        name = f"r{i}"
        row = pool[item["url"]]
        score = row["probability"]
        if (
            not math.isfinite(score)
            or not 0 <= score <= 1
            or row["action"] not in ("accept", "review")
        ):
            raise ValueError("invalid evidence")
        vote = "accept" if row["action"] == "accept" else log["challenge"][name]
        if row["action"] == "review" and vote not in ("unknown", "different", "eligible"):
            raise ValueError("bad vote")
        x = entity42.document(title)
        y = entity42.document(item["title"])
        shared = x["codes"] & y["codes"]
        strong = any(len(c) >= 5 and sum(t.isdigit() for t in c) >= 2 for c in shared)
        conflict = bool(
            (x["units"] and y["units"] and not x["units"] & y["units"])
            or (
                x["codes"]
                and y["codes"]
                and not shared
                and x["nums"]
                and y["nums"]
                and not x["nums"] & y["nums"]
            )
        )
        result.append(dict(score=score, vote=vote, strong=strong, conflict=conflict))
    return result


def context(rows):
    active = [x for x in rows if x["vote"] != "different"]
    scores = sorted([x["score"] for x in active], reverse=True) + [0.0, 0.0]
    return dict(
        count=len(active),
        top=scores[0],
        gap=round(scores[0] - scores[1], 7),
        plausible=sum(x["score"] >= 0.5 for x in active),
        certain=sum(x["vote"] == "accept" for x in active),
        unsure=sum(x["vote"] == "unknown" for x in active),
        aligned=sum(x["strong"] for x in active),
        contested=sum(x["conflict"] for x in active),
    )


def choose(rows, rule, rescue=True, *, preference="balanced"):
    floor, uncertain, aligned = RULES[rule]
    keep = []
    for i, x in enumerate(rows):
        vote = x["vote"]
        if preference == "precision" and vote != "accept":
            if x["conflict"] or (vote == "unknown" and (not x["strong"] or x["score"] < 0.72)):
                continue
        if vote == "different":
            continue
        if vote == "accept":
            keep.append(i)
        elif vote == "eligible" and (x["score"] >= floor or x["strong"] and not x["conflict"]):
            keep.append(i)
        elif (
            rescue
            and vote == "unknown"
            and not x["conflict"]
            and x["score"] >= (aligned if x["strong"] else uncertain)
        ):
            keep.append(i)
    if rule == "leader" and len(keep) > 1:
        best = max(rows[i]["score"] for i in keep)
        keep = [i for i in keep if rows[i]["vote"] == "accept" or rows[i]["score"] >= best - 0.11]
    return keep


def select(rows, preference, model, *, fixed=False, rescue=True):
    node = model["tree"]
    features = context(rows)
    if not fixed:
        while "split" in node:
            node = node["left" if features[node["split"]] <= node["cut"] else "right"]
    rule = node["rules"][preference]
    return dict(
        preference=preference,
        rule=rule,
        support=node["tasks"],
        features=features,
        selected=choose(rows, rule, rescue, preference=preference),
    )


def load():
    model = json.loads(WEIGHTS.read_bytes())
    if model["version"] != 43:
        raise ValueError("unexpected task model")
    return model
