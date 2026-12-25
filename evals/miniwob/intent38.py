"""Disambiguate reporting language before the frozen controller's relation classifier."""

from __future__ import annotations

import re

# Restrict the rewrite to a result noun after a reporting verb. Keep the user's
# constraints on compatibility, matching accessories, versions and substitutions.
_IDENTITY = re.compile(r"\b(?:same (?:product|item)|identical|this (?:exact|specific))\b", re.I)
_REPORT = re.compile(
    r"(\b(?:submit|list|give|return|provide|report|include|output)\s+"
    r"(?:(?:the|any|all|each|every|only|other)\s+)*)matching"
    r"(?=\s+(?:(?:product|item|offer)\s+)?(?:urls?|links?|listings?|results?|offers?)\b)",
    re.I,
)


def canonicalize(question: str) -> str:
    """Leave links and genuine product requirements intact, including non-identity tasks."""
    parts = re.split(r"(https?://[^\s<>]+)", question, flags=re.I)
    if not _IDENTITY.search(" ".join(parts[::2])):
        return question
    parts[::2] = [_REPORT.sub(r"\1qualifying", phrase) for phrase in parts[::2]]
    return "".join(parts)
