"""Test grounded control with unrelated synthetic requests and offline frames."""

import json

import pytest
from PIL import Image, ImageDraw

from evals.miniwob import (
    actions29 as a,
)
from evals.miniwob import (
    cpu29,
    panels26,
    panels28,
    panels29,
    planner28,
    planner29,
    replay29,
    todo29,
)
from evals.miniwob import (
    planner27 as p,
)

PAGE = "[1] textbox 'Note', clickable\n[3] button 'Done', clickable"
CANVAS = "[3] SvgRoot '', clickable"


def test_predeclared_groups_and_long_horizon():
    assert panels29.EXTERNAL == todo29.TASKS
    known = {
        c["task"]
        for registry in (panels26.PANELS, panels28.PANELS)
        for rows in registry.values()
        for c in rows
    }
    assert known.isdisjoint(c["task"] for c in panels29.PANELS["fresh29"])
    assert {k: len(v) for k, v in panels29.PANELS.items()} == {
        "visual29": 15,
        "fresh29": 22,
        "external29": 8,
    }
    assert sum(len(v) * len(panels29.ARMS[k]) for k, v in panels29.PANELS.items()) == 113
    assert {panels29.budget(k) for k in panels29.STRATEGIES} == {14}


def test_batch_advances_only_on_a_new_rendered_label():
    goal = 'Insert the tags: "Delta", "Rho". Hit Enter for each item. Navigate to Details.'
    assert planner29.batch(goal) == (["Delta", "Rho"], "Navigate to Details.")
    assert not planner29.batch(goal.replace("Rho", "Delta"))[0]
    assert not planner29.batch(goal.replace("Enter", "Space"))[0]
    state = planner29.Progress()

    def phase(active=True):
        return planner29.stage(
            goal,
            PAGE,
            p.infer(goal, PAGE),
            {"fill": ["1"], "press": ["1"], "click": ["3"]},
            {},
            {},
            state,
            planner28.Memory(True),
            active,
        )

    assert phase()[2]["entry"] == "Delta"
    before = PAGE.replace("Note'", "Note' value='Delta'")
    press = a.Action(action="press", target="1", text="Enter")
    after = PAGE + "\n[8] label 'Delta'"
    state.observe(press, before, before, False, False)
    state.observe(press, before, after, True, True)
    state.observe(press, before + "\n[8] label 'Delta'", after, False, False)
    assert not state.added
    state.observe(press, before, after, True, False)
    assert phase()[2]["entry"] == "Rho"
    state.observe(press, before.replace("Delta", "Rho"), after.replace("Delta", "Rho"), True, False)
    assert phase()[0] == "follow_up"
    assert phase(False)[0] == "reactive"


def test_regions_bound_to_visible_components():
    image = Image.new("RGB", (180, 128), "white")
    draw = ImageDraw.Draw(image)
    draw.ellipse((16, 16, 44, 44), fill="blue")
    draw.rectangle((120, 32, 145, 57), fill="green")
    regions = a.components(image, (0, 0, 90, 90))
    assert len(regions) == 1 and regions["part0"]["shape"] == "circle"
    press = a.Action(action="click_part", target="3", text="part0")
    scope = {"click_part": ["3"]}
    assert press.command(CANVAS, scope, {"3": regions}) == "mouse_click(30, 30)"
    with pytest.raises(ValueError):
        press.command(PAGE, scope, {"3": regions})
    with pytest.raises(ValueError):
        press.command(CANVAS, scope, {})


@pytest.mark.parametrize(
    "op,target,text",
    [
        ("click_part", "3", "23,64"),
        ("hover", "1", "payload"),
        ("press", "1", "Control+Tab"),
        ("dblclick", "43", ""),
        ("drag_and_drop", "3", "3"),
        ("drag_and_drop", "3", "11"),
        ("scroll_at", "1", "down"),
        ("fill", "1", "bad\ntext"),
    ],
)
def test_reject_unbound_gestures(op, target, text):
    with pytest.raises(ValueError):
        a.Action(action=op, target=target, text=text).command(PAGE, {op: ["1", "3"]}, {})


def test_gestures_are_scoped_and_serialized():
    goal = "Drag this card to that control. Hover on notes."
    scope = a.domain(PAGE, goal, {}, p.Evidence())
    op = a.Action(action="drag_and_drop", target="3", text="1")
    assert op.command(PAGE, scope, {}) == "drag_and_drop('3', '1')"
    assert "drag_and_drop" not in a.domain(PAGE, "Read the note", {}, p.Evidence())
    scroll = a.Action(action="scroll_at", target="1", text="up")
    assert (
        scroll.command(PAGE, {"scroll_at": ["1"]}, {"1": {"up": {"xy": [30, 40]}}})
        == "scroll_at(30, 40, 0, -225)"
    )


def test_replay_rebuilds_both_steps():
    actions = [
        dict(action="fill", target="1", text="X"),
        dict(action="press", target="1", text="Enter"),
    ]
    item = dict(
        page=PAGE,
        reply=json.dumps(dict(plan=actions)),
        limit=2,
        scope={"fill": ["1"], "press": ["1"]},
        points={},
        action_error=False,
    )
    first = dict(**item, plan_index=0, model_call=True, command="fill('1', 'X')")
    second = dict(**item, plan_index=1, model_call=False, command="press('1', 'Enter')")
    assert replay29.checked_steps({"steps": [first, second]}, "grounded29")[-1] == (
        "press('1', 'Enter')",
        "1",
    )
    for corrupt in [
        [second],
        [first, second | {"command": "press('1', 'Tab')"}],
        [first, second | {"model_call": True}],
        [first | {"action_error": True}, second],
    ]:
        with pytest.raises(ValueError):
            replay29.checked_steps({"steps": corrupt}, "grounded29")


def test_cpu_resource_adapter_never_modifies_instructions():
    request = {
        "stream": False,
        "model": "qwen2.5vl:3b",
        "messages": [{"content": "Which shape?"}],
        "options": {"temperature": 0, "num_ctx": 4096, "num_predict": 128},
    }
    adjusted = cpu29.tune(request)
    assert adjusted["messages"] == request["messages"]
    assert adjusted["options"] == {**request["options"], "num_gpu": 0, "num_thread": 4}
    with pytest.raises(ValueError):
        cpu29.tune(request | {"model": "other"})


@pytest.mark.parametrize("route", ["/api/tags", "/api/version", "/api/show", "/api/chat"])
def test_vision_adapter_forwards_fixed_api_routes(route):
    from unittest.mock import Mock

    handler = Mock(path=route)
    if route in ("/api/tags", "/api/version"):
        cpu29.Adapter.do_GET(handler)
    else:
        body = {"model": cpu29.vision28.MODEL}
        if route == "/api/chat":
            body.update(
                stream=False, options={"temperature": 0, "num_ctx": 4096, "num_predict": 128}
            )
        payload = json.dumps(body).encode()
        handler.headers = {"Content-Length": str(len(payload))}
        handler.rfile.read.return_value = payload
        cpu29.Adapter.do_POST(handler)
    handler.forward.assert_called_once()
    assert handler.forward.call_args.args[0] == route
