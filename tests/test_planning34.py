from __future__ import annotations

import json
from copy import deepcopy

import jsonschema
import pytest

from evals.miniwob import panels34, planning34


class Mall:
    def __init__(self, cards):
        self.cards = cards
        self.used = 0
        self.searches = []
        self.details = []
        self.has_next = False

    def search(self, site, term):
        self.searches.append((site, term))
        self.used += 3
        return self.cards.get(site, [])

    def inspect(self, site, index):
        self.used += 1 + int(bool(self.details) and site == self.details[-1][0])
        self.details.append((site, index))
        return self.cards[site][index]

    def submit(self, urls):
        self.used += 3
        assert self.used <= 60
        return urls


def model(req, stage, at, feedback):
    data = json.loads(req.messages[1]["content"])
    result = {}
    fields = req.response_schema["properties"]
    assert isinstance(fields, dict)
    for key, field in fields.items():
        if key == "mode":
            result[key] = "lowest"
        elif key in ("query", "backup"):
            result[key] = "Acme Z90 32GB" if key == "query" else "Acme"
        elif key == "milestones":
            result[key] = ["check"]
        elif key == "open":
            result[key] = []
        elif key.startswith("r") and key[1:].isdigit():
            result[key] = "+"
        elif "enum" in field:
            result[key] = field["enum"][0]
        else:
            result[key] = ""
    assert "answers" not in data
    jsonschema.validate(result, req.response_schema)
    return result


def test_coverage_and_unverified_price_collapse():
    task = "Find the cheapest offer for each storage size of the Acme Z90."
    cards = {
        k: [dict(title="Acme Z90 " + v, price=str(k), url=f"u{k}")]
        for k, v in enumerate(["1TB", "2TB", "1 TB", "2TB"], 1)
    }
    for arm in panels34.ARMS[1:]:
        browser = Mall(cards)
        log = {}
        urls = planning34.research(task, arm, browser, model, log)
        assert browser.searches == [(i, "Acme Z90") for i in range(1, 5)]
        assert urls == (["u1"] if arm == "no_verify34" else ["u1", "u2"])


def test_bounded_fallback_even_when_all_stores_empty():
    for arm, expected in (("verify34", 5), ("no_gate34", 8), ("no_verify34", 5)):
        browser = Mall({})
        assert not planning34.research("Find Acme Z90", arm, browser, model, {})
        assert len(browser.searches) == expected


def test_freeze_and_overlap(monkeypatch):
    assert len(list(panels34.registry())) == 96
    rows = deepcopy(panels34.CASES["fresh"])
    rows[0] = panels34.shop(panels34.panels33.SPECIFIC, 7)
    monkeypatch.setitem(panels34.CASES, "fresh", rows)
    with pytest.raises(ValueError, match="reused"):
        panels34.validate()


def test_select_duplicates_conflicts_and_bound():
    ids = {str(k): {"title": f"Drive {size}TB"} for k, size in enumerate([1, 2, 1, 1], 1)}
    assert planning34.choices("Drive 1TB", ids, ["2", "1"], "", 2) == ["1", "3"]
    with pytest.raises(ValueError):
        planning34.queries("abc", {"query": " ", "backup": ""})
