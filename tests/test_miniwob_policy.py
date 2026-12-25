"""No optional benchmark packages or external inference required."""

import json

import pytest

from browserops_agent import gateway
from evals.miniwob import policy, run


def test_panel_is_balanced_and_separate_from_smoke(tmp_path):
    assert len(run.PANEL) == len({(c["task"], c["seed"]) for c in run.PANEL}) == 100
    assert len({c["task"] for c in run.PANEL}) == 20
    assert {c["seed"] for c in run.PANEL} == set(range(2511, 2516))
    assert not {c["task"] for c in run.SMOKE} & {c["task"] for c in run.PANEL}
    with pytest.raises(ValueError, match="unchanged"):
        run.html_url(tmp_path)


def test_observation_budget_and_action_contract():
    page, ids = policy.observation(
        "RootWebArea 'Title'\n[1] generic\n [23] button 'Go'\n"
        "InlineTextBox 'Go'\n[99] textbox " + "x" * 4000
    )
    assert (page, ids) == ("[23] button 'Go'", ["23"])
    req = policy.request("pick", page, ids, [])
    assert req.response_schema["properties"]["target"]["enum"] == ids
    assert json.loads(req.messages[1]["content"]) == {"goal": "pick", "page": page, "history": []}
    assert policy.Action(action="click", target="23", text="").command(ids) == "click('23')"


@pytest.mark.parametrize(
    ("action", "target", "text"),
    [
        ("click", "1", "Go"),
        ("click", "2", ""),
        ("fill", "1", "\n"),
        ("fill", "1", "x" * 161),
        ("focus", "not-an-id", ""),
        ("goto", "1", ""),
    ],
)
def test_reject_invalid_model_actions(action, target, text):
    with pytest.raises(ValueError):
        policy.Action(action=action, target=target, text=text).command(["1"])


class Env:
    def __init__(self, done, page):
        self.commands = []
        self.done = done
        self.obs = {
            "goal": "pick",
            "axtree_object": page,
            "extra_element_properties": {},
            "last_action_error": "",
            "private": "unused",
        }

    def reset(self, seed):
        assert seed == run.PANEL[0]["seed"]
        return self.obs, {"private": "unused"}

    def step(self, command):
        self.commands.append(command)
        return (
            self.obs,
            int(self.done),
            self.done,
            False,
            {"task_info": {"RAW_REWARD_GLOBAL": 0.1 if self.done else 0}},
        )


def episode(monkeypatch, *, answer, page="[7] button 'Go'", done=True):
    async def complete(self, request):
        assert "unused" not in str(request)
        if isinstance(answer, Exception):
            raise answer
        return gateway.ModelReply(answer, "test", gateway.ModelUsage(10, 5))

    monkeypatch.setattr(gateway.OpenAICompatibleGateway, "complete", complete)
    env = Env(done, page)
    row = run.interact(env, run.PANEL[0], "test", lambda tree, **kwargs: tree)
    return env.commands, row


def test_runner_binds_both_reward_signals_and_prevents_repeated_execution(monkeypatch):
    answer = '{"action":"click","target":"7","text":""}'
    commands, row = episode(monkeypatch, answer=answer)
    assert commands == ["click('7')"]
    assert row["reward"] == 1 and row["raw_reward"] == 0.1
    assert row["steps"][0]["input_tokens"] == 10
    commands, row = episode(monkeypatch, answer=answer, done=False)
    assert len(commands) == 2 and len(row["steps"]) == 3 and row["outcome"] == "repetition"


def test_runner_rejects_local_url_and_invalid_output(monkeypatch):
    with pytest.raises(ValueError, match="local file"):
        episode(monkeypatch, answer="", page="[7] link url='file:///tmp/test'")
    for answer, status in [
        ("{}", "invalid_action"),
        (gateway.GatewayError("timeout"), "gateway_timeout"),
    ]:
        commands, row = episode(monkeypatch, answer=answer)
        assert commands == [] and row["raw_reward"] is None and row["outcome"] == status
    commands, row = episode(monkeypatch, answer="", page="text")
    assert commands == [] and row["steps"] == [] and row["outcome"] == "no_targets"
