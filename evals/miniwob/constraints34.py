"""Check proposals against the request and visited details, before comparing prices.

These checks supplement semantic judgments. They cover explicit quantities and model
families rather than trying to infer unknown specifications from domain knowledge.
"""

from __future__ import annotations

import operator
import re
import unicodedata
from decimal import Decimal, InvalidOperation

# Use decimal prefixes for advertised storage, not the distinct binary units.
_UNITS = {
    "mb": ("storage", 1),
    "gb": ("storage", 1_000),
    "tb": ("storage", 1_000_000),
    "mm": ("length", 1),
    "cm": ("length", 10),
    "m": ("length", 1_000),
    "inch": ("length", Decimal("25.4")),
    "mp": ("camera", 1),
    "w": ("power", 1),
    "mah": ("battery", 1),
    "hz": ("frequency", 1),
    "khz": ("frequency", 1_000),
    "mhz": ("frequency", 1_000_000),
    "ghz": ("frequency", 1_000_000_000),
    "ports": ("ports", 1),
}
_VALUE = re.compile(
    r"(?<![a-z0-9.])(?:(?P<n>\d{1,2})\s*x\s*)?(?P<v>\d+(?:\.\d+)?)"
    r"[ -]*(?P<u>" + "|".join(_UNITS) + r")"
    r"(?:\s*x\s*(?P<rev>\d{1,2}))?\b(?!\s*/\s*s(?:ec)?\b)"
)
_OPS = (
    (r"(?:at least|no less than|minimum(?: of)?|>=)", operator.ge),
    (r"(?:at most|no more than|up to|maximum(?: of)?|<=)", operator.le),
    (r"(?:over|above|more than|greater than|>)", operator.gt),
    (r"(?:under|below|less than|<)", operator.lt),
)
_IGNORE = {"", "-", "exclude", "reject", "none", "no", "false", "unknown", "n/a"}
_EACH = re.compile(r"\b(?:for each|each|every|per)\b(?! (?:second|hour|minute)\b)")
_LOW = re.compile(r"\b(?:cheapest|least expensive|lowest[- ](?:priced?|cost))\b")


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKC", s).casefold().replace("×", "x")
    s = re.sub(r"(?<=\d),(?=\d)", ".", s)
    s = re.sub(r"(?<=\d)\s*(?:[″\"]|′′)", " inch ", s)
    for pattern, unit in (
        (r"met(?:er|re)s?", "m"),
        (r"centimet(?:er|re)s?", "cm"),
        (r"millimet(?:er|re)s?", "mm"),
        (r"inches", "inch"),
        (r"mega[ -]?pixels?", "mp"),
        (r"gigabytes?", "gb"),
        (r"terabytes?", "tb"),
        (r"watts?", "w"),
        (r"port", "ports"),
    ):
        s = re.sub(r"(?<![a-z])" + pattern + r"\b", unit, s)
    s = re.sub(r"\bgrey\b", "gray", s)
    return " ".join(s.split())


def _comparison(before):
    return next((fn for pattern, fn in _OPS if re.search(pattern + "$", before)), operator.eq)


def _budget(task):
    # Only unambiguous currency amounts. Never compare a model number as a price.
    for match in re.finditer(
        r"(?:[€$£]\s*(\d+(?:\.\d+)?)|"
        r"(\d+(?:\.\d+)?)\s*(?:euros?|usd|eur|dollars?)\b)",
        task,
    ):
        op = _comparison(task[: match.start()].rstrip())
        if op is not operator.eq:
            yield op, Decimal(match[1] or match[2])


def _values(text):
    for match in _VALUE.finditer(text):
        key, scale = _UNITS[match["u"]]
        count = match["n"] or match["rev"]
        value = Decimal(match["v"]) * scale
        before = text[: match.start()].rstrip()
        if count and key == "storage":
            yield "modules", Decimal(count), operator.eq
            value *= int(count)
        yield key, value, _comparison(before)
    for match in re.finditer(r"\bddr[ -]?(\d)\b", text):
        yield "ddr", Decimal(match[1]), operator.eq


def _facts(text):
    facts = {}
    for key, value, _ in _values(text):
        facts.setdefault(key, set()).add(value)
    return facts


_COLORS = re.compile(
    r"\b(?:red|orange|yellow|green|blue|purple|pink|black|white|gray|silver|gold|brown)\b"
)
_EXCLUDE = re.compile(r"\b(?:excluding |except |without |non[- ])(?:the |any )?([a-z0-9]+)")


def _models(text):
    # Letters and model numbers can be separated by a space or hyphen.
    families = {}
    text = _VALUE.sub(" ", text)
    for m in re.finditer(r"\b([a-z]{1,5})[ -]?(\d{2,6})[a-z]*\b", text):
        prefix, number = m.groups()
        if prefix in {
            "for",
            "with",
            "under",
            "than",
            "from",
            "the",
            "above",
            "least",
            "over",
            "only",
        }:
            continue
        # A word followed by an unrelated number is not a product identifier.
        if " " in m[0] and len(prefix) > 3:
            continue
        if re.match(r"\s*(?:gb|tb|mp|mhz|cm|mm|hz|inch|w)\b", text[m.end() :]):
            continue
        families.setdefault(prefix, set()).add(number)
    return families


def _compatible_negative(term, title):
    forbidden = _models(term)
    known = _models(title)
    if any(ids & known.get(key, set()) for key, ids in forbidden.items()):
        return False
    facts = _facts(title)
    return not any(value in facts.get(key, set()) for key, value, _ in _values(term))


def _conflict(task, title, description=None):
    final = description is not None
    details = title + " " + (description or "")
    required = {}
    positive = _EXCLUDE.sub("", task)
    for key, target, op in _values(positive):
        required.setdefault(key, []).append((target, op))
    facts = _facts(title)
    more = _facts(description) if description else {}
    for key, tests in required.items():
        values = facts.get(key) or more.get(key)
        if len(tests) > 1 and values:
            values = values | more.get(key, set())
        if not values:
            if final:
                return "missing:" + key
            continue
        # Enumerated alternatives use any match. Upper and lower bounds must
        # hold for the same quantity, not two different values in a listing.
        exact = {n for n, op in tests if op is operator.eq}
        bounds = [(n, op) for n, op in tests if op is not operator.eq]
        if final and len(exact) > 1 and " and " in task and " or " not in task:
            if not exact <= values:
                return "missing:" + key
        if not any((not exact or v in exact) and all(op(v, n) for n, op in bounds) for v in values):
            return "conflict:" + key
    targets = _models(positive)
    if targets:
        families = _models(title)
        if not families.keys() & targets.keys():
            families = _models(details)
        compared = [bool(ids & families[k]) for k, ids in targets.items() if k in families]
        if compared and not any(compared):
            return "conflict:model"
        if final and not compared and re.search(r"\b[a-z]{1,5}[-]?\d{2,6}\b", task):
            return "missing:model"
    for term in _EXCLUDE.findall(task):
        if re.search(r"\d", term) and not _compatible_negative(term, title):
            return "excluded:" + term
        if term not in {"a", "an"} and re.search(r"\b" + term + r"\b", title):
            if not re.search(r"(?:without |non[- ])" + term + r"\b", title):
                return "excluded:" + term
    colors = set(_COLORS.findall(positive))
    if colors:
        shown = _COLORS.findall(title) or _COLORS.findall(description or "")
        if final and not shown:
            return "missing:color"
        if shown and colors.isdisjoint(shown):
            return "conflict:color"
    return ""


def compatible(task: str, title: str) -> bool:
    """Unknown specifications are a reason to open a detail, not filter its card."""
    return not _conflict(_norm(task), _norm(title))


def _goal(task, plan, decision):
    if _LOW.search(task):
        mode = "lowest_per_group" if _EACH.search(task) else "lowest"
    elif re.search(r"\ball (?:the )?(?:matching )?offers\b", task):
        mode = "all"
    else:
        mode = decision.get("mode") or plan.get("mode")
    if mode != "lowest_per_group":
        return mode, ""
    suffix = _EACH.split(task)[-1].split(" of ")[0]
    for text in (suffix, _norm(plan.get("group_by", ""))):
        for pattern, dimension in (
            ("capacity|capacities|storage|memory|disk", "storage"),
            ("length|width|height|diagonal", "length"),
            ("color|colour", "color"),
            ("power|watt", "power"),
            ("frequency|clock|refresh", "frequency"),
        ):
            if re.search(pattern, text):
                return mode, dimension
    return mode, "label"


def _group(dimension, title, description, label):
    if not dimension:
        return "*"
    if dimension == "color":
        shades = set(_COLORS.findall(title) or _COLORS.findall(description))
        if len(shades) == 1:
            return shades.pop()
        if shades:
            return ""
    if dimension in {"color", "label"}:
        # Require a literal label in the observed evidence. A generic "+" proves nothing.
        tokens = re.findall(r"[a-z0-9]+", label)
        content = set(re.findall(r"[a-z0-9]+", title + " " + description))
        if label not in _IGNORE and tokens and set(tokens) <= content:
            return " ".join(tokens)
        return ""
    values = _facts(title).get(dimension) or _facts(description).get(dimension, set())
    if len(values) != 1:
        return ""
    return dimension + ":" + format(next(iter(values)).normalize(), "f")


def _identity(task, title):
    """Require corroboration before recovering an offer omitted by the reviewer."""
    phrase = re.search(
        r"\b(?:size|capacity|capacities|variant|version) of (?:the )?([^.?!]+)", task
    )
    if not phrase:
        return False
    terms = set(re.findall(r"[a-z0-9]+", phrase[1]))
    return len(terms) >= 2 and terms <= set(re.findall(r"[a-z0-9]+", title))


def resolve(
    task: str, offers: dict[str, dict], plan: dict, decision: dict
) -> tuple[list[str], dict]:
    """Select only observed references. Keep every price tie and a reason for each exclusion."""
    task = _norm(task)
    mode, dimension = _goal(task, plan, decision)
    limits = list(_budget(task))
    rejected = {}
    groups = {}
    prices = {}
    labels = {k: _norm(str(decision.get(k, ""))) for k in offers}
    titles = {k: _norm(v.get("title", "")) for k, v in offers.items()}
    for ref, item in offers.items():
        title = titles[ref]
        description = _norm(item.get("description", ""))
        if not item.get("url") or not title:
            rejected[ref] = "no_detail"
            continue
        problem = _conflict(task, title, description)
        if problem:
            rejected[ref] = problem
            continue
        if mode not in {"lowest", "lowest_per_group", "all"}:
            rejected[ref] = "invalid_mode"
            continue
        if mode != "all" or limits:
            try:
                price = Decimal(str(item.get("price", "")))
            except InvalidOperation:
                price = Decimal("NaN")
            if not price.is_finite() or price < 0:
                rejected[ref] = "invalid_price"
                continue
            if not all(op(price, limit) for op, limit in limits):
                rejected[ref] = "price_bound"
                continue
            prices[ref] = price
        group = _group(dimension, title, description, labels[ref])
        if not group:
            rejected[ref] = "no_group_evidence"
            continue
        groups[ref] = group
    # Identical product names at different shops are independent offers.
    accepted = {titles[k] for k in groups if labels[k] not in _IGNORE}
    restored = []
    best = {}
    for ref, group in groups.items():
        if labels[ref] in _IGNORE:
            if ref not in decision or not (
                titles[ref] in accepted or (dimension == "storage" and _identity(task, titles[ref]))
            ):
                rejected[ref] = "review"
                continue
            restored.append(ref)
        if mode != "all":
            best[group] = min(best.get(group, prices[ref]), prices[ref])
    urls = []
    selected = []
    for ref, group in groups.items():
        if ref in rejected:
            continue
        url = offers[ref]["url"]
        if mode != "all" and prices[ref] != best[group]:
            rejected[ref] = "higher_price"
        elif url in urls:
            rejected[ref] = "duplicate_url"
        else:
            urls.append(url)
            selected.append(ref)
    return urls, dict(
        mode=mode,
        dimension=dimension,
        groups=groups,
        rejected=rejected,
        selected=selected,
        restored=restored,
    )
