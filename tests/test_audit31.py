"""Reconstruct policy decisions from a synthetic observation, never a benchmark answer."""

import json
from copy import deepcopy

import pytest

from evals.miniwob import audit31, planner31, replay30


def fixture() -> dict:
    engine = planner31.Planner(planner31.Memory(True), True)
    goal = "Show the basket."
    page = "[1] link 'Profile'\n[2] link 'Basket'"
    scope = engine.scope(page, goal)
    req = engine.request(goal, page, scope, {}, 14)
    plan = ["Open basket"]
    entry = dict(
        page=page,
        scope=scope,
        feedback="",
        revision=True,
        plan=plan,
        tool="click:2",
        memory=engine.memory.view(),
        command="click('2')",
        action_error=False,
        request_sha256=replay30.sha([req.messages, req.response_schema]),
        reply=json.dumps(dict(plan=plan, tool="click:2", text="", effect="change")),
    )
    return dict(steps=[entry], goal=goal)


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("command", "click('1')"),
        ("memory", {}),
        ("feedback", "changed"),
        ("scope", {"click": ["2"]}),
        ("revision", False),
        ("tool", "click:1"),
        ("plan", ["Inspect profile"]),
        ("request_sha256", "0" * 64),
        ("reply", "{}"),
    ],
)
def test_proposal_binding(key, value):
    row = fixture()
    audit31.verify_proposals(row, "plan31", 14)
    bad = deepcopy(row)
    bad["steps"][0][key] = value
    bad["steps"][0]["verify"] = "ok"
    with pytest.raises(ValueError):
        audit31.verify_proposals(bad, "plan31", 14)


def test_count_distinct_targets_not_verbs():
    assert audit31.targets({"scope": {"hover": ["1"], "click": ["1"]}}, "react31") == 1
    assert audit31.targets(fixture()["steps"][0], "plan31") == 2
    rows = [
        dict(raw_reward=i, checkpoint_score=i, full_credit=bool(i), outcome="end") for i in (0, 1)
    ]
    data = audit31.aggregate(rows)
    assert data["full_credit"] == 1 and data["episodes"] == 2 and data["mean_checkpoint"] == 0.5
