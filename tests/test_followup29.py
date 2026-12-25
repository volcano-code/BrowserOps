"""Synthetic controller, web page and task. No real test material or model access."""

import base64
import json
import sys
from types import SimpleNamespace

import pytest

from browserops_agent import trace
from evals.miniwob import followup29 as study
from evals.miniwob import planner29, run, vision28

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)
PAGE = "[4] button 'Open', clickable"
CASE = {"task": "synthetic", "group": "test", "seed": 492}
COMMAND = "click('4')"


class Env:
    def __init__(self, events):
        self.events = events

    def reset(self, *, seed):
        assert seed == CASE["seed"]
        return {
            "goal": "Open",
            "axtree_object": PAGE,
            "extra_element_properties": {},
            "screenshot": SimpleNamespace(shape=(1, 1, 3)),
        }, {}

    def step(self, command):
        assert command == COMMAND
        self.events.append("dispatch")
        return {"last_action_error": ""}, 1.0, True, False, {"task_info": {"RAW_REWARD_GLOBAL": 1}}

    def close(self):
        self.events.append("close")


def controller(env, seed, model, flatten, strategy, folder):
    obs, _ = env.reset(seed=seed)
    env.step(COMMAND)
    return dict(
        goal=obs["goal"],
        reward=1.0,
        raw_reward=1.0,
        elapsed_s=0.9,
        terminated=True,
        truncated=False,
        outcome="success",
        steps=[
            dict(
                page=PAGE,
                action_error=False,
                scope=dict(click=["4"]),
                points={},
                limit=1,
                model_call=True,
                input_tokens=2,
                output_tokens=3,
                plan_index=0,
                command=COMMAND,
                reply=json.dumps({"plan": [{"action": "click", "target": "4", "text": ""}]}),
            )
        ],
    )


@pytest.fixture
def events(monkeypatch):
    events = []
    monkeypatch.setattr(study, "sources", lambda *_: {"mock.py": "a" * 64})
    monkeypatch.setattr(study, "version", lambda *_: "test")
    monkeypatch.setattr(run, "preflight", lambda: "test")
    monkeypatch.setattr(
        run, "local_model", lambda model: dict(model=model, digest="c" * 64, ollama="test")
    )
    monkeypatch.setattr(
        vision28, "local_model", lambda: dict(model=vision28.MODEL, digest="d" * 64, ollama="test")
    )
    monkeypatch.setattr(vision28, "frame", lambda *args: (PNG, {}))
    monkeypatch.setattr(planner29, "interact", controller)
    monkeypatch.setitem(
        sys.modules, "evals.miniwob.sequence29", SimpleNamespace(interact=controller)
    )

    def make(task):
        assert task == CASE["task"]
        return Env(events), lambda tree, **kwargs: tree

    monkeypatch.setattr(study.todo29, "make", make)
    monkeypatch.setitem(study.panels29.PANELS, "external29", [CASE])
    monkeypatch.setitem(
        sys.modules, "evals.miniwob.transfer29", SimpleNamespace(make=make, CASES=[CASE])
    )
    return events


def cli(monkeypatch, tmp_path, *args):
    monkeypatch.setattr(sys, "argv", ["followup29", "--output", str(tmp_path), *args])
    study.main()


@pytest.mark.parametrize(
    ("panel", "strategy"),
    [("external29", "sequence29"), ("transfer29", "sequence29"), ("transfer29", "grounded29")],
)
def test_followup_arm(tmp_path, events, monkeypatch, panel, strategy):
    cli(monkeypatch, tmp_path, "--panel", panel, "--strategy", strategy)
    rows = study.check(tmp_path)
    assert rows[0]["steps"][0]["command"] == COMMAND
    assert events == ["dispatch", "close"] * 2
    replay = json.loads((tmp_path / "replay.json").read_text())
    assert replay["exact_matches"] == 1 and replay["strategy"] == strategy
    with pytest.raises(SystemExit):
        cli(monkeypatch, tmp_path, "--replay")


def test_replay_has_no_model_dependency_and_checks_results(tmp_path, events, monkeypatch):
    cli(
        monkeypatch, tmp_path, "--panel", "external29", "--strategy", "sequence29", "--defer-replay"
    )
    assert events == ["dispatch", "close"]
    monkeypatch.setattr(run, "local_model", lambda *_: pytest.fail("unexpected model lookup"))
    monkeypatch.setattr(vision28, "local_model", lambda *_: pytest.fail("unexpected vision lookup"))
    cli(monkeypatch, tmp_path, "--replay")
    assert events == ["dispatch", "close"] * 2
    output = tmp_path / "replay.json"
    trace.write_json(output, json.loads(output.read_text()) | {"successes": 0})
    with pytest.raises(ValueError, match="counts"):
        study.check(tmp_path)


def test_fresh_environment_cannot_be_replayed_with_changed_code(tmp_path, events, monkeypatch):
    study.execute(tmp_path, "transfer29", "grounded29", "controller")
    monkeypatch.setattr(study, "sources", lambda *_: {"mock.py": "b" * 64})
    with pytest.raises(ValueError, match="protocol"):
        study.replay(tmp_path)
    assert events == ["dispatch", "close"]


def test_reject_unbound_command_before_writing_episode(tmp_path, events, monkeypatch):
    def altered(*args):
        data = controller(*args)
        data["steps"][0]["command"] = "click('5')"
        return data

    monkeypatch.setattr(planner29, "interact", altered)
    with pytest.raises(ValueError, match="command"):
        study.execute(tmp_path, "transfer29", "grounded29", "controller")
    assert events == ["dispatch", "close"]
    with pytest.raises(ValueError, match="incomplete"):
        study.read(tmp_path)


def test_reject_primary_baseline_as_followup(tmp_path):
    with pytest.raises(ValueError, match="strategy"):
        study.execute(tmp_path, "external29", "grounded29", "controller")
