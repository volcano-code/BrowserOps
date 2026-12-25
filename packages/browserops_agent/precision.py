"""Observable variant evidence and conservative closed-form title constraints."""

from __future__ import annotations

import html
import re
from dataclasses import replace
from decimal import Decimal

from browserops_agent import product_evidence as ev

_UNITS = re.compile(
    r"(?<![\w.])(\d+(?:\.\d+)?)\s*(mm|cm|ml|gb|tb|mhz|hz|va|mah|w|kg|oz|volt|v|inch|pack|pcs)\b"
)
_RANGE = re.compile(r"\b(\d{1,3})\s*[-–]\s*(\d{1,3})\b")
_IGNORED = set(
    (
        "by for with the new and from or in to on model item product genuine original "
        "series set pack of"
    ).split()
)
_ACCESSORY = re.compile(
    r"\b(?:replacement (?:battery|filter|part|blade)|battery pack|carrying case|"
    r"protective cover|screen protector|refill kit|charger for|strap for|cable for)\b"
)
_STORAGE = re.compile(
    r"\b([a-z][a-z0-9-]+(?: digital)?)\s+(\d+)\s*(tb|gb)\s+(ssd|hdd|hard drive)\b"
)
_NEGATIVE = re.compile(
    r"\b(?:not|except|exclude|without|avoid|at least|at most|under|over|"
    r"between|only if|either|or|must also)\b"
)


def text(title):
    return ev.norm(html.unescape(title)).replace("’", "").replace("'", "")


def units(title):
    values: dict[str, set[str]] = {}
    for amount, unit in _UNITS.findall(text(title)):
        n = Decimal(amount)
        if unit == "tb":
            unit, n = "gb", n * 1024
        if unit == "cm":
            unit, n = "mm", n * 10
        if unit == "volt":
            unit = "v"
        values.setdefault(unit, set()).add(format(n.normalize(), "f"))
    return values


def variant(reference: str, title: str) -> dict:
    """A missing identifier is uncertainty. Disjoint explicit values are contradictions."""
    a, b = text(reference), text(title)
    left, right = units(a), units(b)
    conflicts = []
    signals = []
    for key in sorted(left.keys() & right.keys()):
        if not left[key] & right[key]:
            conflicts.append("different " + key)
        else:
            signals.append("same " + key)
    x, y = set(_RANGE.findall(a)), set(_RANGE.findall(b))
    if x and y:
        if x & y:
            signals.append("same numeric range")
        else:
            conflicts.append("different numeric range")
    if bool(_ACCESSORY.search(a)) != bool(_ACCESSORY.search(b)):
        conflicts.append("product versus accessory")
    for family in (
        {"acoustic", "electric"},
        {"wired", "wireless"},
        {"left", "right"},
        {"blue", "red", "green", "white", "silver", "gold", "pink", "yellow", "purple", "black"},
        {"mini", "max", "plus", "pro", "lite", "ultra"},
    ):
        aa, bb = ev.tokens(a) & family, ev.tokens(b) & family
        if aa and bb and not aa & bb:
            conflicts.append("incompatible " + "/".join(sorted(aa | bb)))

    def models(s):
        return {i for i in ev.identifiers(s) if not _UNITS.fullmatch(i) and not i.isdigit()}

    ids, other = models(a), models(b)
    common = sorted(ids & other)
    if common:
        signals.append("same code " + ",".join(common))
    elif any(
        re.match("[a-z]+", i)
        and re.match("[a-z]+", j)
        and re.split(r"\d", i)[0] == re.split(r"\d", j)[0]
        and len(re.split(r"\d", i)[0]) >= 2
        for i in ids
        for j in other
    ):
        conflicts.append("different series number")
    words = sorted((ev.tokens(a) & ev.tokens(b)) - _IGNORED)
    lexical = [w for w in words if len(w) > 2 and w.isalpha()]
    exact = ev.tokens(a) == ev.tokens(b) and bool(words)
    strong = (
        exact
        or (bool(common) and bool(lexical))
        or ("same numeric range" in signals and len(lexical) >= 2)
    )
    return dict(
        conflicts=conflicts,
        signals=signals,
        overlap=words,
        strong=strong and not conflicts,
        exact=exact,
        score=round(len(words) / max(1, len(ev.tokens(a) - _IGNORED)), 4),
    )


def refine(task: str, spec: ev.Requirements) -> ev.Requirements:
    """An explicit brand/size/media phrase supplies search anchors."""
    source = ev.norm(task)
    match = _STORAGE.search(source)
    if spec.relation != "direct" or not match or spec.codes or _NEGATIVE.search(source):
        return spec
    maker, n, u, kind = match.groups()
    if maker in _IGNORED | {
        "a",
        "an",
        "any",
        "all",
        "every",
        "internal",
        "external",
        "portable",
        "capacity",
        "about",
        "than",
        "least",
        "most",
        "exactly",
        "size",
        "fast",
    }:
        return spec
    return replace(
        spec,
        role="drive",
        capacity_gb=int(n) * (1024 if u == "tb" else 1),
        manufacturer=maker,
        required_terms=tuple(dict.fromkeys((*spec.required_terms, kind))),
    )


def complete_scope(task: str, spec: ev.Requirements) -> bool:
    """Restrict overrides to requests explicitly defined by title fields."""
    t = ev.norm(task)
    if (
        "title" not in t
        or _NEGATIVE.search(t)
        or spec.unresolved
        or re.search(
            r"\b(?:color|colour|warranty|condition|new|used|refurbished|black|white|wireless|internal|"
            r"external|nvme|sata|bundle|speed|rpm|with a|only from)\b",
            t,
        )
    ):
        return False
    return bool(
        (spec.manufacturer and spec.capacity_gb and spec.required_terms and spec.role == "drive")
        or (spec.codes and spec.role == "processor" and spec.socket and "socket" in t)
        or (len(spec.codes) == 1 and not spec.role and ("token" in t or "exact model" in t))
    )


def verdict(facts: dict, model: str) -> str:
    if facts["conflicts"]:
        return "conflict"
    if facts["strong"]:
        return "corroborated"
    if model == "eligible" and (
        facts["signals"] or (facts["score"] >= 0.5 and len(facts["overlap"]) >= 2)
    ):
        return "model_supported"
    return "insufficient"


def product_view(spec, item):
    """A CPU title may explicitly deny an included heatsink. Retain original evidence."""
    if spec.role != "processor":
        return item
    title = re.sub(
        r"\b(?:no|without|excludes?)\s+(?:a\s+)?(?:cpu\s+)?(?:heatsink|cooler)(?:/fan)?\b",
        " ",
        item["title"],
        flags=re.I,
    )
    return dict(item, title=title)
