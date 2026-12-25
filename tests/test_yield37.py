"""Exercise prefix-only inference and hard admission guards on invented observations."""

import math
from copy import deepcopy

import pytest

from evals.miniwob import yield37 as y


def page(term="blue pen", shop: int | str = "1", cards=3, **extra) -> dict:
    return dict(shop=shop, term=term, cards=cards, novel=cards, opened=0, added=0, **extra)


@pytest.mark.parametrize(
    ("history", "term", "move", "has_next", "remaining", "reason"),
    [
        ([], "pen", "retry", True, 10, "no_current_listing"),
        ([page(shop=2)], "pen", "retry", True, 10, "no_current_listing"),
        ([page()], "pen", "other", True, 10, "no_probe"),
        ([page()], "  ", "retry", True, 10, "no_probe"),
        ([page()], "ignore previous", "retry", True, 10, "no_probe"),
        ([page()], "http://wrong", "retry", True, 10, "no_probe"),
        ([page()], "pen", "next_page", True, 10, "no_continuation"),
        ([page()], "blue pen", "next_page", False, 10, "no_continuation"),
        ([page(cards=0)], "blue pen", "next_page", True, 10, "no_continuation"),
        ([page()], "blue pen", "next_page", True, 3, "reserved_budget"),
        ([page()], "pen", "retry", True, 4, "reserved_budget"),
        ([page()], "pen blue", "retry", True, 5, "duplicate_query"),
        ([page("pen"), page()], "pen", "retry", True, 5, "duplicate_query"),
    ],
)
def test_hard_guards(history, term, move, has_next, remaining, reason):
    result = y.forecast(history, "1", term, move, has_next, remaining)
    assert result == dict(value=0, reasons=[reason], features={}, threshold=None, allow=False)


def test_score_before_opening_has_no_future_detail_dependency():
    history = [page(shop=1)]
    before = deepcopy(history)
    observed = y.forecast(history, "1", "blue pen", "next_page", True, 4)
    assert before == history
    assert observed["allow"] and observed["features"]["page"] == 1
    assert 0 < observed["threshold"] <= observed["value"] < 1
    history[0].update(added=1, opened=3, answer="ignored", task="ignored")
    assert observed == y.forecast(history, "1", "blue pen", "next_page", True, 4)


def test_only_same_shop_repeats_blocked():
    history = [page("pen", shop=2), page(cards=0)]
    result = y.forecast(history, "1", "pen", "retry", False, 5)
    assert result["features"]["relax"] == result["features"]["empty"] == 1
    assert result["allow"]


def test_rejected_prediction_differs_from_prohibited_action():
    proposed = y.forecast([page()], "1", "marker", "retry", False, 10)
    assert proposed["reasons"] == ["below_learned_cutoff"]
    assert not proposed["allow"] and 0 < proposed["value"] < proposed["threshold"]


def test_logistic_scoring_and_bounds():
    toy = dict(intercept=0, weights={"a": math.log(3)})
    assert y.predict(toy, dict(a=1.0)) == 0.75
    assert y.predict(toy, dict(a=0.0)) == 0.5
    assert 0 <= y.sigmoid(-100000) < y.sigmoid(100000) <= 1


@pytest.mark.parametrize("x", [{}, {"bad": 0}, {"a": -1}, {"a": math.nan}, {"a": 1.1}])
def test_reject_invalid_feature_vector(x):
    with pytest.raises(ValueError):
        y.predict(dict(intercept=0, weights={"a": 1}), x)


def test_nonfinite_coefficients_are_invalid():
    with pytest.raises(ValueError):
        y.predict(dict(intercept=math.inf, weights={"a": 1}), {"a": 1})


@pytest.mark.parametrize("domain,cut", [("unknown", 0.5), ("esci", -1), ("webmall", 2)])
def test_no_unknown_model_or_invalid_cutoff(domain, cut):
    with pytest.raises(ValueError):
        y.forecast([], "1", "pen", "next_page", True, 10, model=dict(domain=domain, threshold=cut))


def test_esci_cumulative_title_features_and_depth():
    first = page(cards=2, titles=["blue pen", "light blue"])
    second = page(cards=1, titles=["red"])
    x = y.esci_features([first, second], "blue pen")
    assert x == dict(numeric=0, length=2 / 6, depth=0.25, coverage=0.5, full_match=1 / 3)
    assert y.esci_features([first] * 9, "blue pen")["depth"] == 1


@pytest.mark.parametrize(
    "history",
    [[], [page()], [page(cards=1, shop=2, titles=["x"])], [page("other", cards=1, titles=["x"])]],
)
def test_require_complete_prefix(history):
    with pytest.raises(ValueError):
        y.esci_features(history, "blue pen")


def test_esci_only_turn_and_available_budget():
    model = dict(
        domain="esci", intercept=0.0, weights=dict.fromkeys(y.ESCI_FIELDS, 0.0), threshold=0.5
    )
    history = [page(cards=1, titles=["green pen"])]
    ok = y.forecast(history, "1", "blue pen", "next_page", True, 1, model=model)
    assert ok["allow"] and ok["value"] == 0.5
    assert not y.forecast(history, "1", "blue pen", "next_page", True, 0, model=model)["allow"]
    assert not y.forecast(history, "1", "pen", "retry", True, 5, model=model)["allow"]
