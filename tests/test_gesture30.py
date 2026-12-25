"""Gesture proposals are tied to visible evidence. No browser or model required."""

import pytest
from PIL import Image, ImageDraw

from evals.miniwob import gesture30 as g

SURFACE = "[4] SvgRoot ''\n[31] button 'Submit', clickable"


def sample():
    img = Image.new("RGB", (260, 260), "white")
    props = {"4": {"bbox": [5, 20, 190, 190]}, "31": {"bbox": [40, 220, 100, 25]}}
    return {"screenshot": img, "extra_element_properties": props}, ImageDraw.Draw(img)


@pytest.mark.parametrize("direction", ["up", "down", "left", "right"])
def test_drag_confirms_only_with_visible_displacement(direction):
    goal = f"Drag the circle {direction} then press Submit."
    obs, draw = sample()
    draw.ellipse((84, 90, 116, 122), fill="blue")
    (item,) = g.candidates(obs, SURFACE, goal, [])
    assert item["evidence"]["direction"] == direction
    assert len(item["commands"]) == 1
    assert not g.candidates(obs, SURFACE, goal, item["commands"])
    x, y = item["evidence"]["xy"]
    draw.rectangle((84, 90, 116, 122), fill="white")
    draw.ellipse((x - 16, y - 16, x + 16, y + 16), fill="blue")
    (confirm,) = g.candidates(obs, SURFACE, goal, item["commands"])
    assert confirm["commands"] == ["click('31')"]
    assert confirm["evidence"]["displacement"] > 0


@pytest.mark.parametrize(
    "request_text,dest",
    [
        ("to the bottom.", 27),
        ("down by one position.", 22),
        ("to the 2nd position.", 22),
        ("below Greek.", 22),
        ("to the 9th position.", None),
    ],
)
def test_list_reordering_with_adjacent_labels(request_text, dest):
    obs, draw = sample()
    lines = []
    for i, (k, name) in enumerate([(10, "Latin"), (22, "Greek"), (27, "Egyptian")]):
        y = 30 + 45 * i
        draw.rectangle((30, y + 12, 42, y + 27), fill="black")
        lines.append(f"[{k}] listitem ''\nStaticText '{name}'")
        obs["extra_element_properties"][str(k)] = {"bbox": [20, y, 160, 40]}
    goal = f"Drag Latin {request_text}"
    result = g.candidates(obs, "\n".join(lines), goal, [])
    if not dest:
        assert result == []
        return
    assert result[0]["evidence"]["destination"] == str(dest)
    assert result[0]["evidence"]["start_xy"] == [36, 50]
    assert not g.candidates(obs, "\n".join(lines), goal, result[0]["commands"])


def test_midpoint_correction_respects_mark_and_line():
    obs, draw = sample()
    for x in (38, 138):
        draw.ellipse((x - 5, 90, x + 4, 99), fill="black")
    goal = "Click the mid-point between two dots, then press Submit."
    (initial,) = g.candidates(obs, SURFACE, goal, [])
    assert initial["commands"] == ["mouse_click(88, 95)"]
    draw.line((38, 95, 90, 98, 138, 95), fill="blue", width=1)
    draw.ellipse((85, 93, 94, 102), fill="blue")
    (correction,) = g.candidates(obs, SURFACE, goal, initial["commands"])
    assert correction["evidence"]["refine"]


def test_rejects_hidden_and_ambiguous_shapes():
    obs, draw = sample()
    draw.ellipse((40, 70, 80, 110), fill="green")
    goal = "Drag the item right."
    assert not g.candidates(obs, SURFACE, "Do not " + goal, [])
    obs["extra_element_properties"]["4"]["visibility"] = 0
    assert not g.candidates(obs, SURFACE, goal, [])
    obs["extra_element_properties"]["4"]["visibility"] = 1
    draw.ellipse((140, 70, 180, 110), fill="green")
    assert not g.candidates(obs, SURFACE, goal, [])
