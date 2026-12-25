"""Adversarial pairs use artificial models, independent of the matched panel."""

from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from browserops_agent import market
from browserops_agent import product_evidence as ev
from browserops_agent import routing41 as route
from browserops_demo.market import MarketQuestion
from evals.miniwob import agency41 as agent
from evals.miniwob import audit41, run41, shop39

SINGLE = "Exact model code AZ123 as a token in title"
GROUP = "Model codes AZ123 and CD888. Take cheapest price per model in title."


def spec(goal):
    return route.requirements(goal, ev.parse(goal, "direct", []))


def test_select_and_fallback():
    assert route.choose(SINGLE, spec(SINGLE)) == ("title", "explicit_identifier")
    assert route.choose(GROUP, spec(GROUP))[0] == "per_model"
    assert route.choose(GROUP, spec(GROUP), fixed=True) == ("semantic", "fixed_review")
    same = ev.parse(SINGLE, "same", ["Other AZ123"])
    assert route.choose(SINGLE, same)[0] == "identity"
    assert agent.proof(SINGLE, spec(SINGLE), {"title": "A (AZ123)"})
    for title in ("Az123X", "qAZ123", "AZ1230", "AZ123_upgrade"):
        assert not agent.proof(SINGLE, spec(SINGLE), {"title": title})


@pytest.mark.parametrize(
    "extra",
    [
        " wireless",
        " with accessories",
        " by vendor",
        " or mouse",
        " under €24",
        " black",
        " new",
        " excluding bundles",
    ],
)
def test_qualified_model_keeps_review(extra):
    task = SINGLE + extra
    assert route.choose(task, spec(task))[0] == "semantic"


@pytest.mark.parametrize("extra", [" and GH701", " under 10", " silver", " over 99"])
def test_ambiguous_groups(extra):
    assert not route.grouped(GROUP + extra)
    assert not route.grouped(GROUP.replace("CD888", "USB321"))


def test_group_ties_and_untrusted_prices():
    offers = {
        "r1": dict(title="A AZ123", price="10.0"),
        "r2": dict(title="CD888", price="0.50"),
        "r3": dict(title="az123", price="10.00"),
        "r4": dict(title="CD888", price="1"),
        "r5": dict(title="CD888 AZ123", price="0"),
    }
    for i, price in enumerate(["NaN", "Inf", "-1.0", "unknown"]):
        offers[f"x{i}"] = dict(title="az123", price=price)
    assert route.price_groups(("az123", "cd888", "none"), offers) == dict(
        az123=["r1", "r3"], cd888=["r2"], none=[]
    )


@pytest.mark.parametrize(
    ("a", "b", "reason"),
    [
        ("AB-5566-1100", "AB-5566-1100B", "compound_code"),
        ("Zoom 55-250mm", "Lens 55mm", "focal_length"),
        ("Fast Disk 500GB", "Fast Disk 2TB", "capacity"),
    ],
)
def test_strong_conflict_is_symmetric(a, b, reason):
    for left, right in ((a, b), (b, a)):
        match = route.features(left, right)
        assert reason in match["conflicts"]
        original = dict(missing=["insufficient identity evidence"], conflicts=[], admissible=False)
        assert route.relax(original, match) == original


def test_joined_terms_allow_inspection_only():
    hint = route.features("CorePower 101AB", "Core Power 101AB")
    assert hint["cores"] == ["101ab"] and hint["inspect"]
    assert not route.features("AB-2121-2121", "AB-2121-2121-2MP")["conflicts"]
    check = dict(missing=["insufficient identity evidence"], admissible=False, conflicts=[])
    assert route.relax(check, hint)["admissible"]
    for field in ("missing", "conflicts"):
        changed = dict(check)
        changed[field] = ["extra condition"]
        assert not route.relax(changed, hint)["admissible"]
    assert not check["admissible"]


def setup_case():
    check = dict(conflicts=[], required_missing=[], missing=[], support=[])
    offers = {
        "r1": dict(title="AZ123", url="a", price="2"),
        "r2": dict(title="CD888", url="b", price="1"),
    }
    log: dict = dict(
        route="per_model",
        route_reason="separate_price_minima",
        guard=False,
        checks={"r1": check, "r2": dict(check, conflicts=["wrong variant"])},
    )
    return offers, log, SimpleNamespace(used=11, submit=lambda urls: urls)


def test_submit_blocks_exclusions_reports_unresolved_and_reconciles():
    offers, log, browser = setup_case()
    assert agent.submit(GROUP, spec(GROUP), [], offers, log, browser, None) == ["a"]
    assert log["unresolved_groups"] == ["cd888"]
    row: dict = dict(
        verification=log, trace=[dict(action="inspect", item=i) for i in offers.values()]
    )
    summary: dict = market.routing_summary(row)
    details = summary["details"]
    assert details[0]["groups"] == ["az123"] and details[1]["outcome"] == "constraint"
    row["trace"].pop()
    with pytest.raises(ValueError, match="incomplete"):
        market.routing_summary(row)


@pytest.mark.parametrize("urls", [["a", "a"], ["b"], ["other"]])
def test_no_unchecked_or_duplicate_proposals(monkeypatch, urls):
    offers, log, browser = setup_case()
    log.update(route="title")
    log["checks"]["r1"].update(missing=["uncertain"])
    monkeypatch.setattr(agent.agency39, "review", lambda *args: urls)
    with pytest.raises(ValueError, match="unsupported"):
        agent.submit(SINGLE, spec(SINGLE), [], offers, log, browser, None)
    assert log["route_reason"] == "missing_support"


def test_review_losses_are_not_search_or_group_losses():
    log = dict(challenge={"r1": "eligible", "r2": "unsupported", "r4": "wrong_role"})
    row = dict(
        trace=[dict(action="inspect", item=dict(url=i)) for i in "abcd"],
        host=dict(submitted="a"),
        decisions=[dict(stage="challenge")],
        verification=log,
    )
    d = audit41.diagnostics(row, ["a", "b", "c", "e"])
    assert d["reviewed"] == 3 and d["lost_after_open"] == 2 and d["rejected_by_review"] == 1


def test_market_offers_only_full_policy():
    assert MarketQuestion(question="Example", arm="adaptive41").arm in shop39.POLICIES
    assert shop39.POLICIES[run41.NEW] is agent.research
    for arm in (run41.PLAIN, run41.FIXED):
        with pytest.raises(ValidationError):
            MarketQuestion.model_validate(dict(question="Example", arm=arm))
