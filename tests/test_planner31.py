"""Planner contract over fictional controls. No access to the study corpus."""

import json

import pytest

from evals.miniwob import panels30, panels31, run31
from evals.miniwob import planner31 as p


def test_public_holdout_and_budget():
    assert len(panels31.cases("fresh31")) == 20
    keys = [(c["task"], c["seed"]) for group in panels31.CASES.values() for c in group]
    assert len(keys) == len(set(keys)) == 38
    assert sum(len(panels31.cases(g)) * len(s) for g, s in panels31.STRATEGIES.items()) == 124
    with pytest.raises(RuntimeError), run31.budget("mall31"):
        assert panels30.LIMIT == 26
        raise RuntimeError
    assert panels30.LIMIT == 14


FORM = "[7] textbox 'Title'\n[23] button 'Record'\n[12] link 'More'"
OPEN = "[4] tab 'More', expanded=False\n[3] button 'More'"
SEEN = OPEN.replace("False", "True") + "\n[15] link 'Paper'"


def test_plan_responds_to_real_change_and_inert_controls():
    policy = p.Planner(p.Memory(True), True)
    choice, cmd = policy.decide(
        json.dumps(
            dict(
                plan=["Reveal content", "Open publication"],
                effect="toggle",
                tool="click:4",
                text="",
            )
        ),
        OPEN,
        policy.scope(OPEN),
    )
    assert cmd == "click('4')"
    assert "expanded=True" in policy.observe(OPEN, SEEN, False, cmd, choice)
    assert not policy.revise
    assert policy.response() == p.Step
    assert policy.scope(SEEN)["click"] == ["4", "3", "15"]
    policy.observe(OPEN, OPEN, True, cmd, choice)
    assert policy.response() == p.Revision
    assert policy.scope(OPEN)["click"] == ["3"]
    assert "4" in policy.scope(SEEN)["click"]


def test_plan_and_react_share_targets_and_raw_controls():
    for structured in (True, False):
        state = p.Planner(p.Memory(True), structured)
        req = state.request("Choose publication", FORM, state.scope(FORM), {}, 10)
        fields = req.response_schema["properties"]
        assert isinstance(fields, dict)
        assert ("plan" in fields) == structured
        assert ("effect" in fields) == structured
        assert fields["tool"]["enum"] == [*p.flatten_tools(p.tools31.options(FORM)), "stop"]


def test_model_must_choose_both_handle_and_live_target():
    m = p.Memory(True)
    m.record("StaticText 'URL: https://first.test/r'\nStaticText 'Title: Test'", 1)
    v = m.view()
    m.record("StaticText 'URL: https://second.test/s'\nStaticText 'Title: Other'", 2)
    assert len(v["references"]) == 1
    assert (
        m.compile(FORM, "fill:7", "@2###@1")
        == "fill('7', 'https://second.test/s###https://first.test/r')"
    )
    assert m.compile(FORM, "click:23", "ignored") == "click('23')"
    assert m.compile(FORM, "fill:7", "Keep this.") == "fill('7', 'Keep this.')"
    for bad in ("@1###@1", "@1###@3"):
        with pytest.raises(ValueError):
            m.compile(FORM, "fill:7", bad)
    with pytest.raises(ValueError):
        m.compile(FORM, "fill:13", "@1")
    empty = p.Memory(False)
    empty.record("StaticText 'Code: abc'", 1)
    assert not any(empty.view().values())


def test_same_semantic_state_cannot_repeat_same_command():
    m = p.Planner(p.Memory(True), False)
    answer = json.dumps(dict(tool="click:3", text=""))
    op, cmd = m.decide(answer, OPEN, m.scope(OPEN))
    m.observe(OPEN, SEEN, False, cmd, op)
    focused = OPEN + ", focused"
    with pytest.raises(ValueError, match="repeated"):
        m.decide(answer, focused, m.scope(focused))
    with pytest.raises(ValueError):
        m.decide(answer, OPEN, m.scope(OPEN))
    assert m.decide(answer, SEEN, m.scope(SEEN))[1] == cmd


def test_candidates_respect_query_coverage_but_never_choose_the_result():
    goal = "Sources\nAlpha: https://a.test\nBeta: https://b.test\n\nReturn here: https://end.test"
    home = """StaticText 'URL: https://a.test/'
heading 'Alpha'
[4] textbox 'Search'
[9] button 'Search'
[16] link 'Beta'
[18] link 'Return'"""
    p1 = p.Planner(p.Memory(True), True)
    assert p1.scope(home, goal) == {"fill": ["4"]}
    results = home.replace(".test/", ".test/?q=mint").replace(
        "textbox 'Search'", "textbox 'Search' value='mint'"
    )
    assert p1.scope(results, goal)["click"] == ["16"]
    hits = results + "\n[20] link 'Mint tree in the park'\n[21] link 'Another tree in a park'"
    assert p1.scope(hits, goal)["click"] == ["20", "21"]
    assert p1.covered == {"Alpha"}
    assert p1.scope(home)["click"] == ["9", "16", "18"]


def test_prediction_mismatch_even_after_an_observed_change():
    policy = p.Planner(p.Memory(True), True)
    ch = p.Step(tool="click:4", text="", effect="edit")
    policy.observe(OPEN, SEEN, False, "click('4')", ch)
    assert policy.revise and "not confirmed" in policy.feedback
