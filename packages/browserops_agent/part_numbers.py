"""Optional veto for conflicting compound manufacturer codes on exact-match tasks."""

from __future__ import annotations

import re
import unicodedata

_PATTERN = re.compile(r"(?<!\w)[a-z][a-z0-9]{1,18}(?:[.-][a-z0-9]{1,16}){2,8}(?![\w.-])")


def numbers(title: str) -> dict[str, set[str]]:
    source = unicodedata.normalize("NFKC", title).casefold().replace("–", "-").replace("‑", "-")
    found: dict[str, set[str]] = {}
    for match in _PATTERN.findall(source.rstrip(".")):
        parts = re.split(r"[.-]", match)
        if len(re.findall(r"\d", match)) < 5 or not any(c.isdigit() for c in parts[1]):
            continue
        found.setdefault(parts[0], set()).add("".join(parts))
    return found


def conflict(reference: str, offer: str) -> bool:
    a, b = numbers(reference), numbers(offer)
    common = set(a) & set(b)
    return bool(common and all(a[k].isdisjoint(b[k]) for k in common))


def filter_same(relation, refs, opened, proposed):
    """Only remove a proposed exact match, never add an unvisited product."""
    if len(refs) != 1 or relation != "same":
        return list(proposed)
    return [u for u in proposed if not conflict(refs[0], opened[u])]


def annotate(record: dict) -> dict:
    """Annotate a delivered, ungraded receipt only. Never edit the submitted set."""
    result = record.get("result")
    if not result or result.get("requirements", {}).get("relation") != "same":
        return record
    refs = [
        e.get("title", "")
        for e in record.get("events", [])
        if e.get("kind") == "browser" and e.get("stage") == "reference"
    ]
    if len(refs) != 1:
        return record
    warnings = [v["url"] for v in result.get("offers", []) if conflict(refs[0], v["title"])]
    return dict(record, review_urls=warnings) if warnings else record
