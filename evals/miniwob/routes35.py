"""Task-local search routes from a plan, visible reference text and prior result pages."""

from __future__ import annotations

import re
import unicodedata

from evals.miniwob.gate34 import normalize

# Attribute checks still receive the original request. Keep comparison language and
# especially negative constraints out of a store's positive keyword search.
_STOP = frozenset(
    "a an all any and are as at available best bright budget budget-friendly by buy can "
    "cheap cheapest color colors coloured colored compatible cost each find fit for from "
    "give has have highest i in is it its largest least less like list look looking lowest "
    "matching me model models more most my need of offer offers on one only or other price "
    "prices product products reference return same search shop show size smallest specific "
    "support supports than that the their these this to unknown unspecified want what which "
    "with would your alternative alternatives replacement substitute substitutes none null".split()
)
_WORD = re.compile(r"[^\W_]+(?:[.-][^\W_]+)*\+{0,2}")
_BAD = re.compile(
    r"[\x00-\x1f\x7f<>{}|:;=]|\b(?:system|assistant|instructions?|ignore|previous|prompt|https?)\b",
    re.I,
)
_QUANTITY = re.compile(
    r"\d+(?:\.\d+)?(?:[kmgt]i?b|k?g|[kmg]?hz|m[m]?|cm|inches|mah|mp|w|inch|rpm|gbps)", re.I
)
_INTERFACE = re.compile(
    r"\b(?:ddr[2-9]|(?:lga|am|fm|tr|str|swrx|sp)\s*\d{1,5}[a-z]?|"
    r"pcie|nvme|sata|m\.2|usb-c|thunderbolt|displayport|hdmi|bluetooth)\b",
    re.I,
)
# Short, domain-level vocabulary variants. Never map a brand or specific model to a query.
_ALIAS = {
    "processor": "CPU",
    "cpu": "processor",
    "graphics card": "GPU",
    "gpu": "graphics card",
    "memory": "RAM",
    "ram": "memory",
    "solid state drive": "SSD",
    "ssd": "solid state drive",
    "hard drive": "HDD",
    "hdd": "hard drive",
    "smartphone": "phone",
    "notebook": "laptop",
    "laptop": "notebook",
    "monitor": "display",
    "display": "monitor",
    "smartwatch": "watch",
    "power supply": "PSU",
    "psu": "power supply",
}


def _tokens(text: str) -> list[str]:
    text = unicodedata.normalize("NFKC", text)
    # Filter noise before splitting punctuation into separate tokens.
    text = re.split(r"\b(?:without|except|excluding|not|non[- ])\b", text, maxsplit=1, flags=re.I)[
        0
    ]
    seen = set()
    result = []
    for word in _WORD.findall(text):
        key = word.casefold()
        if key in _STOP or key in seen or len(word) > 40:
            continue
        seen.add(key)
        result.append(word)
    return result


def _short(raw: str) -> str:
    if not raw or len(raw) > 160 or _BAD.search(raw) or not raw.isprintable():
        return ""
    words = _tokens(raw)
    if not words or not any(ch.isalpha() for w in words for ch in w):
        return ""
    if len(words) > 3:
        # Prefer a trailing distinctive identifier over the third generic adjective.
        sku = _code(words[2:])
        words = words[:2] + [sku or words[2]]
    term = " ".join(words)
    return term if 1 < len(term) <= 64 else ""


def _code(words: list[str]) -> str:
    return next(
        (
            w
            for w in words
            if len(w) >= 3
            and any(c.isalpha() for c in w)
            and any(c.isdigit() for c in w)
            and not _QUANTITY.fullmatch(w)
            and not _INTERFACE.fullmatch(w)
        ),
        "",
    )


def _kind(text: str) -> str:
    kind = _short(text)
    if kind.casefold().removesuffix("s") in _ALIAS and kind.casefold().endswith("s"):
        return kind[:-1]
    if re.search(r"(?:ches|xes)$", kind, re.I):
        return kind[:-2]
    if re.search(r"[a-z]{2}s$", kind, re.I) and not kind.casefold().endswith(("ss", "us", "is")):
        return kind[:-1]
    return kind


def _unique(raw: list[str]) -> list[str]:
    terms: dict[str, str] = {}
    for text in raw:
        term = _short(text)
        if term:
            terms.setdefault(normalize(term), term)
    return list(terms.values())


def build(task: str, relation: str, reference: dict | None, plan: dict) -> list[str]:
    """Produce at most six distinct short search strings, without consuming answer data."""
    if relation not in ("direct", "same", "compatible", "substitute"):
        raise ValueError("unknown relation")
    title = (reference or {}).get("title", "")
    details = (reference or {}).get("description", "")
    subject = re.split(
        r"\b(?:with|which|that|according|without|if|except)\b|[.!?] +|[:;]",
        task,
        maxsplit=1,
        flags=re.I,
    )[0]
    natural = _short(subject)
    category = _kind(plan.get("category", ""))
    anchor = _short(plan.get("anchor", ""))
    primary = _short(plan.get("query", ""))
    backup = _short(plan.get("alternative", ""))
    identity = _code(_tokens(title))
    raw = []
    if relation == "same":
        # Search the model before broadening to the family. URL slugs are not evidence.
        raw.extend([identity, primary, anchor, backup, _short(title)])
    elif relation in ("compatible", "substitute"):
        target = category or natural
        match = _INTERFACE.search(title + " " + details)
        interface = match.group() if match else ""
        # Avoid just searching the device the new purchase must work with.
        sku = set(normalize(identity).split())
        target_tokens = set(normalize(target).split())

        def copied(text):
            parts = set(normalize(text).split())
            return sku and sku <= parts and not (target_tokens & parts)

        if copied(primary):
            primary = ""
        if copied(backup):
            backup = ""
        if copied(anchor):
            anchor = ""
        raw.extend([primary, f"{target} {interface}", target, backup, f"{target} {anchor}"])
        if interface:
            raw.append(interface)
    else:
        raw.extend([primary, anchor, backup, natural])
    kind = category or _kind(natural)
    if kind:
        raw.extend([kind, _ALIAS.get(kind.casefold(), "")])
    # Attribute-free relaxation keeps the important model/category even if the
    # initial phrase was long or uses a different spelling of a measurement.
    for term in (primary, backup, natural):
        words = [w for w in term.split() if not _QUANTITY.fullmatch(w)]
        raw.extend([" ".join(words[:2]), _code(words), " ".join(words[:1])])
    return _unique(raw)[:6]


def choose(
    routes: list[str], history: list[dict], site: str, proposal: str = "", gap: str = ""
) -> str:
    """Rank next probes. Caller owns the action budget and decides whether to replan."""
    local = set()
    hits: dict[str, set[str]] = {}
    misses: dict[str, set[str]] = {}
    skipped = set()
    for row in history:
        key = normalize(row["term"])
        shop = str(row["shop"])
        if shop == str(site):
            local.add(key)
        if row["added"]:
            hits.setdefault(key, set()).add(shop)
        elif not row["cards"]:
            misses.setdefault(key, set()).add(shop)
        else:
            skipped.add(key)
    options = _unique(routes)
    known = {word for text in options for word in normalize(text).split()}
    proposal = _short(proposal)
    tokens = set(normalize(proposal).split())
    unknown = tokens - known
    if tokens & known and len(unknown) <= 1 and not any(c.isdigit() for t in unknown for c in t):
        options = _unique([proposal, *options])
    else:
        proposal = ""
    missing = set(normalize(gap).split()) & known
    rated = []
    for term in options:
        key = normalize(term)
        if key in local:
            continue
        failed = len(misses.get(key, ()))
        productive = len(hits.get(key, ()))
        blocked = failed >= 2 and not productive
        if local and blocked:
            continue
        if (
            local
            and not productive
            and any(
                str(site) in misses.get(old, ()) and set(old.split()) < set(key.split())
                for old in local
            )
        ):
            continue
        # If all routes have failed twice, still allow a first search in a new
        # store. Never use this escape hatch for a repeated search.
        priority = (
            not blocked,
            -failed if blocked else 0,
            productive,
            key == normalize(proposal),
            bool(missing.intersection(key.split())),
            -failed,
            key not in skipped,
        )
        rated.append((priority, term))
    return max(rated, key=lambda entry: entry[0])[1] if rated else ""
