"""Observed AX targets and canonical single commands for R31."""

from types import SimpleNamespace

import pytest

from evals.miniwob import todo29, tools31

FORM = """[12] textbox 'Customer [13] name'
[13] combobox 'Type' value='Local'
MenuListPopup ''
[14] option 'Local', selected=True
[15] option 'Next day', selected=False
[16] option 'Closed', disabled=True
[17] checkbox 'Notify', checked='false'
[18] button 'Submit'
[19] generic, clickable
StaticText 'Open'
[20] textbox 'Notes', multiline=True, readonly=True
[21] button 'Cancel', disabled=True
[22] listbox 'Type'
[23] option 'Closed'
[24] spinbutton 'Count' value=2"""


def test_visibility_keeps_text_without_target():
    page = "[1] link 'A'\n[2] generic, clickable\nStaticText 'Hidden'\n[3] button 'B'\n[4] tab 'C'"
    obs = {
        "extra_element_properties": {
            "1": {"visibility": 1, "bbox": [0, 0, 20, 30]},
            "2": {"visibility": 0},
            "3": {"visibility": 1, "bbox": [160, 0, 10, 18]},
        },
        "screenshot": SimpleNamespace(shape=(210, 160, 3)),
    }
    text = tools31.visible_page(page, obs)
    assert text == page.replace("[2] ", "").replace("[3] ", "").replace("[4] ", "")
    assert tools31.options(text)["click"] == ["1"]


def test_annotations_are_not_permissions():
    text = """[1] generic 'None, clickable'
[2] generic, clickable, hidden=True
[3] treeitem 'Disabled', disabled=True
[4] generic, clickable, ignored=True
[5] button 'Demo, disabled=True'
[6] textbox 'Status', readonly=True
[7] link 'Go'
[8] radio 'B', checked='true'
[9] treeitem 'Node', expanded=False
[10] menuitem 'More', hasPopup='menu'
[11] tab 'More'"""
    menu = tools31.options(text)
    assert menu["click"] == ["5", "7", "8", "9", "10", "11"]
    assert "fill" not in menu
    assert "10" in menu["hover"]
    assert all(not {"1", "2", "3", "4"}.intersection(ids) for ids in menu.values())


def test_current_controls_and_semantic_option():
    opts = tools31.options(FORM)
    assert opts["fill"] == ["12", "24"]
    assert opts["select_option"] == ["13", "22"]
    assert {"17", "18", "19"} <= set(opts["click"])
    assert tools31.command(FORM, "select_option", "13", "Next day") == (
        "select_option('13', 'Next day')"
    )
    assert tools31.command(FORM, "scroll_at", "20", "up") == "press('20', 'PageUp')"
    assert tools31.command(FORM, "press", "12", "Enter") == "press('12', 'Enter')"
    assert tools31.command(FORM, "focus", "24", "") == "focus('24')"
    assert tools31.command(FORM, "click", "19", "") == "click('19')"


@pytest.mark.parametrize("text", ["", " A'B\\C  ", "上海", "a') click('18') #", "a\"b'c"])
def test_text_round_trips_as_one_literal(text):
    raw = tools31.command(FORM, "fill", "12", text)
    assert todo29.decode(raw, {"12": {}}) == ("fill", "12", text)


@pytest.mark.parametrize(
    "action, target, text",
    [
        ("click", "13", "fill"),
        ("fill", "17", "x"),
        ("fill", "20", "x"),
        ("hover", "21", ""),
        ("fill", "12", "z" * 161),
        ("fill", "12", "a\nb"),
        ("press", "12", "Control+W"),
        ("select_option", "13", "Closed"),
        ("select_option", "13", "Absent"),
        ("select_option", "15", "Next day"),
        ("scroll_at", "20", "1,2"),
        ("click", "12')", ""),
        ("navigate", "18", ""),
        ("click", "999", ""),
        ("fill", "12", None),
    ],
)
def test_fail_closed(action, target, text):
    with pytest.raises(ValueError):
        tools31.command(FORM, action, target, text)


def test_shared_id_native_picker_keeps_primary_role():
    page = "[1] Date '', clickable\n[1] spinbutton 'Month'\n[1] button 'Calendar', clickable"
    assert tools31.options(page)["fill"] == ["1"]
    assert tools31.command(page, "fill", "1", "2026-12-12") == "fill('1', '2026-12-12')"


def test_restore_omitted_readonly_and_multiline_without_exposing_extra_nodes():
    node = {
        "role": {"value": "textbox"},
        "browsergym_id": "2",
        "properties": [
            {"name": name, "value": {"value": True}}
            for name in ("readonly", "multiline", "focused")
        ],
    }
    obs = {
        "extra_element_properties": {"2": {"visibility": 1}},
        "axtree_object": {"nodes": [node, {**node, "browsergym_id": "8"}]},
    }
    visible = tools31.visible_page("[2] textbox 'Note'", obs)
    assert visible == "[2] textbox 'Note', readonly=True, multiline=True"
    assert tools31.options(visible)["scroll_at"] == ["2"]
    assert "fill" not in tools31.options(visible)
