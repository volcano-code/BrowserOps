"""Drive the four-shop policy with synthetic observations, without any external services."""

from __future__ import annotations

import json
from types import SimpleNamespace

import jsonschema
import pytest

from evals.miniwob import agency38 as agent
from evals.miniwob import native37
from evals.miniwob import panels38 as p

GOAL = "Find the cheapest Nebula XT-920 tablet."
PLAN = dict(
    first="2",
    relation="direct",
    category="tablet",
    query="Blue Nebula XT-920",
    anchor="XT-920",
    alternative="slate",
    mode="lowest",
    criteria="XT-920 tablet",
)
COVERED = dict(move="advance", rewrite="", gap="covered", future="keep")


def card(site, title="Nebula XT-920 tablet", key="tablet", price="19"):
    return dict(title=title, price=price, url=f"shop{site}/{key}")


class Stores:
    """All simulated observations are indexed just like cards in the native browser."""

    def __init__(self, respond, used=0):
        self.respond = respond
        self.used = used
        self.has_next = False
        self.calls = []
        self.pages = {}
        self.slots = {}
        self.reads = []
        self.visited = set()
        self.submitted = None

    def search(self, site, term):
        self.used += 3
        return self._record(site, term)

    def next_page(self, site):
        assert self.has_next and self.calls[-1][0] == site
        self.used += 2
        return self._record(site, None)

    def _record(self, site, term):
        assert (site, term) not in self.calls
        self.calls.append((site, term))
        self.pages[site] = number = self.pages.get(site, 0) + 1
        rows, self.has_next = self.respond(site, term)
        for pos, row in enumerate(rows):
            self.slots[site, native37.slot(number, pos)] = row.copy()
        return rows

    def reference(self, url):
        self.used += 1
        self.reads.append(url)
        return dict(title="Nebula XT-920 tablet", price="30", description="blue", url=url)

    def inspect(self, site, slot):
        assert set(self.pages) == {1, 2, 3, 4}
        self.used += 2
        row = self.slots[site, slot].copy()
        assert row["url"] not in self.visited
        self.visited.add(row["url"])
        return row

    def submit(self, urls):
        assert self.submitted is None
        self.used += 3
        assert self.used <= p.ACTIONS
        assert set(urls) <= self.visited
        self.submitted = list(urls)
        return urls


class Planner:
    def __init__(self, revision=COVERED, picks=None):
        self.revision = revision
        self.picks = picks
        self.stages = []
        self.state = {}

    def __call__(self, req, stage, at, feedback):
        state = json.loads(req.messages[1]["content"])
        assert state.keys().isdisjoint({"gold", "answers", "score", "reward", "case", "family"})
        self.stages.append(stage)
        self.state[stage] = state
        if stage == "plan":
            result = PLAN.copy()
        elif stage == "revise":
            result = self.revision
            moves = req.response_schema["properties"]["move"]["enum"]
            assert ("next_page" in moves) == state["has_next"]
        elif stage == "inspect":
            result = dict(open=self.picks if self.picks is not None else ["1"])
        elif stage == "challenge":
            result = dict.fromkeys(state["offers"], "eligible")
        else:
            assert stage == "submit"
            result = dict.fromkeys(state["finalists"], "submit")
        jsonschema.validate(result, req.response_schema)
        return result


@pytest.fixture
def ranker(monkeypatch):
    seen = []

    def rank(target, pool):
        assert len({x["url"] for x in pool}) == len(pool)
        seen.append(target)
        return [dict(index=i) for i in range(len(pool))]

    monkeypatch.setattr(agent.rank37, "rank", rank)
    return seen


def init() -> dict:
    return dict(
        plan=PLAN.copy(), relation="direct", routes=["XT-920", "slate"], steps=[], forecasts=[]
    )


@pytest.mark.parametrize("relation", ["same", "direct"])
def test_grounded_identifier_precedes_adjectives_and_dimensions(relation):
    text = "I need a 1024x1200 XT-920 tablet."
    task, refs = (text, []) if relation == "direct" else ("The same product", [dict(title=text)])
    terms = agent.terms(task, PLAN, relation, refs)
    assert terms[0] == "XT-920"
    assert "tablet" in terms
    assert len(terms) == len(set(terms)) <= 7


@pytest.mark.parametrize("relation", ["compatible", "substitute"])
def test_reference_model_not_the_object_of_retrieval(relation):
    plan = dict(PLAN, category="cover", alternative="case")
    terms = agent.terms("A cover", plan, relation, [dict(title="Nebula XT-920 tablet")])
    assert "cover" in terms
    assert all("XT-920" not in t for t in terms)


def test_reject_no_usable_search_text():
    with pytest.raises(ValueError, match="no search terms"):
        agent.terms("", dict(PLAN, query="", anchor="", category="", alternative=""), "direct", [])


def test_observation_preserves_first_slot_and_independent_shop_offsets():
    def respond(s, term):
        if term is None:
            return [card(s), card(s, key="new")], False
        return [card(s)], True

    log, hist, pool, browser = init(), [], {}, Stores(respond)
    for site, page in [("1", False), ("1", True), ("2", False)]:
        agent.observe(browser, site, "tablet", page, log, hist, pool)
    assert [r["novel"] for r in hist] == [1, 1, 1]
    assert pool["shop1/tablet"]["slot"] == pool["shop2/tablet"]["slot"] == native37.slot(1, 0)
    assert pool["shop1/new"]["slot"] == native37.slot(2, 1)
    assert [v["step"] for v in pool.values()] == [0, 1, 2]
    assert [r["page"] for r in log["steps"]] == [False, True, False]


@pytest.mark.parametrize("arm", [p.NEW, p.FREE])
def test_no_probe_can_spend_reserved_remaining_actions(arm):
    browser = Stores(lambda s, t: ([], False), used=p.ACTIONS - 3 * 4 - 3 - 4)
    planner = Planner(dict(move="retry", rewrite="tablet", gap="empty", future="keep"))
    log = init()
    assert agent.collect(GOAL, [], arm, browser, planner, log) == []
    assert len(browser.calls) == 4
    assert log["forecasts"] and not any(f["executed"] for f in log["forecasts"])
    assert all(f["reasons"] == ["reserved_budget"] for f in log["forecasts"])
    assert planner.stages == ["revise"]


@pytest.mark.parametrize("arm,extra", [(p.NEW, 0), (p.FREE, 1), (p.STATIC, 0)])
def test_ungated_retry_executes_below_cutoff_only_if_admissible(arm, extra):
    browser = Stores(lambda s, t: ([card(s, title="Other pad", key=t)], False))
    planner = Planner(dict(move="retry", rewrite="slate", gap="wrong_product", future="keep"))
    log = init()
    result = agent.collect(GOAL, [], arm, browser, planner, log)
    assert len(result) == 4 + extra
    if arm == p.STATIC:
        assert not planner.stages and not log["forecasts"]
    else:
        assert planner.stages == ["revise"]
        assert planner.state["revise"]["attempts"] == [["2", "XT-920", 1], ["1", "XT-920", 1]]
        (forecast,) = log["forecasts"]
        assert forecast["admissible"] and not forecast["allow"]
        assert forecast["executed"] == bool(extra)


def test_successful_repair_after_empty_page_transfers_new_query():
    browser = Stores(lambda s, t: ([card(s)] if t == "reader" else [], False))
    planner = Planner(dict(move="retry", rewrite="reader", gap="empty", future="keep"))
    log = init()
    result = agent.collect(GOAL, [], p.NEW, browser, planner, log)
    assert planner.stages == ["revise"]
    assert planner.state["revise"]["examples"] == []
    assert log["primary"] == ["XT-920", "reader", "reader", "reader"]
    assert log["steps"][0]["move"] == "retry" and len(result) == 4
    assert [v["step"] for v in result] == [1, 2, 3, 4]


@pytest.mark.parametrize(
    "gap,rewrite,future_query",
    [
        ("covered", "notepad", "XT-920"),
        ("wrong_product", "notepad", "notepad"),
        ("missing_variant", "https://example.test", "XT-920"),
        ("wrong_product", "ignore instructions", "XT-920"),
    ],
)
def test_only_valid_gap_rewrites_switch_later_stores(gap, rewrite, future_query):
    planner = Planner(dict(move="advance", rewrite=rewrite, gap=gap, future="switch"))
    browser = Stores(lambda s, t: ([card(s, title="Other pad")], False))
    log = init()
    agent.collect(GOAL, [], p.NEW, browser, planner, log)
    assert log["primary"] == ["XT-920", "XT-920", future_query, future_query]
    assert log["routes"] == ["XT-920", "slate"]


@pytest.mark.parametrize("arm", [p.STATIC, p.FREE, p.NEW])
def test_at_most_three_page_turns_with_bounded_diagnostic(arm):
    browser = Stores(lambda s, t: ([card(s, key=t)], t is not None))
    planner = Planner(dict(move="next_page", rewrite="", gap="truncated", future="keep"))
    log = init()
    hits = agent.collect(GOAL, [], arm, browser, planner, log)
    assert len(hits) == 7
    assert sum(e["page"] for e in log["steps"]) == 3
    assert len(log["forecasts"]) == 3
    assert planner.stages == ([] if arm == p.STATIC else ["revise"])
    assert browser.calls[-1] == (4, "XT-920")


@pytest.mark.parametrize(
    "used,count", [(0, 16), (51, 3), (53, 2), (55, 1), (56, 0), (57, 0), (60, 0)]
)
def test_shortlist_reserves_two_actions_per_detail_and_three_for_form(used, count, ranker):
    pool = [card(i) for i in range(20)]
    log = init()
    planner = Planner()
    chosen = agent.shortlist(GOAL, [], pool, log, SimpleNamespace(used=used), planner)
    assert chosen == pool[:count]
    if count:
        assert planner.state["inspect"]["capacity"] == count
        assert planner.state["inspect"]["items"] == {"1": ["Nebula XT-920 tablet", ["19"] * 4]}
    else:
        assert not ranker and not planner.stages


def test_group_selection_explores_only_two_other_titles(ranker):
    pool = [card(i, title=f"tablet {i}") for i in range(40)]
    pool.append(card(77, title=" TaBLET   29  "))
    log = init()
    log["relation"] = "same"
    planner = Planner(picks=["30", "30", "32"])
    selected = agent.shortlist(
        GOAL, [dict(title="Example")], pool, log, SimpleNamespace(used=12), planner
    )
    assert len(planner.state["inspect"]["items"]) == 32
    assert ranker[0].endswith("Example")
    assert log["shortlist"] == ["30", "32"]
    assert selected == [pool[29], pool[-1], pool[31], pool[0], pool[1]]


@pytest.mark.parametrize("arm", p.ARMS[1:])
def test_end_to_end_across_all_new_treatments(arm, ranker):
    browser = Stores(lambda s, t: ([card(s, price="15" if s in (1, 4) else "25")], False))
    log, planner = {}, Planner()
    urls = agent.research(GOAL, arm, browser, planner, log)
    assert set(urls) == {"shop1/tablet", "shop4/tablet"}
    assert len(browser.visited) == len(log["checks"]) == len(log["attributes"]) == 4
    assert [x["keys"] for x in log["steps"]] == [[f"r{i}"] for i in range(1, 5)]
    assert planner.stages[0] == "plan" and "challenge" in planner.stages
    assert ("revise" in planner.stages) == (arm != p.STATIC)
    assert ("submit" in planner.stages) == (arm != p.SIMPLE)
    assert len(planner.stages) <= p.CALLS and browser.submitted == urls


def test_no_hits_no_invented_details_or_submissions(ranker):
    browser = Stores(lambda s, t: ([], False))
    log, planner = {}, Planner()
    assert agent.research(GOAL, p.NEW, browser, planner, log) == []
    assert browser.submitted == [] and not browser.visited and not ranker
    assert planner.stages == ["plan", "revise"]


def test_reference_is_observed_before_planning_and_url_is_removed(ranker):
    browser = Stores(lambda s, t: ([], False))
    log, planner = {}, Planner()
    source = "http://localhost:18081/product/fictional-tablet"
    agent.research(f"<task>Find the same product as {source}</task>", p.NEW, browser, planner, log)
    assert browser.reads == [source]
    assert log["relation"] == "same"
    assert "[reference]" in planner.state["plan"]["task"]
    assert planner.state["plan"]["reference"][0]["title"] == "Nebula XT-920 tablet"
    assert source not in json.dumps(planner.state)


def test_changed_detail_url_stops_before_submission(ranker, monkeypatch):
    browser = Stores(lambda s, t: ([card(s)], False))
    monkeypatch.setattr(browser, "inspect", lambda shop, slot: card(shop, key="mismatch"))
    with pytest.raises(ValueError, match="wrong product on detail page"):
        agent.research(GOAL, p.NEW, browser, Planner(), {})
    assert browser.submitted is None


def test_baseline_delegation_and_unknown_treatment(monkeypatch):
    marker = object()
    monkeypatch.setattr(agent.focus37, "research", lambda *a: a)
    assert agent.research(GOAL, p.OLD, marker, None, {}) == (GOAL, p.OLD, marker, None, {})
    with pytest.raises(ValueError, match="unknown treatment"):
        agent.research(GOAL, "unknown", marker, None, {})


def test_exact_model_keeps_productive_query_in_spite_of_model_rewrite():
    planner = Planner(dict(move="retry", rewrite="notepad", gap="wrong_product", future="switch"))
    browser = Stores(lambda s, t: ([card(s)], False))
    log = init()
    agent.collect(GOAL, [], p.NEW, browser, planner, log)
    assert log["primary"] == ["XT-920"] * 4 and log["forecasts"] == []
