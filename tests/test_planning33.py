"""Exercise search contracts using fabricated pages and schema-checked model choices."""

import json

import jsonschema
import pytest

from evals.miniwob import panels33 as p
from evals.miniwob import planning33, run33, search32

GOAL = "<task>Collect the requested notebooks.</task>"


def listing(shop, number, price="2.00"):
    return dict(
        title=f"Notebook {number}",
        price=price,
        url=f"https://shop{shop}.test/product/notebook-{number}",
    )


class Store:
    """Account for returning to a listing only when a detail has been opened."""

    def __init__(self, pages):
        self.trace: list[dict] = [{"action": "start"}]
        self.pages = pages
        self.queries: list[tuple] = []
        self.opened: list[str] = []
        self.submissions: list[list[str]] = []
        self.current = 0
        self.at_detail = False

    def _return(self, shop):
        assert self.current == shop
        if self.at_detail:
            self.trace.append({"action": "return_results"})
        self.at_detail = False

    def _list(self, action):
        self.trace.append(dict(action=action, has_next=self.page + 1 < len(self.results)))
        return self.results[self.page]

    def search(self, shop, term):
        self.queries.append((shop, term))
        self.current = shop
        self.page = 0
        self.at_detail = False
        self.results = self.pages.get((shop, term), [[]])
        self.trace.extend([dict(action="open_shop"), dict(action="fill_search")])
        return self._list("search")

    def next_page(self, shop):
        assert self.page + 1 < len(self.results)
        self._return(shop)
        self.page += 1
        return self._list("next_page")

    def inspect(self, shop, index):
        self._return(shop)
        self.at_detail = True
        card = self.results[self.page][index]
        self.opened.append(card["url"])
        self.trace.append(dict(action="inspect"))
        return dict(**card, description="Ruled paper")

    def submit(self, urls):
        assert set(urls) <= set(self.opened)
        self.submissions.append(urls)
        self.trace.extend([dict(action=a) for a in ("open_answer", "fill_answer", "submit")])
        return urls


def ask_for(browser, calls, revise=None):
    def ask(req, stage, at, feedback):
        assert len(calls) < p.CALL_LIMIT and at == browser.used
        data = json.loads(req.messages[1]["content"])
        fields = req.response_schema["properties"]
        assert ".test/" not in str(req.messages)
        assert data["task"] == "Collect the requested notebooks."
        calls.append((stage, data, feedback))
        if stage in {"plan", "query"}:
            reply: dict = dict(first="1", query="ruled", backup="notes")
            if stage == "plan":
                reply.update(mode="all", criteria="notebooks", group_by="", milestones=["compare"])
        elif stage in {"inspect", "revise"}:
            reply = dict(next_site=data["routes"][0])
            if "open" in fields:
                select = fields["open"]
                reply["open"] = select["items"]["enum"][: select["maxItems"]]
            if "move" in fields:
                reply.update(move="advance", rewrite="", gap="")
        else:
            assert stage in {"review", "answer"}
            reply = dict(mode="all", **{k: "+" for k in data["observed"]})
            if stage == "review":
                reply.update(revisit="finish", query="", gap="")
        if revise is not None:
            revise(stage, data, reply)
        jsonschema.Draft202012Validator(req.response_schema).validate(reply)
        return reply

    return ask


def run(store, arm=p.NEW, revise=None):
    browser = run33.Browser(store)
    calls = []
    result = planning33.research(GOAL, arm, browser, ask_for(browser, calls, revise))
    assert store.submissions == [result]
    assert browser.used <= p.ACTION_LIMIT
    cursor = 1
    for op in browser.ops:
        assert op["start"] == cursor < op["end"]
        cursor = op["end"]
    assert cursor == len(store.trace)
    return result, calls, browser


def shelves(count):
    return {(i, "ruled"): [[listing(i, n) for n in range(count)]] for i in range(1, 5)}


@pytest.mark.parametrize(
    "mode,expected",
    [
        ("all", [1, 2, 3, 4, 5]),
        ("lowest", [4, 5]),
        ("lowest_per_group", [1, 2, 4, 5]),
    ],
)
def test_decimals_ties_group_labels_and_exclusions(mode, expected):
    offers = {
        f"r{i}": listing(1, i, price)
        for i, price in enumerate(["1.10", "1.100", "1.1000000000000001", "0.20", "0.2", "0.01"], 1)
    }
    offers["r7"] = offers["r4"].copy()
    choice = dict(
        mode=mode,
        r1="A   Size",
        r2="a size ",
        r3="A SIZE",
        r4="wide",
        r5="Wide",
        r6=" - ",
        r7="wide",
    )
    assert planning33.reduce_offers(offers, choice) == [offers[f"r{i}"]["url"] for i in expected]


@pytest.mark.parametrize("price", ["NaN", "Infinity", "-1", "unknown", ""])
def test_unknown_prices_cannot_win(price):
    offers = {"r1": listing(1, 1, price), "r2": listing(2, 2, "0")}
    assert planning33.reduce_offers(offers, dict(mode="lowest", r1="+", r2="+")) == [
        offers["r2"]["url"]
    ]


def test_all_matches_can_exceed_eight_details():
    store = Store(shelves(3))
    result, calls, browser = run(store)
    assert len(result) == len(set(result)) == 12 and result == store.opened
    assert browser.used == 4 * (3 + 1 + 2 * 2) + 3
    assert calls[-1][0] == "review" and len(calls[-1][1]["observed"]) == 12


def test_reserve_search_and_submit_budget_before_opening_details():
    store = Store(shelves(18))
    result, calls, browser = run(store)
    assert len(result) > 8 and browser.used in (p.ACTION_LIMIT - 1, p.ACTION_LIMIT)
    assert store.queries == [(i, "ruled") for i in range(1, 5)]
    assert calls[-1][0] == "answer"
    assert all(any(f"shop{i}.test" in url for url in result) for i in range(1, 5))


@pytest.mark.parametrize(
    "op,cost,args",
    [
        ("search", 3, (1, "ruled")),
        ("next_page", 2, (1,)),
        ("inspect", 2, (1, 0)),
        ("submit", 3, ([],)),
    ],
)
def test_browser_budget_refusal_precedes_execution(op, cost, args):
    store = Store({})
    store.trace.extend([{}] * (p.ACTION_LIMIT - cost + 1))
    browser = run33.Browser(store)
    before = browser.used
    with pytest.raises(ValueError, match="insufficient action budget"):
        getattr(browser, op)(*args)
    assert browser.used == before and not browser.ops


def test_reject_mismatched_detail_before_it_can_be_submitted(monkeypatch):
    store = Store(shelves(1))
    monkeypatch.setattr(store, "inspect", lambda shop, index: listing(shop, 77))
    with pytest.raises(ValueError, match="stale link"):
        run(store)
    assert not store.submissions


@pytest.mark.parametrize("arm", [p.NEW, "no_plan33", "no_replan33"])
def test_empty_search_repair_and_plan_ablations(arm):
    store = Store({(i, "notes"): [[listing(i, 1)]] for i in range(1, 5)})
    result, calls, _ = run(store, arm)
    planning = arm != "no_plan33"
    adaptive = arm != "no_replan33"
    assert calls[0][0] == ("plan" if planning else "query")
    assert all(("plan" in data) == planning for _, data, _ in calls[1:])
    assert ("backup" in calls[1][1]) == adaptive
    assert calls[-1][0] == ("review" if adaptive else "answer")
    if adaptive:
        assert calls[2][0] == "revise" and "0 results" in calls[2][2]
        assert store.queries == [(1, "ruled"), *((i, "notes") for i in range(1, 5))]
        assert len(result) == 4
    else:
        assert store.queries == [(i, "ruled") for i in range(1, 5)]
        assert not result and not store.opened


def test_pagination_drops_seen_urls_without_renumbering():
    pages = shelves(1)
    pages[1, "ruled"].append([listing(1, 0), listing(1, 1)])

    def advance(stage, data, reply):
        if stage == "inspect" and data["site"] == "1":
            reply.update(move="next_page", gap="additional offers")

    result, calls, browser = run(Store(pages), revise=advance)
    assert len(result) == len(set(result)) == 5
    assert calls[2][0] == "revise" and set(calls[2][1]["candidates"]) == {"2"}
    assert browser.ops[2] == dict(op="next_page", args=[1], start=5, end=7)
    assert browser.ops[3]["args"] == [1, 1]


@pytest.mark.parametrize("query,revisited", [("grid", True), (" Ruled ", False)])
def test_review_can_reopen_one_store_only_with_a_fresh_term(query, revisited):
    pages = shelves(1)
    pages[2, "grid"] = [[listing(2, 1)]]

    def review(stage, data, reply):
        if stage == "review":
            reply.update(revisit="2", query=query, gap="check other bindings")

    store = Store(pages)
    result, calls, _ = run(store, revise=review)
    assert len(result) == len(store.queries) == 4 + int(revisited)
    if revisited:
        assert store.queries[-1] == (2, "grid")
        assert [stage for stage, _, _ in calls[-3:]] == ["review", "revise", "answer"]
        assert calls[-2][2] == "check other bindings"


@pytest.mark.parametrize("interrupt", [True, False])
def test_baseline_restores_original_budget_on_exit(interrupt):
    original = search32.BUDGET
    browser = run33.Browser(Store(shelves(1)))

    def ask(req, stage, at, feedback):
        assert search32.BUDGET == p.ACTION_LIMIT and at == browser.used
        data = json.loads(req.messages[1]["content"])
        if stage == "plan":
            if interrupt:
                raise TimeoutError
            return dict(first="Shop 1", query="ruled", alternative="notes")
        if stage == "inspect":
            return dict(inspect="1", next_site=data["remaining"][0])
        return dict(mode="all", **{key: "keep" for key in data["collected"]})

    if interrupt:
        with pytest.raises(TimeoutError):
            planning33.research(GOAL, p.OLD, browser, ask)
    else:
        assert len(planning33.research(GOAL, p.OLD, browser, ask)) == 4
    assert search32.BUDGET == original


def test_panel_isolation_and_reuse_guard(monkeypatch):
    p.validate()
    assert len(p.cases("fresh")) + len(p.cases("transfer")) == 6
    assert p.arms("repair") == p.UI and p.arms("fresh") == p.ARMS
    sample = p.cases("fresh")
    sample[0]["seed"] = 99
    assert p.cases("fresh")[0]["seed"] != 99
    monkeypatch.setitem(p.CASES, "fresh", [p.shop(p.SPECIFIC, 7), *p.cases("fresh")[1:]])
    with pytest.raises(ValueError, match="reused holdout"):
        p.validate()


def test_model_order_and_grouped_prices_from_visited_details():
    pages = {
        (n, "ruled"): [[listing(n, 1, first), listing(n, 2, second)]]
        for n, (first, second) in enumerate([("9", "2"), ("5", "4"), ("5", "5"), ("7", "8")], 1)
    }

    def choose(stage, data, reply):
        if stage == "plan":
            reply.update(first="4", group_by="size", mode="lowest_per_group")
        elif stage == "inspect":
            reply.update(next_site=data["routes"][-1])
        else:
            assert data["plan"]["group_by"] == "size"
            reply.update(mode="lowest_per_group")
            for key, (_, title, _, description) in data["observed"].items():
                assert description == "Ruled paper"
                reply[key] = title

    store = Store(pages)
    result, _, _ = run(store, revise=choose)
    assert store.queries == [(n, "ruled") for n in (4, 3, 2, 1)]
    assert result == [listing(n, item)["url"] for n, item in ((3, 1), (2, 1), (1, 2))]


def test_empty_initial_queries_stop_before_browser_io():
    def empty(stage, data, reply):
        reply.update(query=" ", backup=" ")

    store = Store({})
    with pytest.raises(ValueError, match="empty initial query"):
        run(store, revise=empty)
    assert not store.queries and not store.submissions
