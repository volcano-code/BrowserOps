"""No browsers or models are needed for verification of the replay logic."""

import pytest

from evals.miniwob.replay import replay


class Env:
    def __init__(self, page="[13] button", raw=1):
        self.page = page
        self.raw = raw
        self.commands = []

    def reset(self, seed):
        assert seed == 42
        return {"goal": "Click", "axtree_object": self.page, "extra_element_properties": {}}, {}

    def step(self, command):
        self.commands.append(command)
        info = {"task_info": {"RAW_REWARD_GLOBAL": self.raw}}
        return {"last_action_error": ""}, int(self.raw > 0), True, False, info


def flatten(tree, **kwargs):
    return tree


@pytest.fixture
def row():
    step = {
        "page": "[13] button",
        "reply": '{"action":"click","target":"13","text":""}',
        "command": "click('13')",
        "action_error": False,
    }
    return {
        "seed": 42,
        "task": "click-test-2",
        "steps": [{"page": step["page"], "error": "invalid_action"}, step],
        "goal": "Click",
        "reward": 1,
        "raw_reward": 1,
        "terminated": True,
        "truncated": False,
        "outcome": "success",
    }


def test_only_validated_actions_replayed(row):
    env = Env()
    assert not replay(env, row, flatten)["differences"]
    assert env.commands == ["click('13')"]


@pytest.mark.parametrize(
    "change",
    [
        {"command": "click('14')"},
        {"reply": '{"action":"unknown","target":"13","text":""}'},
        {"page": "[15] button"},
    ],
)
def test_inconsistent_action_rejected_before_step(row, change):
    env = Env()
    row["steps"][-1].update(change)
    with pytest.raises(ValueError):
        replay(env, row, flatten)
    assert not env.commands


def test_goal_and_current_id_required(row):
    env = Env("[14] button")
    assert "target_absent:2" in replay(env, row, flatten)["differences"]
    row["goal"] = "Other"
    assert "goal" in replay(env, row, flatten)["differences"]
    assert not env.commands


def test_distinguish_binary_raw_and_terminal(row):
    assert "raw_reward" in replay(Env(raw=0.5), row, flatten)["differences"]
    row["truncated"] = True
    diff = replay(Env(raw=-1), row, flatten)["differences"]
    assert set(diff) == {"reward", "raw_reward", "success", "truncated"}


def test_no_browser_action_means_no_raw_reward(row):
    row.update(steps=[], reward=0, raw_reward=None, terminated=False, outcome="no_targets")
    assert not replay(Env(), row, flatten)["differences"]
