"""Synthetic observations exercising the hybrid controller independently of any task."""

from __future__ import annotations

import json

import pytest

from evals.miniwob.hybrid32 import Hybrid

REQUEST = "Copy Asset tag from the inventory and check Fragile before saving."
SOURCE = "StaticText 'Asset tag: Kit C-9'\nStaticText 'Old tag: A'\n[2] link 'Open'"
FORM = "[3] textbox 'Asset tag'\n[4] checkbox 'Fragile', checked='false'\n[5] button 'Save'"


def navigate(agent, after=FORM):
    request = agent.prepare(REQUEST, SOURCE)
    assert list(request["options"]) == ["1"]
    command = agent.decide("1")
    agent.observe(command, after, False)


@pytest.mark.parametrize("binding", [True, False])
def test_same_observations_manual_or_bound_text(binding):
    agent = Hybrid(binding=binding)
    navigate(agent)
    req = agent.prepare(REQUEST, FORM)
    assert json.loads(json.dumps(req)) == req
    assert req["memory"]["asset tag"] == {"observed_step": 1, "value": "Kit C-9"}
    options = req["options"]
    assert len(options) == 2 and "Save" not in repr(options)
    assert ("supply text" in options["1"]) == (not binding)
    command = agent.decide("1", "A")
    assert command == ("fill('3', 'Kit C-9')" if binding else "fill('3', 'A')")


def test_recover_from_wrong_value_and_lock_commit_until_confirmed():
    agent = Hybrid()
    navigate(agent)
    agent.prepare(REQUEST, FORM)
    wrong = FORM.replace("tag'", "tag' value='bad'")
    status = agent.observe(agent.decide("1"), wrong, False)
    assert "mismatch" in status
    state = agent.prepare(REQUEST, wrong)
    assert "Save" not in repr(state["options"])
    correct = wrong.replace("bad", "Kit C-9")
    assert "confirmed" in agent.observe(agent.decide("1"), correct, False)
    pending = agent.prepare(REQUEST, correct)
    assert len(pending["options"]) == 1 and "Fragile" in pending["options"]["1"]
    done = correct.replace("false", "true")
    assert "confirmed toggle" in agent.observe(agent.decide("1"), done, False)
    agent.prepare(REQUEST, done)
    assert agent.decide("1") == "click('5')"


def test_conflicting_source_must_not_win_by_recency():
    agent = Hybrid()
    navigate(agent)
    ambiguous = "StaticText 'Asset tag: other'\n[3] textbox 'Asset tag'\n[5] button 'Save'"
    result = agent.prepare(REQUEST, ambiguous)
    assert "asset tag" not in result["memory"]
    assert not result["options"] and "Conflicting" in result["hints"][0]


def test_same_observation_is_not_a_prior_source():
    agent = Hybrid()
    info = agent.prepare(REQUEST, SOURCE + "\n[3] textbox 'Asset tag'")
    assert "supply text" in info["options"]["1"]


def test_do_not_bind_a_field_if_goal_does_not_request_it():
    agent = Hybrid()
    navigate(agent)
    info = agent.prepare("Add a note.", FORM)
    assert "supply text" in info["options"]["1"]
    assert "Kit C-9" not in repr(info["options"])


def test_regenerated_ids_and_focus_do_not_revive_inert_options():
    agent = Hybrid()
    before = "[3] button 'Go'\n[4] button 'Go'"
    after = "[83] button 'Go', focused\n[44] button 'Go'"
    agent.prepare("Go", before)
    assert "unchanged" in agent.observe(agent.decide("1"), after, False)
    options = agent.prepare("Go", after)["options"]
    assert len(options) == 1 and "[44]" in options["1"]


def test_panel_disambiguation_after_expansion():
    agent = Hybrid()
    page = "[2] tab 'More', expanded=True\n[3] tab 'Done', expanded=False\n[4] button 'Done'"
    agent.prepare("Expand the section and click Done.", page)
    assert agent.decide("1") == "click('4')"


def test_replanning_tracks_visited_sections():
    agent = Hybrid()
    goal = 'Find the link "Chapters".'
    page = (
        "[1] tab 'One', expanded=True"
        "\n[2] tab 'Two', expanded=False\n[3] tab 'Three', expanded=False"
    )
    assert len(agent.prepare(goal, page)["options"]) == 2
    next_page = (
        "[8] tab 'One', expanded=False"
        "\n[9] tab 'Two', expanded=True\n[10] tab 'Three', expanded=False"
    )
    agent.observe(agent.decide("1"), next_page, False)
    agent.prepare(goal, next_page)
    assert agent.decide("1") == "click('10')"


@pytest.mark.parametrize(
    ("date", "caption", "choice"),
    [
        ("01/10/2032", "December 2031", "3"),
        ("12/10/2030", "January 2031", "2"),
        ("02/10/2031", "February 2031", "8"),
    ],
)
def test_month_navigation_and_distinct_day(date, caption, choice):
    agent = Hybrid()
    month, year = caption.split()
    page = (
        "[1] textbox 'Date', clickable, readonly=True\n"
        "[2] link 'Prev'\n[3] link 'Next'\n"
        f"StaticText '{month}'\nStaticText '{year}'\n"
        "[7] cell '10', clickable\n[8] link '10'\n[9] button 'Confirm'"
    )
    agent.prepare(f"Pick {date} and confirm.", page)
    assert agent.decide("1") == f"click({choice!r})"


def test_do_not_confirm_when_required_day_is_offscreen():
    page = (
        "[1] textbox 'Date', clickable, readonly=True\nStaticText 'December 2031'\n"
        "[3] link '9'\n[4] button 'Confirm'"
    )
    assert not Hybrid().prepare("Pick 12/10/2031", page)["options"]


def test_prefix_then_visible_suggestion_then_confirmation():
    agent = Hybrid()
    goal = 'Select a word that starts with "Sa" and ends with "nd".'
    start = "[1] textbox 'Search'\n[4] button 'Confirm'"
    agent.prepare(goal, start)
    cmd = agent.decide("1")
    assert cmd == "fill('1', 'Sa')"
    visible = start.replace("Search'", "Search' value='Sa'") + (
        "\n[2] listitem 'Samba'\n[3] listitem ''\nListMarker ''\nimage ''\nStaticText 'Sand'"
    )
    agent.observe(cmd, visible, False)
    agent.prepare(goal, visible)
    cmd = agent.decide("1")
    assert cmd == "click('3')"
    after = start.replace("Search'", "Search' value='Sand'")
    agent.observe(cmd, after, False)
    agent.prepare(goal, after)
    assert agent.decide("1") == "click('4')"


@pytest.mark.parametrize("text", ["", "x\ny", "x" * 161])
def test_untrusted_manual_argument(text):
    agent = Hybrid()
    agent.prepare("Find a city", "[3] textbox 'Search'")
    with pytest.raises(ValueError):
        agent.decide("1", text)


def test_stale_or_forged_command_is_rejected():
    agent = Hybrid()
    req = agent.prepare("Open item", "[1] link 'item', disabled=True\n[2] link 'item'")
    assert len(req["options"]) == 1
    with pytest.raises(ValueError):
        agent.decide("999")
    cmd = agent.decide("1")
    assert cmd == "click('2')"
    with pytest.raises(ValueError):
        agent.observe("click('1')", "", False)
    with pytest.raises(ValueError):
        agent.decide("1")
    assert "error" in agent.observe(cmd, "", True)
    with pytest.raises(ValueError):
        agent.decide("1")


@pytest.mark.parametrize("role", ["listbox", "combobox"])
def test_choose_full_menu_label_and_verify_selected_child(role):
    goal = 'Choose Pacific East from the dropdown, then click "Next".'
    page = (
        f"[4] {role} 'Region' value='Pacific'\nMenuListPopup ''\n"
        "[5] option 'Pacific', selected=True\n"
        "[6] option 'Pacific East', selected=False\n[9] button 'Next'"
    )
    agent = Hybrid()
    agent.prepare(goal, page)
    cmd = agent.decide("1")
    assert cmd == "select_option('4', 'Pacific East')"
    revised = (
        page.replace(" value='Pacific'", "")
        .replace("'Pacific', selected=True", "'Pacific', selected=False")
        .replace("East', selected=False", "East', selected=True")
    )
    assert "confirmed readback" in agent.observe(cmd, revised, False)
    agent.prepare(goal, revised)
    assert agent.decide("1") == "click('9')"


def test_disabled_and_neighbouring_options_do_not_cross_menus():
    page = (
        "[1] combobox 'A'\n[2] option 'bad', disabled=True\n[3] option 'other'\n"
        "[4] combobox 'B'\n[5] option 'valid'"
    )
    agent = Hybrid()
    agent.prepare("Pick a region.", page)
    for value in ["bad", "valid"]:
        with pytest.raises(ValueError):
            agent.decide("1", value)
    assert agent.decide("2", "valid") == "select_option('4', 'valid')"


def test_sender_and_action_labels_do_not_come_from_unrelated_icons():
    goal = "Find the message from Rain and forward it to Anton."
    page = (
        "[1] generic, clickable\nStaticText 'Moss'\n"
        "[2] generic, clickable\nStaticText 'Rain'\n[3] image '', clickable"
    )
    agent = Hybrid()
    options = agent.prepare(goal, page)["options"]
    assert "Moss" in options["1"] and "Rain" in options["2"]
    detail = "[22] generic, clickable\n[23] image ''\nStaticText 'Forward'"
    agent.observe(agent.decide("2"), detail, False)
    assert "Forward" in agent.prepare(goal, detail)["options"]["1"]
    editor = (
        "[50] image '', clickable\nStaticText 'to:'\n[55] textbox ''\n"
        "[56] LabelText ''\nStaticText 'subject:'\n[58] textbox '' value='Old message'"
    )
    agent.observe(agent.decide("1"), editor, False)
    agent.prepare(goal, editor)
    assert agent.decide("1") == "fill('55', 'Anton')"


def test_multiple_destinations_do_not_trigger_automatic_recipient():
    page = "[5] textbox 'Recipient'"
    opts = Hybrid().prepare("Forward the message to Rain and Anton.", page)["options"]
    assert "supply text" in opts["1"]


def test_avoid_prefix_collision_and_confirm_checkbox_readback():
    page = (
        "[4] checkbox 'Read', checked='false'\n"
        "[5] checkbox 'Read later', checked='false'\n[6] button 'Save'"
    )
    agent = Hybrid()
    req = agent.prepare("Check Read later, then save.", page)
    assert len(req["options"]) == 1
    cmd = agent.decide("1")
    assert cmd == "click('5')"
    assert "toggle mismatch" in agent.observe(cmd, page, False)


def test_menu_with_default_can_be_changed_without_an_exact_goal_literal():
    page = (
        "[2] combobox 'Choice' value='North'\n"
        "[3] option 'North', selected=True\n[4] option 'South', selected=False"
    )
    agent = Hybrid()
    req = agent.prepare("Pick the second option.", page)
    assert "supply text" in req["options"]["1"]
    assert agent.decide("1", "South") == "select_option('2', 'South')"


def test_manual_retry_must_change_argument_on_same_screen():
    agent = Hybrid()
    page = "[1] textbox 'Search'"
    agent.prepare("Search", page)
    agent.observe(agent.decide("1", "West"), page, True)
    agent.prepare("Search", page)
    with pytest.raises(ValueError, match="repeated action"):
        agent.decide("1", "West")
    assert agent.decide("1", "East") == "fill('1', 'East')"
