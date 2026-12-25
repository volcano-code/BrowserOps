"""The optional language pass must preserve URLs, original requests and ambiguity."""

import pytest

from browserops_agent import product_evidence as ev
from browserops_demo.market import MarketQuestion
from evals.miniwob import intent41 as intent
from evals.miniwob import native35, shop39

REF = "http://localhost:18082/product/blue-speaker"


@pytest.mark.parametrize(
    "clause",
    [
        "No alternatives",
        "do not show a replacement",
        "skip accessories, substitutes and batteries",
        "excluding the source store, alternatives and bundles",
        "not an alternative",
    ],
)
def test_negative_is_not_a_positive_substitution_request(clause):
    task = f"See {REF} and find the same product elsewhere. {clause}."
    revised, change = intent.normalize(task)
    assert change == "excluded_substitute"
    assert native35.references(revised) == [REF]
    assert ev.relation_for(revised, "substitute", True) == "same"


@pytest.mark.parametrize(
    "clause",
    [
        "A replacement for the same model",
        "Show alternative versions",
        "Find the same product or alternatives",
        "A universal remote, not an alternative",
    ],
)
def test_positive_or_unresolved_relation_stays_untouched(clause):
    task = f"See {REF} then look for {clause}"
    assert intent.normalize(task) == (task, "unchanged")


def test_split_objectives_are_conservative():
    pair = "Get the best price for each of TX101 and GH221. Require whole tokens in titles."
    assert intent.normalize(pair)[1] == "independent_minima"
    for extra in (
        " or a similar product",
        " in the same store",
        " below €300",
        " plus GG313",
        " combined",
        " over 99",
    ):
        assert intent.normalize(pair + extra)[1] == "unchanged"
    assert intent.normalize(pair.replace("GH221", "TX101"))[1] == "unchanged"


def test_alias_is_bound_to_new_sources_and_preserves_instructions(monkeypatch):
    assert shop39.POLICIES[MarketQuestion(question="x", arm="intent41").arm] == intent.research
    assert "intent41.py" in intent.sources()
    prefix = "<instructions>No alternatives allowed</instructions>\n<task>"
    body = f"Find the identical item. No alternatives. See {REF}"
    goal = prefix + body + "</task>"
    log = {}
    monkeypatch.setattr(intent.agency41, "research", lambda g, *args: g)
    result = intent.research(goal, intent.NAME, None, None, log)
    assert result.startswith(prefix) and result.endswith(REF + "</task>")
    assert log["normalization"] == "excluded_substitute"
