"""Check decision provenance, registered panels, and non-overlapping workflows."""

import json
from copy import deepcopy

import pytest

from evals.miniwob import combination32, replay30, replay32, run32, strategy32
from evals.miniwob import panels32 as p

PAGE = "[1] link 'Shipping'\n[2] link 'Orders'"
AFTER = "[7] button 'Status'"
GOAL = "Open Orders."
REPLY = json.dumps(dict(remaining=["Open Orders"], option="2", text=""))


def fixture() -> dict:
    agent = strategy32.Controller(p.MAIN)
    req = agent.prepare(GOAL, PAGE, p.LIMIT)
    assert req is not None
    command = agent.dispatch(REPLY)
    assert command == "click('2')"
    step = dict(
        view=agent.view,
        request_sha256=replay30.sha([req.messages, req.response_schema]),
        reply=REPLY,
        page=PAGE,
        plan=agent.plan,
        command=command,
        after=AFTER,
        verify=agent.tools.observe(command, AFTER, False),
        action_error=False,
    )
    return dict(goal=GOAL, steps=[step])


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("view", {}),
        ("page", AFTER),
        ("reply", "{}"),
        ("request_sha256", "0" * 64),
        ("plan", ["Open Shipping"]),
        ("command", "click('1')"),
        ("action_error", True),
        ("verify", "ok"),
    ],
)
def test_bind_decision(key, value):
    row = fixture()
    replay32.verify(row, p.MAIN)
    wrong = deepcopy(row)
    wrong["steps"][0][key] = value
    with pytest.raises(ValueError):
        replay32.verify(wrong, p.MAIN)


@pytest.mark.parametrize(
    "content",
    [
        '{"remaining":[],"option":"1","text":""}',
        '{"remaining":["Read"],"option":"999","text":""}',
        '{"remaining":["Read"],"option":"1","text":"","extra":0}',
        '{"remaining":["Read"],"option":1,"text":""}',
        "{}",
        "null",
        "{",
    ],
)
def test_invalid_response_never_dispatches(content):
    agent = strategy32.Controller(p.MAIN)
    agent.prepare(GOAL, PAGE, 14)
    assert agent.dispatch(content) is None and agent.tools.pending is None
    assert agent.dispatch(REPLY) == "click('2')"


def test_remove_plan_only():
    observed = []
    for arm in [p.MAIN, "no_plan32"]:
        agent = strategy32.Controller(arm)
        req = agent.prepare(GOAL, PAGE, 14)
        assert req
        assert isinstance(req.response_schema["required"], list)
        assert ("remaining" in req.response_schema["required"]) == (arm == p.MAIN)
        observed.append(agent.view)
    assert observed[0] == observed[1]


def test_panels_and_true_distinct_counts():
    cases = [(c["task"], c["seed"]) for panel in [*p.CASES, *p.NATIVE] for c in p.cases(panel)]
    assert len(cases) == len(set(cases)) == 36
    assert sum(len(p.cases(k)) * len(v) for a in (p.ARMS, p.BRIDGE) for k, v in a.items()) == 130
    with pytest.raises(KeyError):
        p.cases("new")
    with pytest.raises(ValueError):
        run32.address("unknown")


def test_local_port_only(monkeypatch):
    monkeypatch.setenv("BROWSEROPS_R32_14B_PORT", "12434")
    assert run32.address(p.LARGE) == "http://127.0.0.1:12434"
    monkeypatch.setenv("BROWSEROPS_R32_14B_PORT", "https://foreign.example")
    with pytest.raises(ValueError):
        run32.address(p.LARGE)


def test_combination_oracle_depends_on_both_sources():
    for case in p.CASES["combination"]:
        spec = combination32.workflow(case["task"], case["seed"])
        assert spec.title in spec.goal
        proof = spec.expected[1]
        assert len(proof.keys() & spec.receipt.keys()) == 2
        assert len(proof.keys() & spec.records[spec.title].keys()) == 2
        assert any(k not in spec.expected[0] and k not in spec.receipt for k in proof)
        assert all(v not in spec.goal for v in proof.values())
