"""Cross-shop offer alignment from visible titles, with no store or task identifiers."""

from __future__ import annotations

import json
import math
import re
import unicodedata
from difflib import SequenceMatcher
from pathlib import Path

from browserops_agent import routing41

WEIGHTS = Path(__file__).with_name("data") / "model42.json"
STOP = set(
    "of to from with the by in on and for new us uk buy free model product sale online".split()
)
UNIT = re.compile(r"\d+(?:gb|tb|mb|mp|mm|cm|inch|mah|hz|ghz|mhz|w|v|ml|kg|ft)")
FIELDS = (
    "semantic",
    "word_dice",
    "word_containment",
    "char_dice",
    "sequence",
    "numeric",
    "code_match",
    "code_disjoint",
    "long_number",
    "first_term",
    "unit_disjoint",
    "variant_conflict",
    "exact_part",
    "length_ratio",
    "code_prefix",
    "numeric_disjoint",
)
# Calibration and routing are trained separately for each representation.
PROFILES = {
    "full": tuple(range(len(FIELDS))),
    "dense": (0,),
    "lexical": tuple(range(1, len(FIELDS))),
}


def document(text: str) -> dict:
    norm = unicodedata.normalize("NFKC", text).casefold()
    tokens = re.findall(r"[^\W_]+", norm)
    words = [w for w in tokens if w not in STOP and len(w) > 1]
    compact = "".join(tokens)
    units = set(UNIT.findall(compact))
    codes = {
        w
        for w in words
        if len(w) >= 4
        and not UNIT.fullmatch(w)
        and any(c.isdigit() for c in w)
        and any(c.isalpha() for c in w)
    }
    # Distinctive pieces survive variation in punctuation, brand prefixes and model spacing.
    nums = set(re.findall(r"\d{2,}", norm))
    grams = {compact[i : i + 3] for i in range(len(compact) - 2)}
    return dict(
        words=set(words),
        first=words[0] if words else "",
        codes=codes,
        nums=nums,
        units=units,
        grams=grams,
        compact=compact,
    )


def dice(a, b):
    return 2 * len(a & b) / max(1, len(a) + len(b))


def features(a: str, b: str, similarity: float):
    if not math.isfinite(similarity) or abs(similarity) > 1.01:
        raise ValueError("invalid cosine")
    x, y = document(a), document(b)
    u, v = x["words"], y["words"]
    c, d = x["codes"], y["codes"]
    m, n = x["nums"], y["nums"]
    left, right = x["compact"], y["compact"]
    conflict = routing41.features(a, b)
    return [
        float(z)
        for z in (
            similarity,
            dice(u, v),
            len(u & v) / max(1, min(len(u), len(v))),
            dice(x["grams"], y["grams"]),
            SequenceMatcher(None, min(left, right), max(left, right), autojunk=False).ratio(),
            dice(m, n),
            bool(c & d),
            bool(c and d and not c & d),
            any(len(k) >= 5 for k in m & n),
            bool(x["first"] and x["first"] == y["first"]),
            bool(x["units"] and y["units"] and not x["units"] & y["units"]),
            bool(conflict["conflicts"]),
            conflict["exact_part"],
            min(len(left), len(right)) / max(1, len(left), len(right)),
            any(i != j and (i.startswith(j) or j.startswith(i)) for i in c for j in d),
            bool(m and n and not m & n),
        )
    ]


def sigmoid(x):
    if not math.isfinite(x):
        raise ValueError("invalid logit")
    return 1 / (1 + math.exp(-max(-40, min(40, x))))


def logit(values, fit):
    return fit["bias"] + math.fsum(
        (x - m) * w for x, m, w in zip(values, fit["mean"], fit["weights"], strict=True)
    )


def score(values, model, *, raw=False):
    profile = model["profile"]
    z = logit([values[i] for i in PROFILES[profile]], model["fit"])
    cal = model["calibration"]
    p = sigmoid(z if raw else cal["slope"] * z + cal["offset"])
    return dict(raw=round(sigmoid(z), 8), probability=round(p, 8))


def route_inputs(values, probability, profile):
    return [probability] + [values[i] for i in PROFILES[profile] if i in (0, 1, 6, 7, 11, 12, 14)]


def decide(values, model, *, raw=False, fixed=False):
    stats = score(values, model, raw=raw)
    p = stats["probability"]
    if fixed:
        action = "accept" if p >= 0.5 else "reject"
    else:
        node = model["tree"]
        inputs = route_inputs(values, p, model["profile"])
        while "action" not in node:
            node = node["left" if inputs[node["feature"]] <= node["cut"] else "right"]
        action = node["action"]
    if action not in ("accept", "reject", "review"):
        raise ValueError("unknown action")
    return dict(**stats, action=action)


def load(profile="full"):
    data = json.loads(WEIGHTS.read_bytes())
    if data["fields"] != list(FIELDS) or data["profiles"][profile]["profile"] != profile:
        raise ValueError("wrong feature schema")
    return data["profiles"][profile]
