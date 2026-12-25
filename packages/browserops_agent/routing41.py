"""Evidence-bound strategy dispatch. No access to benchmark labels, ids or store catalogues."""

from __future__ import annotations

import re
from dataclasses import replace
from decimal import Decimal, InvalidOperation

from browserops_agent import part_numbers, precision
from browserops_agent import product_evidence as ev

_CODE = re.compile(r"\b(?=[a-z0-9-]*\d)[a-z]{1,8}[a-z0-9]*\d[a-z0-9-]{1,16}\b")
_QUALIFIERS = re.compile(
    r"\b(?:except|without|excluding|avoid|not|only from|under|over|at (?:least|most)|"
    r"used|new|refurbished|warranty|black|white|red|silver|wireless|bundle|colour|color|stock|"
    r"shipping|delivery|condition|cheaper than|greater than|less than|below|above|between|"
    r"contains?|exclude|excludes|avoid|limit|budget|prefer|refurb|watt|cores|included|excluding|except)\b|[€$£]"
)
_UNIT = re.compile(r"[-.]\d+(?:mp|gb|tb|mah|mhz|ghz|mm|ml|w|hz)\b", re.I)
_LENS = re.compile(r"\b(\d{1,3})(?:\s*-\s*(\d{1,3}))?\s*mm\b")
_IGNORED = {
    "from",
    "the",
    "with",
    "for",
    "and",
    "this",
    "other",
    "model",
    "offer",
    "product",
    "sale",
}


def grouped(task: str) -> tuple[str, ...]:
    text = ev.norm(task)
    if (
        _QUALIFIERS.search(text)
        or not re.search(r"\b(?:per|each) (?:model|code|sku)\b", text)
        or not re.search(r"\b(?:lowest|cheapest|minimum)\b", text)
        or "title" not in text
    ):
        return ()
    codes = tuple(dict.fromkeys(_CODE.findall(text)))
    if any(re.match(r"^(?:usb|sata|pcie|ddr|am|lga|hdmi|wifi)\d", s) for s in codes):
        return ()
    return codes if len(codes) == 2 else ()


def requirements(task, spec):
    codes = grouped(task) if spec.relation == "direct" else ()
    if codes:
        return replace(spec, codes=codes)
    return precision.refine(task, spec)


def choose(task, spec, *, fixed=False):
    if fixed:
        return "semantic", "fixed_review"
    if spec.relation == "same":
        return "identity", "reference_variant"
    if spec.relation == "direct" and grouped(task):
        return "per_model", "separate_price_minima"
    t = ev.norm(task)
    if (
        "title" in t
        and not spec.unresolved
        and not _QUALIFIERS.search(t)
        and not re.search(r"\b(?:or|either)\b", t)
    ):
        if (
            len(spec.codes) == 1
            and not spec.role
            and re.search(r"\b(?:token|model code|model number|sku)\b", t)
            and not re.search(
                r"\b(?:with|support|includes?|must have|compatible|plus|by|brand|manufacturer)\b", t
            )
        ):
            return "title", "explicit_identifier"
        if (
            spec.role == "processor"
            and spec.socket
            and len(spec.codes) == 1
            and re.search(r"\b(?:only|solely)\b", t)
            and "socket" in t
        ):
            return "title", "explicit_socket_and_cpu"
    return "semantic", "open_constraints"


def features(reference: str, title: str) -> dict:
    """Handle joined vendor words and model fragments without flattening suffix differences."""

    def normalized(s):
        return precision.text(re.sub(r"(?<=[a-z])(?=[A-Z])", " ", s))

    a, b = normalized(reference), normalized(title)
    x, y = ev.tokens(a), ev.tokens(b)
    common = sorted(w for w in x & y if len(w) >= 3 and w not in _IGNORED)

    def cores(text):
        return {
            v
            for v in re.findall(r"(?<!\d)\d{3,7}[a-z]{1,3}\b", text)
            if not re.fullmatch(r"\d+(?:gb|tb|mah|mm|vol|hz|kg|mhz|ml|rpm)", v)
        }

    numeric = sorted(cores(a) & cores(b))
    equal = sorted({i for i in ev.identifiers(a) & ev.identifiers(b) if len(i) >= 5})
    reasons = []
    # A vendor may append a unit suffix to an otherwise identical part number.
    left, right = (_UNIT.sub("", s) for s in (reference, title))
    if part_numbers.conflict(left, right):
        reasons.append("compound_code")
    if any("lens" in v or "zoom" in v for v in (a, b)):
        m, n = _LENS.search(a), _LENS.search(b)
        if m and n and m.groups() != n.groups():
            reasons.append("focal_length")
    sizes = [ev.capacities(t) for t in (a, b)]
    if all(sizes) and sizes[0].isdisjoint(sizes[1]):
        reasons.append("capacity")
    # A shared exact code or multiple words can justify inspection, never automatic acceptance.
    strong = bool(equal or numeric or len(common) >= 2)
    parts = [part_numbers.numbers(t) for t in (left, right)]
    identical = any(parts[0][k] & parts[1].get(k, set()) for k in parts[0])
    return dict(
        words=common,
        cores=numeric,
        ids=equal,
        inspect=strong,
        exact_part=identical,
        conflicts=reasons,
    )


def relax(check, features):
    if not features["inspect"] or features["conflicts"]:
        return check
    out = check.copy()
    for field in ("missing", "required_missing"):
        if field in out:
            out[field] = [s for s in out[field] if s != "insufficient identity evidence"]
    if "admissible" in out:
        out["admissible"] = not (out["missing"] or out["conflicts"])
    return out


def price_groups(codes, offers):
    """Minimize within each requested group, preserving all observed price ties."""
    groups = {c: [] for c in codes}
    for k, item in offers.items():
        matched = [c for c in codes if ev.literal(item["title"], c)]
        if len(matched) != 1:
            continue
        try:
            price = Decimal(str(item["price"]))
        except InvalidOperation:
            continue
        if price.is_finite() and price >= 0:
            groups[matched[0]].append((price, k))
    result = {}
    for code, items in groups.items():
        floor = min((v for v, _ in items), default=None)
        result[code] = [k for v, k in items if v == floor]
    return result
