from types import SimpleNamespace

import pytest
from PIL import Image

from evals.miniwob import range30 as r

SUBMIT = "[1] button 'Submit', clickable"


def scene(**areas):
    rectangles = {"1": [10, 10, 90, 25], **areas}
    return dict(
        screenshot=SimpleNamespace(shape=(300, 420, 3)),
        extra_element_properties={k: dict(bbox=v, visibility=1) for k, v in rectangles.items()},
    )


def one(obs, page, goal, history=()):
    (item,) = r.candidates(obs, page, goal, history)
    (command,) = item["commands"]
    return command


def test_negative_slider_shrinks_interval_and_only_submits_confirmed_value():
    goal = "Select -3 with the slider then submit."

    def screen(value):
        return f"[8] generic, clickable\nStaticText '{value}'\n{SUBMIT}"

    obs = scene(**{"8": [10, 60, 160, 10], "9": [123, 58, 14, 14]})
    first = one(obs, screen(-2), goal)
    assert first == "mouse_drag_and_drop(130, 65, 70, 65)"
    obs["extra_element_properties"]["9"]["bbox"] = [63, 58, 14, 14]
    second = one(obs, screen(-4), goal, [first])
    assert second == "mouse_drag_and_drop(70, 65, 120, 65)"
    assert one(obs, screen(-3), goal, [first, second]) == "click('1')"


def test_multiple_ranges_use_first_unmatched_thumb():
    obs = scene(
        **{
            "4": [10, 60, 160, 10],
            "5": [43, 58, 14, 14],
            "8": [10, 90, 160, 10],
            "9": [63, 88, 14, 14],
        }
    )
    page = (
        "[4] generic, clickable\nStaticText '2'\n[8] generic, clickable\n"
        "[9] generic, focused\nStaticText '3'\n" + SUBMIT
    )
    assert (
        one(obs, page, "Set sliders to [2,4] then submit.") == "mouse_drag_and_drop(70, 95, 90, 95)"
    )
    assert not r.candidates(obs, page, "Set the slider to 2 then submit.")
    obs["extra_element_properties"]["9"]["visibility"] = 0
    assert not r.candidates(obs, page, "Set sliders to [2,4] then submit.")


def test_select_only_visible_paragraph_then_verify_highlight(monkeypatch):
    pixels = Image.new("RGB", (420, 300), "white")
    pixels.paste("black", (40, 61, 100, 72))
    monkeypatch.setattr(Image, "fromarray", lambda _: pixels)
    obs = scene(**{"7": [20, 60, 140, 15]})
    page = SUBMIT + "\nStaticText 'Hello'"
    goal = "Highlight the paragraph and click submit."
    drag = one(obs, page, goal)
    assert drag == "mouse_drag_and_drop(37, 61, 104, 72)"
    assert not r.candidates(obs, page, goal, [drag])
    pixels.paste("blue", (40, 60, 100, 74))
    assert one(obs, page, goal, [drag]) == "click('1')"
    assert not r.candidates(obs, page + "\nStaticText 'Other'", goal)


@pytest.mark.parametrize("direction,amount", [("bottom", 16000), ("top", -16000)])
def test_scroll_distinct_directions_and_no_unrequested_submit(direction, amount):
    obs = scene(**{"8": [10, 60, 160, 90]})
    obs["axtree_object"] = {
        "nodes": [
            dict(
                role={"value": "textbox"},
                browsergym_id="8",
                properties=[{"name": "multiline", "value": {"value": True}}],
            )
        ]
    }
    goal = f"Scroll the text to the {direction} and submit."
    cmd = one(obs, SUBMIT, goal)
    assert cmd == f"scroll_at(90, 105, 0, {amount})"
    assert one(obs, SUBMIT, goal, [cmd]) == "click('1')"
    assert not r.candidates(obs, SUBMIT, goal.replace("submit", "do not submit"))
    assert not r.candidates(obs, SUBMIT, "Choose some option and submit.")
