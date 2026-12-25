import json

import pytest

from evals.miniwob import supp32, surface32


@pytest.mark.parametrize(
    "term, value, accepted",
    [
        ("less than", "48.40", True),
        ("less than", "48.60", False),
        ("over", "48.60", False),
        ("below", "54.00", False),
        ("above", "49.22", True),
        ("above", "invalid", False),
    ],
)
def test_price_readback(term, value, accepted):
    goal = f"Click the button when the value is {term} $48.60."
    display = f"StaticText '${value}'"
    assert surface32.meets(goal, display) is accepted
    assert not surface32.meets(goal, display + "\nStaticText '$47.50'")
    assert not surface32.meets(goal, "")


def projection() -> dict:
    return dict(size=[200, 200], boxes={}, anchors=dict(labels={}, scroll={}, hint=""), glyphs=[])


def test_model_choice_waits_for_new_observation_and_detects_disappearing_target():
    goal = "Click confirm if the price is below $12.99."
    page = "[11] button 'Confirm', clickable"
    cycle = supp32.Cycle(goal)
    assert cycle.state.prepare(goal, page, projection(), 14)
    assert cycle.decide(json.dumps(dict(option="1", text="", next="confirm"))) == supp32.WAIT
    assert cycle.automatic(page + "\nStaticText '$12.99'") == supp32.WAIT
    assert cycle.automatic(page + "\nStaticText '$10.00'") == "click('11')"
    cycle.pending = "click('11')"
    with pytest.raises(ValueError):
        cycle.automatic("StaticText '$10.00'")


def test_geometry_uses_readback_before_submit():
    state = surface32.Surface()
    goal = "Resize the height so the height is smaller. Submit."
    page = "[9] textbox ''\n[10] button 'Submit', clickable"
    frame = projection()
    frame["boxes"] = {"9": [20, 30, 90, 90]}
    assert state.prepare(goal, page, frame, 14)
    command = state.decide(json.dumps(dict(option="op1", text="", next="resize")))
    assert command == "mouse_drag_and_drop(100, 110, 100, 80)"
    state.observe(command, page, False)
    frame["boxes"]["9"][-1] = 60
    req = state.prepare(goal, page, frame, 13)
    assert req and "drag resize" not in req.messages[1]["content"]


def test_scroll_not_repeated_with_identical_visible_rows():
    state = surface32.Surface()
    frame = projection()
    frame["anchors"]["scroll"] = {"down": [65, 75, 0, 92]}
    frame["anchors"]["labels"] = {"3": "row A"}
    assert state.prepare("Find B", "", frame, 14)
    command = state.decide(json.dumps(dict(option="op1", text="", next="scroll")))
    state.observe(command, "", False)
    assert state.prepare("Find B", "", frame, 13) is None
    frame["anchors"]["labels"] = {"4": "row C"}
    assert state.prepare("Find B", "", frame, 12)
