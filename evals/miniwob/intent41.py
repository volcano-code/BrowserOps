"""Optional language repair layered over the locked adaptive policy."""

from __future__ import annotations

import re

from browserops_agent import routing41
from evals.miniwob import agency41, native35, run41

NAME = "intent41"
_EXACT = re.compile(
    r"\b(?:same (?:model|item|product|version|variant)|identical|this exact)\b", re.I
)
_NEGATED = re.compile(
    r"\b((?:no|not|without|never|exclude|excluding|skip|skipping|avoid|"
    r"(?:do not|don't|never) (?:include|return|show|list|accept))\s+"
    r"(?:(?:any|an?|the)\s+)?"
    r"(?:(?:source (?:shop|store)|reference (?:shop|store)|accessories|bundles|other variants)"
    r"\s*,\s*(?:and\s+)?)?)"
    r"(?:alternatives?|substitutes?|replacements?)\b",
    re.I,
)
_EACH = re.compile(r"\b(?:for each\b|independently|separately|do the same for\b)")
_MIN = re.compile(r"\b(?:lowest|cheapest|minimum|least expensive|best price)\b")


def normalize(task: str) -> tuple[str, str]:
    if native35.references(task):
        if _EXACT.search(task):
            revised = _NEGATED.sub(r"\1other products", task)
            if revised != task and native35.references(task) == native35.references(revised):
                return revised, "excluded_substitute"
        return task, "unchanged"
    text = task.casefold()
    # Recognize an equivalent objective only for two unqualified title tokens.
    if (
        not routing41.grouped(task)
        and _EACH.search(text)
        and _MIN.search(text)
        and re.search(r"\b(?:tokens?|standalone|stand-alone)\b", text)
        and re.search(r"\btitles?\b", text)
        and not re.search(
            r"\b(?:either|or|combined|total|sum|discount|shipping|together|instead|"
            r"same store|single shop|different shops|brand|manufacturer|from one)\b",
            text,
        )
    ):
        revised = (
            task.rstrip()
            + "\nChoose the lowest price per model. Match each whole token in the title."
        )
        if routing41.grouped(revised):
            return revised, "independent_minima"
    return task, "unchanged"


def research(goal, arm, browser, ask, log):
    if arm != NAME:
        raise ValueError("unexpected policy")
    start, marker, tail = goal.partition("<task>")
    body, end, rest = tail.partition("</task>")
    task, change = normalize(body if marker and end else goal)
    revised = start + marker + task + end + rest if marker and end else task
    if native35.references(goal) != native35.references(revised):
        raise ValueError("reference changed")
    log["normalization"] = change
    return agency41.research(revised, run41.NEW, browser, ask, log)


def sources():
    return {**run41.sources(run41.NEW), **run41.run29.hashes("intent41.py")}
