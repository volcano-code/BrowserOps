"""Navigation scope and synthetic decision probes, with no network or model."""

import json
from types import SimpleNamespace

import pytest

from evals.miniwob import view29 as v

PAGE = """[1] link 'Active', selected=True
[2] link 'Completed'
[3] button 'Clear completed'
[4] checkbox 'Completed', checked='false'
[5] link 'All'
[6] textbox ''"""


@pytest.mark.parametrize(
    "text",
    [
        "Visit Completed",
        "Completed",
        "Show the Completed view",
        'Go to "Completed"',
        "Switch to the Completed page",
    ],
)
def test_exact_destination(text):
    assert v.scope(v.Intent(text), PAGE) == {"click": ["2"]}


@pytest.mark.parametrize(
    "text", ["Show", "Visit Missing", "Completed or Active", "Clear completed", ""]
)
def test_no_guess(text):
    assert v.scope(v.Intent(text), PAGE) == {}


def test_ambiguous_hidden_and_mutation():
    stage = v.Intent("Visit Completed")
    assert v.scope(stage, PAGE + "\n[8] link 'completed'") == {}
    assert v.scope(stage, PAGE + "\n[8] link 'completed', hidden=True") == {"click": ["2"]}
    assert v.scope(stage, PAGE.replace("link 'Completed'", "button 'Completed'")) == {}
    assert v.scope(v.Intent('Click "Clear completed"'), PAGE) == {"click": ["3"]}
    assert v.scope(v.Intent("Click 'Clear completed'"), PAGE) == {"click": ["3"]}
    assert v.scope(v.Intent('Mark "Completed" as completed'), PAGE) == {"click": ["4"]}


def decision(target):
    return json.dumps(dict(plan=[dict(action="click", target=target, text="")]))


@pytest.mark.parametrize(
    "reply,ok", [(decision("2"), True), (decision("3"), False), ("bad", False)]
)
def test_reject_and_resample_once_per_task(monkeypatch, tmp_path, reply, ok):
    step = dict(
        page=PAGE,
        subgoal=dict(index=0, instruction="Visit Completed", entry=""),
        command="click('3')",
        reply=decision("3"),
        scope={"click": ["1", "2", "3"]},
        plan_index=0,
        feedback="prior feedback",
        limit=1,
    )
    rows = [dict(goal="Visit Completed", task="task", seed=7, steps=[step, step])]
    identity = dict(model=v.MODEL, digest="c" * 64, ollama="mock")
    monkeypatch.setattr(v.followup29, "check", lambda _: rows)
    monkeypatch.setattr(
        v.followup29,
        "read",
        lambda path: (
            dict(**identity, panel=path.parent.name, strategy="sequence29"),
            "b" * 64,
            rows,
        ),
    )
    monkeypatch.setattr(v.run, "local_model", lambda _: identity)
    calls = []

    def decide(*args):
        assert args == (
            v.MODEL,
            v.Intent("Visit Completed"),
            PAGE,
            {"click": ["2"]},
            1,
            "prior feedback",
        )
        calls.append(args)
        return SimpleNamespace(
            content=reply, usage=SimpleNamespace(input_tokens=12, output_tokens=4)
        )

    monkeypatch.setattr(v.sequence29, "decide", decide)
    offline = v.evaluate(tmp_path, True)
    assert len(calls) == 0 and offline["rejected_count"] == 4
    data = v.evaluate(tmp_path, False)
    assert data["browser_actions"] == 0 and data["model_calls"] == len(calls) == 2
    assert data["matching_links"] == 2 * int(ok)
    assert data["rejected"][0]["probe"]["reply"] == reply
    assert "probe" not in data["rejected"][1]
