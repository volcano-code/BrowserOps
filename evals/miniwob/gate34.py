"""Admit a bounded search correction from the current task's visible evidence only."""

from __future__ import annotations

import re
import unicodedata

# Keep quantities attached to their units. Preserve decimal points, plus variants and
# model numbers while treating punctuation, casing and word order as search noise.
_PART = re.compile(r"\d+(?:[.,]\d+)?|[^\W\d_]+|\+")
_UNIT = frozenset("gb tb mb kb gib mib hz ghz mhz kw w m cm mm kg g mp mah".split())
_ALIASES = {
    "gigabyte": "gb",
    "terabyte": "tb",
    "megabyte": "mb",
    "megapixel": "mp",
    "meter": "m",
    "metre": "m",
    "watt": "w",
    "inch": "in",
    "inches": "in",
}
_NOISE = frozenset(
    "a all and any at available best buy cheapest each find for from in is lowest more of "
    "offer offers on or price product products return the to with".split()
)
_CONTROL = re.compile(r"[\x00-\x1f\x7f<>|{}:]")
_LIMIT = 2


def normalize(term: str) -> str:
    """A comparison key only. Actual search terms retain the user's token order."""
    raw = unicodedata.normalize("NFKC", term).casefold().replace("×", "x")
    parts: list[str] = []
    for token in _PART.findall(raw):
        alias = _ALIASES.get(token, _ALIASES.get(token.removesuffix("s")))
        if parts and parts[-1][-1].isdigit() and (alias or token in _UNIT):
            parts[-1] += alias or token
        else:
            parts.append(token.replace(",", "."))
    return " ".join(sorted(parts))


def _anchors(text: str) -> set[str]:
    return {s for s in normalize(text).split() if len(s) > 1 or s.isdigit()} - _NOISE


def explain(
    *,
    task: str,
    site: str,
    term: str,
    alternatives: list[str],
    history: list[dict],
    cards: list[dict],
    gained: int,
    has_next: bool,
    move: str,
    gap: str,
) -> tuple[str, str, str]:
    """Return the admitted operation, actual query (if any), and a reason for replay.

    Each history entry is one listing including the current one. No state is shared
    between tasks. A visited detail is a proxy for useful evidence, not a success label.
    """
    stores = [str(row["shop"]) for row in history]
    if stores.count(site) > 1:
        return "advance", "", "site_already_corrected"
    if len(stores) - len(set(stores)) >= _LIMIT:
        return "advance", "", "correction_limit"

    target = _anchors(task)
    missing = set() if _CONTROL.search(gap) else _anchors(gap) & target
    for card in cards:
        missing -= _anchors(card["title"])
    if gained and not missing:
        return "advance", "", "no_specific_gap"
    if cards and has_next and move == "next_page":
        return "next_page", "", "more_results"
    if (cards or gained) and move != "retry":
        return "advance", "", "no_requested_rewrite"

    current = normalize(term)
    attempted = {current}
    wins: set[str] = set()
    misses: dict[str, set[str]] = {}
    # A failed fallback or two distinct misses provide negative evidence.
    # Inventories differ, so an empty first query at just one store is inconclusive.
    seen: set[str] = set()
    failed_retries: set[str] = set()
    for row in history:
        key = normalize(row["term"])
        shop = str(row["shop"])
        if shop == site:
            attempted.add(key)
        if row["added"]:
            wins.add(key)
        else:
            misses.setdefault(key, set()).add(shop)
            if shop in seen:
                failed_retries.add(key)
        seen.add(shop)

    prior = _anchors(term)
    options: list[tuple[bool, bool, str]] = []
    blocked = False
    for raw in alternatives:
        if _CONTROL.search(raw):
            continue
        query = " ".join(raw.split())
        key = normalize(query)
        tokens = _anchors(query)
        if len(query) > 80 or key in attempted or not tokens.intersection(target | prior):
            continue
        if key not in wins and (key in failed_retries or len(misses.get(key, ())) >= 2):
            blocked = True
            continue
        # A longer version of an empty query cannot relax it. For a productive page,
        # only search for a specifically requested attribute missing from its cards.
        if gained:
            if not tokens.intersection(missing - prior):
                continue
        elif prior and prior <= tokens and key not in wins:
            continue
        # Permit a single new alias, but never invent a new model number or quantity.
        unknown = tokens - target - prior
        if len(unknown) > 1 or any(c.isdigit() for word in unknown for c in word):
            continue
        options.append((key in wins, tokens < prior, query))
    if not options:
        return "advance", "", "negative_cache" if blocked else "no_supported_alternative"
    proven, _, query = max(options, key=lambda option: option[:2])
    if proven:
        return "retry", query, "prior_gain"
    if gained:
        return "retry", query, "specific_gap"
    return "retry", query, "empty_listing" if not cards else "no_details"


def choose(
    *,
    task: str,
    site: str,
    term: str,
    alternatives: list[str],
    history: list[dict],
    cards: list[dict],
    gained: int,
    has_next: bool,
    move: str,
    gap: str,
) -> tuple[str, str]:
    """The planner consumes just the action and search term."""
    action, query, _ = explain(
        task=task,
        site=site,
        term=term,
        alternatives=alternatives,
        history=history,
        cards=cards,
        gained=gained,
        has_next=has_next,
        move=move,
        gap=gap,
    )
    return action, query
