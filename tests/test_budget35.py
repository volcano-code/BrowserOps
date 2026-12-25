"""The model cannot waive explicit price bounds, including on relation tasks."""

import json

import pytest

from evals.miniwob import budget35, planning33


@pytest.mark.parametrize("mismatch", ["", None, "NaN", "-1", "Infinity", "$12"])
def test_unknown_price_with_limits(mismatch):
    reply, reasons = budget35.filter_prices(
        budget35.limits("under €50"), {"a": mismatch}, {"a": "+"}
    )
    assert reply == {"a": "-"} and reasons["a"] == "invalid_price"


def test_within_budget_before_minimum():
    prices = {"low": "9.99", "tie": "10", "tie2": "10.00", "high": "11", "ok": "10.5"}
    proposal = dict.fromkeys(prices, "+")
    revised, reasons = budget35.filter_prices(
        budget35.limits("At least 10 EUR and under €11"), prices, proposal
    )
    assert reasons == {"low": "price_bound", "high": "price_bound"}
    assert proposal["low"] == "+"
    offers = {k: dict(url=k, price=v) for k, v in prices.items()}
    assert planning33.reduce_offers(offers, dict(mode="lowest", **revised)) == ["tie", "tie2"]


def test_ids_cannot_be_mixed():
    with pytest.raises(ValueError, match="unbound price"):
        budget35.filter_prices(budget35.limits("below 100 dollars"), {"a": "22"}, {"b": "+"})


def test_unpriced_unbounded_offer():
    bounds = budget35.limits(
        "Use AM4, at least 16 GB for http://localhost:18082/product/under-5-euros"
    )
    assert not bounds
    assert budget35.filter_prices(bounds, {"a": None}, {"a": "+"}) == ({"a": "+"}, {})


def test_compatible_with_hard_budget():
    class Browser:
        used = 0
        has_next = False

        def reference(self, url):
            return dict(url=url, title="Motherboard socket AM5", price="300")

        def search(self, shop, term):
            return [self.inspect(shop, 0)]

        def inspect(self, shop, index):
            return dict(url=str(shop), title="AM5 CPU", price=str(shop * 50))

        def submit(self, urls):
            return urls

    def ask(request, stage, at, feedback):
        state = json.loads(request.messages[-1]["content"])
        if stage == "plan":
            return dict(
                first="1",
                category="CPU",
                query="CPU",
                alternative="processor",
                relation="compatible",
                mode="all",
                group_by="",
                criteria="under €150",
                anchor="AM5",
            )
        if stage == "inspect":
            return dict(open=["1"], next_site=state["remaining"][0])
        assert stage == "review"
        return dict.fromkeys(state["observed"], "+")

    log = {}
    goal = "All compatible CPUs under €150 for http://localhost:18081/product/board"
    assert budget35.research(goal, Browser(), ask, log) == ["1", "2"]
    assert log["price_guard"] == {"r3": "price_bound", "r4": "price_bound"}
