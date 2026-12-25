"""Synthetic listings with duplicated cards, older pages and competing sellers."""

from __future__ import annotations

import json

import jsonschema
import pytest

from evals.miniwob import focus37, native33, native37, rank37

GOAL = "Find the cheapest violet notebook"
SOURCE = "http://localhost:18081/product/board"


class Shop:
    used = 0
    has_next = False

    def __init__(self, *, size=3, empty=False, stale=False):
        self.pages = {}
        self.items = {}
        self.urls = set()
        self.calls = []
        self.reads = []
        self.size = size
        self.empty = empty
        self.stale = stale

    def _listing(self, shop, query):
        assert (shop, query) not in self.calls
        self.calls.append((shop, query))
        page = self.pages.get(shop, 0) + 1
        self.pages[shop] = page
        self.has_next = page == 1 and not self.empty
        if self.empty:
            return []
        cards = []
        for i in range(self.size):
            source = 1 if i == 0 else page
            card = dict(
                title="violet notebook" if i else "notebook bag",
                price="1" if not i else "9" if source == 2 else "24",
                url=f"store{shop}/{source}/{i}",
            )
            cards.append(card)
            self.items[shop, native37.slot(page, i)] = card
        return cards

    def search(self, shop, term):
        self.used += 3
        return self._listing(shop, term)

    def next_page(self, shop):
        assert self.has_next
        self.used += 1
        return self._listing(shop, "next")

    def reference(self, url):
        self.reads.append(url)
        self.used += 1
        return dict(title="CPU cooler", price="6", url=url, description="cooling")

    def inspect(self, shop, slot):
        assert set(self.pages) == {1, 2, 3, 4}
        self.used += 2
        item = self.items[shop, slot].copy()
        assert item["url"] not in self.urls
        self.urls.add(item["url"])
        if self.stale:
            item["url"] = "other"
        return item

    def submit(self, urls):
        self.used += 3
        assert len(set(urls)) == len(urls) and set(urls) <= self.urls
        return urls


def answer(req, stage, at, feedback):
    state = json.loads(req.messages[1]["content"])
    assert state.keys().isdisjoint(
        {"answers", "success", "grade", "reward", "host", "seed", "score"}
    )
    if stage == "plan":
        result = dict(
            first="2",
            relation="direct",
            category="notebook",
            query="violet notebook",
            alternative="laptop",
            criteria="violet",
            anchor="",
            mode="lowest",
            group_by="",
        )
    elif stage == "inspect":
        assert len(state["offers"]) == 32
        result = dict(open=["30", "30", "32"])
    elif stage == "review":
        result = {k: "violet" for k in state["offers"]}
    else:
        assert stage == "challenge"
        result = {
            k: "wrong_role" if "bag" in item[0] else "eligible"
            for k, item in state["offers"].items()
        }
    jsonschema.validate(result, req.response_schema)
    return result


@pytest.fixture
def ranked(monkeypatch):
    dense_calls = []

    def rank(task, cards, *, dense):
        dense_calls.append(dense)
        assert len({card["url"] for card in cards}) == len(cards)
        return [dict(index=i, score=1, lexical=1, semantic=0) for i in reversed(range(len(cards)))]

    monkeypatch.setattr(rank37, "rank", rank)
    return dense_calls


@pytest.mark.parametrize("arm", focus37.ARMS)
def test_older_and_current_cards_share_one_price_comparison(arm, ranked):
    browser = Shop()
    log = {}
    urls = focus37.research(GOAL, arm, browser, answer, log)
    assert ranked == [arm != "sparse37"]
    assert log["routes"][:2] == ["violet notebook", "notebook"]
    page = arm in ("hybrid37", "sparse37")
    assert len(browser.calls) == 4 + 3 * int(page)
    assert sum(f["executed"] for f in log["forecasts"]) == len(browser.calls) - 4
    assert set(urls) == {
        f"store{store}/{2 if page else 1}/{item}"
        for store in range(1, 4 if page else 5)
        for item in (1, 2)
    }
    assert len(log["pool"]) == len(browser.urls) == 12 + 6 * int(page)
    assert list(log["challenge"].values()).count("wrong_role") == 4
    assert browser.used <= 60


@pytest.mark.parametrize("arm", focus37.ARMS)
def test_rewrite_empty_results(arm, ranked):
    browser = Shop(empty=True)
    log = {}
    assert not focus37.research(GOAL, arm, browser, answer, log)
    assert browser.calls[:2] == [(2, "violet notebook"), (2, "notebook")]
    assert not ranked and browser.used <= 60


@pytest.mark.parametrize("arm", focus37.ARMS)
@pytest.mark.parametrize("size", [8, 18])
def test_selection_is_budgeted(arm, size, ranked):
    browser = Shop(size=size)
    log = {}
    focus37.research(GOAL, arm, browser, answer, log)
    assert log["shortlist"] == ["30", "32"]
    assert log["pool"][-30]["url"] in browser.urls
    assert log["pool"][-32]["url"] in browser.urls
    assert len(browser.urls) == 20 and browser.used <= 60


def test_unseen_detail_fails_closed(ranked):
    with pytest.raises(ValueError, match="stale detail"):
        focus37.research(GOAL, "hybrid37", Shop(stale=True), answer, {})


def test_unknown_arm():
    with pytest.raises(ValueError, match="unexpected R37"):
        focus37.research(GOAL, "bad", Shop(), answer, {})


def test_reference_and_group_review(ranked):
    browser = Shop()
    log = {}
    goal = f"Find the cheapest notebook per color for this item {SOURCE}"
    urls = focus37.research(goal, "hybrid37", browser, answer, log)
    assert browser.reads == [SOURCE]
    assert log["plan"]["mode"] == "lowest_per_group"
    assert urls and all(log["votes"][k] == "violet" for k in log["selected"])


def test_corrupt_ranking(monkeypatch):
    monkeypatch.setattr(rank37, "rank", lambda task, cards, dense: [dict(index=0)])
    with pytest.raises(ValueError, match="changed candidate"):
        focus37.research(GOAL, "hybrid37", Shop(), answer, {})


@pytest.mark.parametrize("listing,position", [(0, 1), (2, -1), (2, 18), (1, True), (True, 1)])
def test_invalid_slots(listing, position):
    with pytest.raises(ValueError, match="invalid observed"):
        native37.slot(listing, position)


def _session():
    session = object.__new__(native37.Session)
    session.trace = [
        dict(action="search", shop=1, url="first", items=[dict(url="a")]),
        dict(action="search", shop=2, url="separate", items=[dict(url="b")]),
        dict(action="next_page", shop=1, url="second", items=[dict(url="c")]),
    ]
    session._results = {1: ("second", [dict(url="c")])}
    return session


@pytest.mark.parametrize("shop,index", [(True, 18), (1, False), (2, 18), (1, 19), (1, 54)])
def test_only_observed_cards(shop, index):
    with pytest.raises(ValueError, match="unseen card|invalid inspection"):
        _session().inspect(shop, index)


@pytest.mark.parametrize("raises", [True, False])
def test_restore_latest_listing_after_access(monkeypatch, raises):
    session = _session()

    def inspect(self, shop, index):
        assert self._results[shop][0] == "first"
        assert index == 0 and self._slot == 18
        if raises:
            raise ValueError("failed")
        self._record("inspect", index=index)
        return dict(url="a")

    def record(self, action, **data):
        assert action == "inspect" and data["index"] == 18

    monkeypatch.setattr(native33.Session, "inspect", inspect)
    monkeypatch.setattr(native33.Session, "_record", record)
    if raises:
        with pytest.raises(ValueError, match="failed"):
            session.inspect(1, 18)
    else:
        assert session.inspect(1, 18) == dict(url="a")
    assert session._results[1][0] == "second" and session._slot is None


def test_hybrid_replay_does_not_need_an_embedding_service(monkeypatch):
    def embed(texts):
        for text in texts:
            first = float("bag" not in text)
            yield [first, 1 - first, *([0.0] * 1022)]

    monkeypatch.setattr(rank37, "fetch", embed)
    vectors, log = {}, {}
    with rank37.capture(vectors):
        urls = focus37.research(GOAL, "hybrid37", Shop(), answer, log)
    assert len(vectors) == 3
    assert log["ranking"][0]["semantic"] == 1
    assert log["ranking"][-1]["semantic"] == 0

    def unexpected(texts):
        pytest.fail("unexpected call to embed")

    monkeypatch.setattr(rank37, "fetch", unexpected)
    repeat = {}
    with rank37.capture(vectors, replay=True):
        assert focus37.research(GOAL, "hybrid37", Shop(), answer, repeat) == urls
    assert repeat == log
