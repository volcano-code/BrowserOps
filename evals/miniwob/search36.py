"""Separate store search from detail constraints, then estimate marginal search value."""

from __future__ import annotations

import re
import unicodedata

from evals.miniwob import routes35
from evals.miniwob.gate34 import normalize

# Strip only the retrieval view. Keep terms such as DDR5, AM5, M.2 and model numbers.
_MEASURE = re.compile(
    r"(?<![\w.-])(?:\d+\s*x\s*)?\d+(?:[.,]\d+)?\s*[- ]?"
    r"(?:[kmgt]i?b(?:ps|\s*/\s*s)?|[kmg]?hz|mm|cm|m|kg|g|inches?|inch|metres?|meters?|"
    r"mp|mah|kw|w(?:atts?)?|ms|rpm|nits?|ports?|cores?|fps|pixels?|€|\$|usd|eur|dollars?)"
    r"(?!\w)|(?<![\w.-])\d+\s*x\s*\d+\b|[€$£]\s*\d+(?:[.,]\d+)?",
    re.I,
)
_QUALIFIERS = frozenset(
    "above below under over between minimum maximum up bigger smaller larger longer shorter "
    "faster fastest slowest speed read write high higher low lower capacity storage-size "
    "thin lightweight vivid colorful aesthetic stylish sleek gaming office affordable "
    "expensive powerful performance quality reliable quiet modern compact enough around "
    "black white grey gray silver gold red green blue pink brown yellow orange purple "
    "led rgb version budget supports requirement requirements please reference".split()
)


def _phrase(raw: str) -> str:
    if not raw or not raw.isprintable() or len(raw) > 256:
        return ""
    text = unicodedata.normalize("NFKC", raw).replace("×", "x")
    text = _MEASURE.sub(" ", re.sub(r"[<>]=?(?=\s*\d)", " above ", text))
    text = re.sub(
        r"(?:[<>]=?|\b(?:over|under|below|above|at least|at most|more than|less than))"
        r"\s*\d+(?:[.,]\d+)?\b",
        " ",
        text,
        flags=re.I,
    )
    if routes35._BAD.search(text):
        return ""
    words = []
    for token in routes35._tokens(text):
        if token.casefold() in _QUALIFIERS:
            continue
        if re.fullmatch(r"\d+(?:\.\d+)?", token):
            # Bare quantities and thresholds are weak keywords. Preserve separated
            # series numbers after a short model prefix, e.g. "ABC 2400".
            if not words or not re.fullmatch(r"[A-Z]{1,4}|[A-Za-z]\d|[a-z]{1,3}", words[-1]):
                continue
        words.append(token)
    return routes35._short(" ".join(words))


def build(task: str, relation: str, reference: dict | None, plan: dict) -> list[str]:
    """Make at most six short routes from task text, purchase type and visible facts."""
    if relation not in ("direct", "compatible", "substitute", "same"):
        raise ValueError("unknown relation")
    subject = re.split(
        r"\b(?:with|which|that|without|except|if|for this|for the|according)\b|[:;]",
        task,
        maxsplit=1,
        flags=re.I,
    )[0]
    natural = _phrase(subject)
    query, category, anchor, alt = (
        _phrase(plan.get(k, "")) for k in ("query", "category", "anchor", "alternative")
    )
    target = routes35._kind(category or natural or query)
    alias = routes35._ALIAS.get(target.casefold(), "")
    title = (reference or {}).get("title", "")
    code = routes35._code(routes35._tokens(_phrase(title[:158])))
    if relation == "same":
        raw = [code, query, anchor, alt, _phrase(title), target, alias]
    elif relation == "direct":
        sku = routes35._code(query.split()) or routes35._code(anchor.split())
        raw = [query, sku, anchor, alt, target, alias, natural]
    else:
        # Do not retrieve the source device as the requested part or a substitute.
        facts = title + " " + (reference or {}).get("description", "")
        standards = routes35._INTERFACE.findall(facts)
        if re.search(r"\b(cpu|processor)\b", target, re.I):
            standards = [x for x in standards if re.match(r"am|fm|lga|tr|str|sp|swrx", x, re.I)]
        elif re.search(r"\b(ram|memory)\b", target, re.I):
            standards = [x for x in standards if x.lower().startswith("ddr")]
        specific = (
            f"{target} {standards[0]}" if standards and target and relation == "compatible" else ""
        )
        raw = [query, specific, target, alias, alt, anchor, natural]
        if code:
            sku_tokens = set(normalize(code).split())
            raw = [term for term in raw if not sku_tokens <= set(normalize(term).split())]
    return routes35._unique(raw)[:6]


def _evidence(history: list[dict], key: str) -> tuple[int, int]:
    relevant = [r for r in history if normalize(r["term"]) == key]
    hit = {str(r["shop"]) for r in relevant if r["added"] > 0}
    miss = {
        str(r["shop"])
        for r in relevant
        if not r["cards"]
        or (not r["added"] and (r.get("opened", 0) > 0 or not r.get("novel", r["cards"])))
    }
    return len(hit), len(miss - hit)


def choose(
    routes: list[str], history: list[dict], site: str, proposal: str = "", gap: str = ""
) -> str:
    """Propagate productive queries, discount repeated fruitless detail visits."""
    proposal = _phrase(proposal)
    viable = []
    for term in routes:
        hit, miss = _evidence(history, normalize(term))
        if hit or miss < 2:
            viable.append(term)
    if proposal:
        hit, miss = _evidence(history, normalize(proposal))
        if miss >= 2 and not hit:
            proposal = ""
    if not viable and any(str(r["shop"]) == str(site) for r in history):
        return ""
    return routes35.choose(viable or routes, history, site, proposal, gap)


def forecast(
    history: list[dict], site: str, term: str, move: str, has_next: bool, remaining: int
) -> dict:
    """Heuristic net value, not a calibrated probability. Input excludes answer keys.

    Pass the latest listing in history and the proposed query (current query for a
    page turn). Remaining actions must already exclude other stores and submission.
    """

    def stop(reason):
        return dict(allow=False, value=0.0, reasons=[reason])

    local = [r for r in history if str(r["shop"]) == str(site)]
    if not local or history[-1] != local[-1]:
        return stop("no_current_listing")
    if move not in ("retry", "next_page") or not normalize(term) or routes35._BAD.search(term):
        return stop("no_probe")
    page = move == "next_page"
    # Allow a listing plus at least one detail and a spare back action.
    cost = 4 if page else 5
    if remaining < cost:
        return stop("reserved_budget")
    last = local[-1]
    prior, key = normalize(last["term"]), normalize(term)
    hit, miss = _evidence(history, key)
    cards = last["cards"]
    fresh = min(1, last.get("novel", cards) / max(1, cards))
    conversion = min(1, last["added"] / max(1, last.get("opened", last["added"])))
    if page:
        if not has_next or key != prior or not cards:
            return stop("no_continuation")
        if not last["added"] or fresh < 0.4:
            return stop("low_marginal_yield")
        value = 0.2 + 0.28 * fresh + 0.35 * conversion
        reasons = ["novel_listings", "viable_details"]
    else:
        if any(normalize(r["term"]) == key for r in local):
            return stop("duplicate_query")
        if not hit and miss >= 2:
            return stop("failed_across_stores")
        source, target = set(prior.split()), set(key.split())
        if source < target and not cards:
            return stop("narrower_empty_query")
        if last["added"]:
            return stop("current_query_productive")
        if target < source:
            value, reasons = 0.72, ["relax_query"]
        elif not cards:
            value, reasons = 0.58, ["empty_listing_new_route"]
        elif last.get("opened") and fresh >= 0.4:
            value, reasons = 0.43, ["details_rejected"]
        else:
            value, reasons = 0.32, ["weak_page_signal"]
        if hit:
            value += 0.17
            reasons.append("worked_elsewhere")
    if miss:
        value -= min(0.24, 0.14 * miss)
        reasons.append("prior_misses")
    if remaining < cost + 4:
        value -= 0.13
        reasons.append("low_slack")
    value = round(max(0.0, min(1.0, value)), 3)
    return dict(allow=value >= 0.55, value=value, reasons=reasons)
