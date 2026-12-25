import json

import pytest

from evals.miniwob import agent30 as a
from evals.miniwob import binding30, panels30, replay30, run30


def decide(index, value=""):
    return json.dumps({"choice": str(index), "text": value})


def test_preserve_source_and_block_conflicting_visible_values():
    ledger = a.Ledger(True)
    ledger.observe("StaticText 'Label: North Wing'\nStaticText 'Code: A5'", 1)
    ledger.observe("StaticText 'Code: A5'", 2)
    assert ledger.read()["code"] == dict(value="A5", observed_step=1)
    ledger.observe("StaticText 'Label: South Wing'", 3)
    ledger.observe("StaticText 'Label: North Wing'", 4)
    assert ledger.conflicts == {"label"} and "label" not in ledger.read()


def test_stateless_preserves_no_transfer_evidence():
    ledger = a.Ledger(False)
    ledger.observe("StaticText 'Label: Pine Road'", 1)
    assert not ledger.read()


def test_original_rejects_retyping_a_field_label():
    ledger = a.Ledger(True)
    ledger.observe("StaticText 'Check point: A B'", 1)
    opts = a.controls("[3] textbox 'Check point'", "Remember Check point.", ledger, [])
    assert a.commands(decide(1, "A B"), {"1": opts[0]}) == ["fill('3', 'A B')"]
    with pytest.raises(ValueError):
        a.commands(decide(1, "Check point"), {"1": opts[0]})


def test_bound_destination_reuses_only_named_evidence():
    state = binding30.BindingState(a.Ledger(True))
    state.memory.observe("StaticText 'Check point: A B'\nStaticText 'Comment: extra'", 1)
    state.executed.append("click('2')")
    options = state.choices(
        {}, "[3] textbox 'Check point'\n[8] textbox 'Comment'", "Copy Check point", "frame", 13
    )
    assert a.commands(decide(1), options) == ["fill('3', 'A B')"]
    assert options["1"]["evidence"]["source_step"] == 1
    assert not options["2"]["commands"]
    with pytest.raises(ValueError):
        a.commands(decide(1, "other"), options)


def test_choices_can_abstain_but_never_take_coordinates_from_model():
    choices = {"1": a.option("Drag", "mouse_drag_and_drop(3, 7, 31, 16)")}
    assert a.commands(decide("stop"), choices) == []
    assert a.commands(decide(1), choices) == choices["1"]["commands"]
    for proposal in (decide("1", "900,50"), decide(2), decide("stop", "x")):
        with pytest.raises(ValueError):
            a.commands(proposal, choices)


def test_unambiguous_navigation_and_checked_boxes():
    controls = "[6] link 'Open'\n[2] button 'Delete Open'\n[7] link 'Archived'"
    assert [x["commands"] for x in a.controls(controls, "Visit Open", a.Ledger(True), [])] == [
        ["click('6')"]
    ]
    before = "[4] checkbox 'Email', checked='false'\n[9] button 'Submit'"
    actual = a.controls(before, "Check Email. Submit.", a.Ledger(True), [])
    assert actual[0]["commands"] == ["click('4')"]
    after = before.replace("false", "true")
    assert [x["commands"] for x in a.controls(after, "Check Email.", a.Ledger(True), [])] == [
        ["click('9')"]
    ]


def test_count_each_requested_control_then_confirm():
    page = """[5] image 'blue'
[7] generic, clickable
StaticText '+'
[9] image 'yellow'
[11] generic, clickable
StaticText '+'
[12] button 'Submit'"""
    goal = "Add 1 item with blue"
    assert a.quantity(goal, page, [])[0]["commands"] == ["click('7')"]
    assert a.quantity(goal, page, ["click('7')"])[0]["commands"] == ["click('12')"]


def test_changed_code_cannot_be_whitelisted():
    files = run30.sources("fresh30", "agent30")
    assert replay30.same_sources(files, files)
    assert not replay30.same_sources({**files, "agent30.py": "0" * 64}, files)
    assert not replay30.same_sources({**files, "run30.py": "0" * 64}, files)


def test_holdout_disjoint_and_limits():
    from evals.miniwob import hold30

    history = {x["task"] for x in panels30.cases("history30")}
    fresh = {x["task"] for x in panels30.cases("fresh30")}
    new = {x["task"] for x in hold30.cases("hold30")}
    assert (len(history), len(fresh), len(new)) == (11, 12, 4)
    assert len(history | fresh | new) == 27 and panels30.LIMIT == 14
