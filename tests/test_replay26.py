"""Replay validation for queued plans, without BrowserGym or a local model."""

import json

import pytest

from evals.miniwob import panels26, run
from evals.miniwob.replay import checked_steps, journal_strategy, replay

PAGE = "[11] button 'One'\n[12] button 'Two'"


def step(index, ids=("11", "12")):
    actions = [{"action": "click", "target": bid, "text": ""} for bid in ids]
    return {
        "reply": json.dumps({"plan": actions}),
        "plan_index": index,
        "model_call": index == 0,
        "page": PAGE,
        "command": f"click('{ids[index]}')",
        "action_error": False,
    }


def test_frozen_protocol():
    assert journal_strategy({"cases": run.PANEL}) == "legacy"
    panel, cases = next(iter(panels26.PANELS.items()))
    for strategy in panels26.STRATEGIES:
        header = {"cases": cases, "panel": panel, "strategy": strategy}
        assert journal_strategy(header) == strategy
        for change in ({"panel": "invalid"}, {"strategy": "invalid"}, {"cases": []}):
            with pytest.raises(ValueError):
                journal_strategy(header | change)


def test_fresh_plan_after_rejected_reply():
    steps = [step(0), {"error": "invalid_action"}, step(0), step(1)]
    assert checked_steps({"steps": steps}, "full") == [
        ("click('11')", "11"),
        None,
        ("click('11')", "11"),
        ("click('12')", "12"),
    ]


@pytest.mark.parametrize(
    "steps",
    [
        [step(1)],
        [step(0), step(1) | {"command": "click('11')"}],
        [step(0), step(1, ("12", "12"))],
        [step(0), {"error": "invalid_action"}, step(1)],
        [step(0), step(1) | {"model_call": True}],
        [step(0) | {"model_call": False}],
        [step(0) | {"plan_index": False}],
        [step(0), step(1) | {"plan_index": -1}],
        [step(0), step(1) | {"plan_index": 2}],
        [step(0), step(1) | {"page": "[11] button"}],
        [step(0, ("11",) * 5)],
        [step(0)] * 7,
    ],
)
def test_reject_invalid_queue_before_reset(steps):
    with pytest.raises(ValueError):
        replay(None, {"steps": steps}, None, "full")


class Env:
    def __init__(self, second):
        self.commands = []
        self.second = second

    @staticmethod
    def obs(page):
        return {
            "goal": "Select both",
            "axtree_object": page,
            "extra_element_properties": {},
            "last_action_error": "",
        }

    def reset(self, seed):
        return self.obs(PAGE), {}

    def step(self, command):
        self.commands.append(command)
        done = len(self.commands) == 2
        return (
            self.obs(self.second),
            int(done),
            done,
            False,
            {"task_info": {"RAW_REWARD_GLOBAL": int(done)}},
        )


@pytest.mark.parametrize("same", [True, False])
def test_queued_target_revalidated_against_live_observation(same):
    row = {
        "steps": [step(0), step(1)],
        "goal": "Select both",
        "task": "buttons",
        "seed": 42,
        "reward": 1,
        "raw_reward": 1,
        "terminated": True,
        "truncated": False,
        "outcome": "success",
    }
    env = Env(PAGE if same else "[11] button")
    result = replay(env, row, lambda tree, **kw: tree, "full")
    if same:
        assert not result["differences"]
        assert env.commands == ["click('11')", "click('12')"]
    else:
        assert "target_absent:2" in result["differences"]
        assert env.commands == ["click('11')"]
