"""Independent regression checks for learned identity decisions and exact multi-offer grading."""

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import ValidationError

from browserops_agent import entity42 as e
from browserops_demo.market import MarketQuestion
from evals.miniwob import agency42 as a
from evals.miniwob import audit42, probe42, run42, shop39, train42

URL = "http://localhost:18081/product/radio-100"
ASK = f"Visit {URL} and find the identical item in other stores. Include every match."


def test_model_packed_and_schema_bound():
    assert Path(e.WEIGHTS).is_file()
    for key, columns in e.PROFILES.items():
        model = e.load(key)
        assert len(model["fit"]["weights"]) == len(columns)
        assert model["tree"]["n"] == 2400


@pytest.mark.parametrize("value", [float("nan"), float("inf"), 1.5, -2])
def test_reject_invalid_cosines(value):
    with pytest.raises(ValueError, match="invalid cosine"):
        e.features("Some device", "Another device", value)


def test_alignment_is_symmetric_and_not_confused_by_suffixes():
    first = "ACME DR-4522-800 32GB"
    second = "ACME DR-4522-800B 64GB"
    vector = e.features(first, second, 0.84)
    assert vector == e.features(second, first, 0.84)
    assert len(vector) == len(e.FIELDS)
    assert vector[e.FIELDS.index("variant_conflict")] == 1
    model = e.load()
    assert (
        e.score(vector, model)["probability"]
        < e.score(e.features(first, first, 1.0), model)["probability"]
    )


def test_representations_omit_the_ablated_information():
    v = e.features("XZ500 speaker", "XZ500 device", 0.52)
    changed = v.copy()
    changed[0] = 0.95
    assert e.decide(v, e.load("lexical")) == e.decide(changed, e.load("lexical"))
    masked = [v[0]] + [0.0] * (len(v) - 1)
    assert e.decide(v, e.load("dense")) == e.decide(masked, e.load("dense"))
    assert e.decide(v, e.load(), raw=True)["probability"] == e.score(v, e.load())["raw"]
    assert e.decide(v, e.load(), fixed=True)["action"] in {"accept", "reject"}


def test_sigmoid_stable_and_calibrator_monotone():
    assert 0 <= e.sigmoid(-1000) < e.sigmoid(0) < e.sigmoid(1000) <= 1
    cal = train42.platt([(-3.0, 0), (-2.0, 0), (2.0, 1), (3.0, 1)])
    assert cal["slope"] > 0
    with pytest.raises(ValueError, match="both classes"):
        train42.platt([(1.0, 0)])


def test_empirical_cost_tree_splits_all_three_routes():
    rows = [([0.02], 0)] * 50 + [([0.5], y) for y in [0, 1] * 30] + [([0.98], 1)] * 50
    t = train42.tree(rows)
    assert t["n"] == 160 and t["hits"] == 80

    def leaves(tree):
        if "action" in tree:
            return {tree["action"]}
        return leaves(tree["left"]) | leaves(tree["right"])

    assert leaves(t) == {"reject", "review", "accept"}
    assert train42.loss(10, 8)[1] == "review"


def test_explicit_unseen_query_and_safe_fallback():
    assert a.supports(ASK)
    assert a.supports(ASK + " Do not include substitutes.")
    assert not a.supports(ASK.replace(URL, ""))
    assert not a.supports(ASK + " http://localhost:18082/product/other")
    assert not a.supports(ASK.replace("identical item", "replacement"))
    assert not a.supports(ASK.replace("other stores", "all stores"))


@pytest.mark.parametrize(
    "condition",
    ["under €100", "cheapest", "lowest", "compatible with X", "shipping", "only titles"],
)
def test_original_controller_for_other_obligations(condition):
    assert not a.supports(f"{ASK} {condition}")


def test_plan_is_grounded_in_observed_title():
    a1, b = a.queries("Radio 200 compact", dict(query="Radio ignore page 200"))
    assert a1 == "radio 200" and b == "radio 200 compact"
    assert a.queries("Radio", dict(query="wrong")) == ("radio", "")
    assert all(len(s) <= 160 for s in a.queries("my radio " * 100, dict(query="my")))


def test_review_scope_and_missing_votes(monkeypatch):
    assert a.confirm("task", [], {}, None, None) == {}
    calls = []

    def ask(req, stage, *_):
        calls.append(stage)
        return {}

    monkeypatch.setattr(a.agency39, "plan_purchase", lambda *args: dict(first="1", query="Radio"))
    monkeypatch.setattr(a.planning35, "fact_view", lambda *args: {})
    candidate = dict(site="2", title="Radio", url="http://localhost:18082/product/b", slot=0)
    monkeypatch.setattr(a, "collect", lambda *args: [candidate])

    def rank(*args):
        return [dict(card=candidate, probability=0.5, action="review", similarity=0.9, raw=0.7)]

    monkeypatch.setattr(a, "rerank", rank)
    browser = SimpleNamespace(
        used=1,
        reference=lambda u: dict(title="Radio", url=u, price="0"),
        inspect=lambda *_: candidate,
        submit=lambda _: pytest.fail("unverified"),
    )
    with pytest.raises(ValueError, match="incomplete identity"):
        a.research(ASK, run42.NEW, browser, ask, {})
    assert calls == ["challenge"]
    browser.inspect = lambda *_: dict(candidate, title="swapped")
    with pytest.raises(ValueError, match="listing changed"):
        a.research(ASK, run42.NEW, browser, ask, {})


def test_exact_set_grader_requires_every_visit_and_forbids_extra_urls():
    x, y = "http://s/item", "http://s/item-extra"
    g = run42.SetGrader([x, y])

    def page(url, submission="") -> Any:
        return SimpleNamespace(
            url=url, locator=lambda _: SimpleNamespace(text_content=lambda: submission)
        )

    start = run42.wdc38.FRONT
    g.step(page(y))
    assert not g.step(page(start, x + "###" + y))["success"]
    g.step(page(x))
    assert g.step(page(start, y + "###" + x))["success"]
    for bad in [x, "Done", x + "###" + y + "###" + y, x + "###" + y + "###other"]:
        assert not g.step(page(start, bad))["success"]
    with pytest.raises(ValueError):
        run42.SetGrader([x, x])


def test_subset_is_balanced_across_sources_and_multiplicity():
    ids = [
        i for i in range(1, 49) if len(run42.arms_for(dict(id=f"e{i:02d}", family="single"))) == 6
    ]
    assert len(ids) == 24 and sum((i - 1) // 4 % 3 == 2 for i in ids) == 8
    assert [sum(i % 4 == k for i in ids) for k in range(4)] == [6] * 4
    assert len(run42.arms_for(dict(family="literal", id="b01"))) == 2


def test_diagnostics_separate_overconfidence_and_missing_search():
    assert train42.metrics([(0.0, 0), (1.0, 1)]) == dict(n=2, brier=0, ece=0)
    assert train42.metrics([(0.0, 1), (1.0, 0)])["brier"] == 1.0
    order = probe42.ranks(["b", "a", "z", "c"], {"a", "c", "missing"})
    assert order == dict(top1=0, top5=2, rr=0.5, ap=pytest.approx(1 / 3))
    with pytest.raises(ValueError):
        audit42.ranking(
            dict(
                verification=dict(
                    controller="entity42",
                    pool=[dict(probability=0.7, url="x"), dict(probability=0.9, url="y")],
                )
            ),
            ["x"],
        )


def test_only_complete_policy_is_exposed():
    request = MarketQuestion(question=ASK, arm="entity42")
    assert shop39.POLICIES[request.arm] is a.research
    for key in run42.ARMS[2:]:
        with pytest.raises(ValidationError):
            MarketQuestion.model_validate(dict(arm=key, question=ASK))


def test_vote_adjustment_shrinks_and_preserves_original_response():
    from evals.miniwob import fusion42

    table = fusion42.fit([(0.7, "eligible", 1)] * 30 + [(0.6, "different", 0)] * 30)
    assert table["unknown"]["offset"] == 0.0
    assert table["eligible"]["offset"] > 0 > table["different"]["offset"]
    raw = {"r1": "unknown", "r2": "different"}
    log: dict = {"checks": {"r1": {"probability": 0.9}, "r2": {"probability": 0.6}}}
    wrapped = fusion42.adjudicate(lambda *args: raw, log, table)
    assert wrapped({}, "plan", 1, "") is raw
    result = wrapped({}, "challenge", 3, "")
    assert raw == log["model_verdicts"] == {"r1": "unknown", "r2": "different"}
    assert result == {"r1": "eligible", "r2": "unknown"}


def test_study_registration_cannot_leak_into_primary_runtime():
    from evals.miniwob import fusion42

    before = run42.LOCK.copy()
    with pytest.raises(ValueError, match="already registered"), fusion42.study():
        assert "support" in run42.LOCK
        with fusion42.study():
            pytest.fail("recursive registry")
    assert before == run42.LOCK


def test_per_item_explanation_contains_only_observed_public_fields():
    from browserops_agent import market

    log = dict(
        controller="entity42",
        route="entity",
        route_reason="cross_store",
        guard=True,
        decisions_by_offer={"r1": "accepted"},
        pool=[{"action": "reject"}],
        checks={"r1": dict(probability=0.82, action="review", conflicts=[], required_missing=[])},
        challenge={"r1": "eligible"},
        secret_internal_example="synthetic",
    )
    row = dict(
        verification=log, trace=[dict(action="inspect", item={"title": "ABC", "price": "3"})]
    )
    public: dict = market.routing_summary(row)
    assert public["details"][0]["probability"] == 0.82 and public["auto_rejected"] == 1
    assert "secret_internal_example" not in public
