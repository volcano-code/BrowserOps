"""Synthetic vision checks, completely independent of benchmark templates."""

import json

import pytest
from PIL import Image, ImageDraw

from evals.miniwob.geometry30 import candidates

PAGE = "[32] image '', clickable"
CIRCLE = "Click on the center of the circle."
DRAG = "Drag the smaller object inside the larger one."


def surface():
    img = Image.new("RGB", (201, 161), "white")
    obs = {"screenshot": img, "extra_element_properties": {"32": {"bbox": [30, 10, 150, 140]}}}
    return obs, ImageDraw.Draw(img)


def test_outline_isolated_from_frame_and_corrected_with_visual_feedback():
    obs, draw = surface()
    draw.ellipse((64, 30, 115, 81), outline="black", width=2)
    draw.rectangle((44, 143, 141, 160), outline="black")
    (first,) = candidates(obs, PAGE, CIRCLE)
    assert first["commands"] == ["mouse_click(90, 56)"]
    assert not first["evidence"]["refine"]
    draw.ellipse((89, 54, 96, 61), fill="blue")
    (second,) = candidates(obs, PAGE, CIRCLE)
    assert second["commands"] == ["mouse_click(87, 54)"]
    assert second["evidence"]["marker_xy"] == [93, 58]
    draw.rectangle((85, 50, 100, 65), fill="white")
    draw.ellipse((86, 52, 93, 59), fill="blue")
    assert candidates(obs, PAGE, CIRCLE) == []


def test_ambiguous_shape_or_non_circular_outline_has_no_candidate():
    obs, draw = surface()
    draw.rectangle((60, 30, 120, 90), outline="black")
    assert not candidates(obs, PAGE, CIRCLE)
    draw.ellipse((125, 30, 154, 59), outline="black")
    assert not candidates(obs, PAGE, CIRCLE)


@pytest.mark.parametrize(
    "target,expected",
    [
        ("(-1, 1)", [59, 21]),
        ("(0,0)", [89, 51]),
        ("(2,-2)", [149, 111]),
        ("(-2,0)", None),
        ("(-1,2)", None),
        ("(0.5,1)", None),
    ],
)
def test_irregular_origin_inverts_y_and_rejects_unrepresented_coordinates(target, expected):
    obs, draw = surface()
    draw.line((40, 50, 175, 50), fill="black")
    draw.line((88, 10, 88, 134), fill="black")
    for x in (58, 88, 118, 148):
        for y in (20, 50, 80, 110):
            draw.ellipse((x - 3, y - 3, x + 3, y + 3), fill="red")
    data = candidates(obs, "[32] SvgRoot ''", "Click grid coordinate " + target)
    if expected is None:
        assert not data
        return
    assert data[0]["evidence"]["xy"] == expected
    assert json.loads(json.dumps(data)) == data


def test_box_drag_uses_containment_and_stops_on_observed_success():
    obs, _ = surface()
    props = obs["extra_element_properties"]
    props["32"]["bbox"] = [30, 10, 80, 80]
    props["22"] = {"bbox": [125, 55, 20, 20]}
    page = "[22] generic, clickable\n[32] generic, clickable"
    (choice,) = candidates(obs, page, DRAG)
    assert choice["commands"] == ["mouse_drag_and_drop(135, 65, 70, 50)"]
    props["22"]["bbox"] = [60, 40, 20, 20]
    assert not candidates(obs, page, DRAG)


def test_drag_wholly_inside_graphic():
    obs, draw = surface()
    draw.rectangle((36, 24, 60, 48), fill="blue")
    draw.rectangle((84, 22, 161, 100), outline="black")
    (a,) = candidates(obs, PAGE, DRAG)
    assert a["evidence"]["control"] == a["evidence"]["destination"] == "32"


@pytest.mark.parametrize("connected", [True, False])
def test_midpoint_requires_rendered_evidence(connected):
    obs, draw = surface()
    if connected:
        draw.line((54, 33, 143, 76), fill="black", width=2)
    else:
        draw.ellipse((50, 29, 58, 37), fill="red")
        draw.ellipse((139, 72, 147, 80), fill="red")
    instruction = "Click the midpoint of the line."
    (a,) = candidates(obs, PAGE, instruction)
    assert abs(a["evidence"]["xy"][0] - 99) <= 1
    assert abs(a["evidence"]["xy"][1] - 55) <= 1
    assert not candidates(obs, PAGE, "Do not " + instruction)
    assert not candidates(obs, "", instruction)
    obs["extra_element_properties"]["32"]["visibility"] = 0
    assert not candidates(obs, PAGE, instruction)
