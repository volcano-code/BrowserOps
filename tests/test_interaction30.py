from types import SimpleNamespace

import pytest

from evals.miniwob import interaction30 as controls


def node(bid, role, name="", value="", **attrs):
    return {
        "browsergym_id": bid,
        "role": {"value": role},
        "name": {"value": name},
        "value": {"value": value},
        "properties": [{"name": k, "value": {"value": v}} for k, v in attrs.items()],
    }


def form(*nodes):
    return {
        "screenshot": SimpleNamespace(shape=(300, 500, 3)),
        "axtree_object": {"nodes": list(nodes)},
        "extra_element_properties": {
            n["browsergym_id"]: {"visibility": 1, "bbox": [10, 80, 160, 50]} for n in nodes
        },
    }


def choose(obs, goal, history=()):
    proposals = controls.candidates(obs, "[2] textbox ''", goal, history)
    return [cmd for p in proposals for cmd in p["commands"]]


def test_scroll_unlock_fill_verify_and_choose_exact_action():
    goal = 'Scroll to the bottom of the textarea, enter the name "Robin" then press "Cancel"'
    article = node("2", "textbox", value="long agreement", disabled=True, multiline=True)
    name = node("7", "textbox", "Name", disabled=True)
    screen = form(article, name, node("9", "button", "Agree"), node("10", "button", "Cancel"))
    history = choose(screen, goal)
    assert history == ["scroll_at(90, 105, 0, 16000)"]
    assert not choose(screen, goal, history)
    name["properties"] = []
    assert choose(screen, goal, history) == ["fill('7', 'Robin')"]
    name["value"]["value"] = "Robin"
    assert choose(screen, goal, history) == ["click('10')"]


@pytest.mark.parametrize("word,expected", [("last", "end."), ("first", "Start")])
def test_edge_word_preserves_punctuation(word, expected):
    article = node("2", "textbox", value="Start and end.", multiline=True)
    obs = form(article, node("3", "textbox"), node("6", "button", "Submit"))
    goal = f"Find the {word} word in the text area and hit Submit."
    first = choose(obs, goal)
    assert first[0].startswith("scroll_at(")
    assert choose(obs, goal, first) == [f"fill('3', {expected!r})"]


@pytest.mark.parametrize(
    "native,goal,expected",
    [
        ("Date", "Enter 02/29/2024 and hit submit.", "2024-02-29"),
        ("time", "Set the time to 4:25 PM", "16:25"),
        ("spinbutton", "Select 8 with the spinner and hit Submit.", "8"),
        ("slider", "Set the slider value to 3.", "3"),
    ],
)
def test_native_control_uses_current_id(native, goal, expected):
    controls = [node("6", native, valuemin=0, valuemax=10)]
    if native == "Date":
        controls = [node("6", "spinbutton", "Month"), *controls, node("6", "button", "Show picker")]
    assert choose(form(*controls), goal) == [f"fill('6', {expected!r})"]


def test_invalid_date_range_ambiguity_and_hidden_controls_abstain():
    assert not choose(form(node("4", "date")), "Use 02/29/2025.")
    assert not choose(form(node("4", "slider", valuemin=0, valuemax=5)), "Set slider to 6")
    assert not choose(form(node("4", "slider"), node("5", "slider")), "Set slider to 2")
    for props in (
        {"visibility": 0},
        {"bbox": [-100, 0, 10, 10]},
        {"bbox": [float("nan"), 0, 1, 1]},
    ):
        screen = form(node("1", "date"))
        screen["extra_element_properties"]["1"].update(props)
        assert not choose(screen, "Enter 01/02/2025.")
    assert controls.candidates({}, "", "Unrelated text") == []


def test_no_ambiguous_buttons_or_inferred_commit():
    date = node("1", "date", value="2026-06-21")
    button = node("3", "button", "Submit")
    goal = "Enter 06/21/2026 and hit Submit."
    assert choose(form(date, button), goal) == ["click('3')"]
    assert not choose(form(date, button), "Enter 06/21/2026.")
    assert not choose(form(date, button, node("4", "button", "Submit")), goal)
    assert not choose(form(date, button), "Do not submit after setting 06/21/2026.")


def test_use_displayed_numeric_value_and_native_time_instead_of_subcomponents():
    submit = node("3", "button", "Submit")
    spinner = node("1", "spinbutton", value=0, valuetext="42")
    assert choose(form(spinner, submit), "Select 42 with the spinner then hit Submit.") == [
        "click('3')"
    ]
    time = node("1", "InputTime", value="15:10")
    hour = node("1", "spinbutton", "Hours", value=3)
    assert choose(form(time, hour, submit), "Enter 3:10 PM then hit Submit.") == ["click('3')"]
