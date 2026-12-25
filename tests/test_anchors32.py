"""Synthetic screen fixtures, no benchmark identifiers or live model clients."""

from __future__ import annotations

import math

import pytest
from PIL import Image, ImageDraw

from evals.miniwob import anchors32, replay31


def feed(offset=0, count=6, thumb=True):
    """Every visible row has an opener and two visually reversed action icons."""
    screenshot = Image.new("RGB", (270, 240), "white")
    if thumb:
        ImageDraw.Draw(screenshot).rectangle([204, 57, 212, 98], fill="gray")
    nodes = []
    extra = {}
    lines = []

    def add(key, role, rect, children=(), name="", clickable=False):
        item = {
            "nodeId": str(key),
            "role": {"value": role},
            "name": {"value": name},
            "childIds": [str(v) for v in children],
        }
        nodes.append(item)
        if rect is None:
            lines.append(f"{role} {name!r}")
            return
        item["browsergym_id"] = str(key)
        _, y, _, h = rect
        visible = max(0, min(190, y + h) - max(30, y)) / h
        extra[str(key)] = {"visibility": visible, "bbox": rect, "clickable": clickable}
        if clickable and visible >= 0.5:
            lines.append(f"[{key}] {role} {name!r}, clickable")

    add(1, "list", [20, 30, 196, 160], [10 * (n + 1) for n in range(count)])
    for n in range(count):
        start = 10 * (n + 1)
        y = 30 + 70 * n - offset
        add(
            start,
            "generic",
            [20, y, 180, 70],
            [start + 1, start + 3, start + 5, start + 6],
            clickable=True,
        )
        add(start + 1, "generic", [23, y + 2, 44, 14], [start + 2])
        add(start + 2, "StaticText", None, name=f"Member-{n}")
        add(start + 3, "generic", [78, y + 2, 44, 14], [start + 4])
        add(start + 4, "StaticText", None, name=f"@crew{n}")
        add(start + 5, "image", [170, y + 37, 14, 14], clickable=True)
        add(start + 6, "image", [150, y + 37, 14, 14], clickable=True)
    return {
        "axtree_object": {"nodes": nodes},
        "extra_element_properties": extra,
        "screenshot": screenshot,
    }, "\n".join(lines)


def test_visible_matching_row_and_correct_icon_order():
    obs, page = feed()
    result = anchors32.project(obs, page, "Open the item tagged @crew1.")
    assert "Member-1 (@crew1)" in result["labels"]["20"]
    assert "1 of 2 from left" in result["labels"]["26"]
    assert "2 of 2 from left" in result["labels"]["25"]
    assert "[25]" in result["hint"] and "[15]" not in result["hint"]
    assert "Member-5" not in repr(result)
    assert set(result["scroll"]) == {"down"}


def test_no_partial_handle_match():
    obs, page = feed()
    result = anchors32.project(obs, page, "Look for @crew11.")
    assert "[25]" not in result["hint"]


def test_partially_clipped_row_never_exposes_hidden_controls():
    obs, page = feed()
    state = anchors32.project(obs, page, "Find @crew2.")
    assert "clipped" in state["hint"] and "down" in state["hint"]
    assert "@crew2" not in repr(state["labels"])
    assert "30" not in state["labels"]
    obs, page = feed(offset=105)
    updated = anchors32.project(obs, page, "Find @crew2.")
    assert "@crew2" in updated["labels"]["35"]
    assert "[35]" in updated["hint"]


def test_hidden_word_never_changes_scroll_or_hints():
    obs, page = feed()
    a = anchors32.project(obs, page, "Open Member-5.")
    for node in obs["axtree_object"]["nodes"]:
        if node["nodeId"] == "62":
            node["name"]["value"] = "Not visible"
    b = anchors32.project(obs, page.replace("Member-5", "Not visible"), "Open Member-5.")
    assert a == b


def test_exclude_action_if_identifier_missing_from_projection():
    obs, page = feed()
    state = anchors32.project(obs, page.replace("[26] ", ""), "Open @crew1.")
    assert "26" not in state["labels"]


@pytest.mark.parametrize("offset,expected", [(0, {"down"}), (105, {"up", "down"}), (260, {"up"})])
def test_physical_wheel_is_replayable_and_bounded(offset, expected):
    obs, page = feed(offset=offset)
    result = anchors32.project(obs, page, "Look for the other accounts.")
    assert set(result["scroll"]) == expected
    for name, controls in result["scroll"].items():
        x, y, dx, dy = controls
        assert all(type(v) is int for v in controls)
        assert 20 <= x < 200 and 30 <= y < 190
        assert dx == 0 and 0 < abs(dy) <= 160 and (dy > 0) == (name == "down")
        cmd = f"scroll_at({x}, {y}, {dx}, {dy})"
        replay31.check_command(cmd, page, "fresh31")
        with pytest.raises(ValueError):
            replay31.check_command(cmd, page, "transfer31")


@pytest.mark.parametrize("count,thumb", [(6, False), (2, True), (2, False)])
def test_overflow_and_thumb_are_both_required(count, thumb):
    obs, page = feed(count=count, thumb=thumb)
    data = anchors32.project(obs, page, "Find Member-0.")
    assert data["labels"] and not data["scroll"]


def test_endcap_arrows_and_vertical_border_are_not_a_scroll_thumb():
    obs, page = feed(thumb=False)
    draw = ImageDraw.Draw(obs["screenshot"])
    draw.rectangle([205, 40, 212, 44], fill="black")
    draw.rectangle([205, 174, 212, 178], fill="black")
    assert not anchors32.project(obs, page, "Find a row.")["scroll"]
    draw.rectangle([205, 30, 212, 190], fill="black")
    assert not anchors32.project(obs, page, "Find a row.")["scroll"]


@pytest.mark.parametrize("defect", [None, [20, 0, 1], [-1, 4, 0, 20], [4, math.nan, 1, 1]])
def test_unmeasured_container_has_no_wheel(defect):
    obs, page = feed()
    obs["extra_element_properties"]["1"]["bbox"] = defect
    assert not anchors32.project(obs, page, "Check rows.")["scroll"]


def test_nested_screen_does_not_label_every_control_as_first_account():
    obs, page = feed(count=2)
    obs["extra_element_properties"].update(
        {
            "91": {"bbox": [10, 0, 216, 210], "visibility": 1},
            "92": {"bbox": [20, 0, 196, 22], "visibility": 1},
        }
    )
    obs["axtree_object"]["nodes"] += [
        dict(nodeId="91", browsergym_id="91", childIds=["92", "1"]),
        dict(nodeId="92", browsergym_id="92", childIds=[]),
    ]
    labels = anchors32.project(obs, page, "Open Member-0.")["labels"]
    assert "Member-0" in labels["10"] and "Member-1" in labels["20"]


def test_missing_observation_returns_no_actions():
    assert anchors32.project({}, "", "Go") == {"labels": {}, "scroll": {}, "hint": ""}
