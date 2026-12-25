import pytest

from evals.miniwob import sequence29 as s
from evals.miniwob.actions29 import Action

PAGE = """[34] checkbox 'Draft', clickable, checked='false'
[75] label 'Draft', clickable
[23] link 'Open', clickable
[9] textbox 'Title', clickable, focused"""
ACTIVE = PAGE.replace("checked='false'", "checked='true'")


def test_isolate_future_edits_from_current_batch():
    stages = s.instructions(
        'Add "one", "two". Press Enter after each. Edit "a. then b", then visit Open.'
    )
    assert [r.entry for r in stages] == ["one", "two", "", ""]
    assert [r.text for r in stages[2:]] == ['Edit "a. then b"', "visit Open"]
    assert "two" not in stages[0].text


@pytest.mark.parametrize(
    "text,expected",
    [
        ('Mark "Draft" as complete', {"click": ["34"]}),
        ("Visit Open", {"click": ["23"]}),
        ('Double-click "Draft"', {"dblclick": ["75"]}),
        ("Press Escape", {"press": ["9"]}),
        ('Replace title with "x"', {"fill": ["9"]}),
    ],
)
def test_distinct_role_scopes(text, expected):
    assert s.eligible(s.Intent(text), PAGE) == expected


def test_toggle_only_after_visible_change():
    stage = s.Intent('Mark "Draft"')
    a = Action(action="click", target="34", text="")
    assert not s.validate(stage, a, PAGE)
    assert not s.effect(stage, a, PAGE, PAGE)
    assert s.effect(stage, a, PAGE, ACTIVE) == "toggled"
    assert s.validate(stage, a, ACTIVE)
    assert s.validate(s.Intent('Mark "other"'), a, PAGE)


def test_batch_commit_needs_exact_value_and_new_visible_label():
    goal = s.Intent("add", "text")
    press = Action(action="press", target="9", text="Enter")
    filled = PAGE.replace("'Title',", "'Title' value='text',")
    assert s.validate(goal, press, PAGE)
    assert not s.validate(goal, press, filled)
    assert s.eligible(goal, filled) == {"press": ["9"]}
    assert not s.effect(goal, press, filled, PAGE)
    after = PAGE + "\n[1] label 'text', clickable"
    assert s.effect(goal, press, filled, after) == "inserted"
    assert not s.eligible(goal, PAGE + "\n[12] textbox 'Other'")
