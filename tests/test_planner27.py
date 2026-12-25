"""Synthetic pages and recorded decisions only. No browser or model is needed."""

import json

import pytest

from browserops_agent import gateway
from evals.miniwob import panels26, policy, replay
from evals.miniwob import planner27 as p

EMPTY = "[1] textbox '', clickable\n[2] button 'Submit', clickable"
FILLED = EMPTY.replace("'',", "'' value='Ada',")
FILL = {"action": "fill", "target": "1", "text": "Ada"}
SUBMIT = {"action": "click", "target": "2", "text": ""}
GOAL = 'Enter "Ada" and press Submit.'


def test_reserved_panels():
    panels = panels26.PANELS
    assert panels["regression27"] == panels["regression"][:40] + panels["transfer"]
    used = {c["task"] for panel in ("smoke", "regression", "transfer") for c in panels[panel]}
    fresh = panels["fresh27"]
    assert len({case["task"] for case in fresh}) == 12
    assert not {case["task"] for case in fresh} & used
    assert len({(r["task"], r["seed"]) for r in fresh}) == 36


class Site:
    def __init__(self, goal, pages, errors):
        self.goal = goal
        self.pages = pages
        self.errors = errors
        self.commands = []

    def observe(self):
        return {
            "goal": self.goal,
            "axtree_object": self.pages[len(self.commands)],
            "extra_element_properties": {},
            "last_action_error": len(self.commands) in self.errors,
            "internal": "should_not_appear",
        }

    def reset(self, seed):
        assert seed == 73919
        return self.observe(), {}

    def step(self, command):
        self.commands.append(command)
        end = len(self.commands) == len(self.pages)
        return (
            {"last_action_error": False} if end else self.observe(),
            int(end),
            end,
            False,
            {"task_info": {"RAW_REWARD_GLOBAL": int(end), "answer": "should_not_appear"}},
        )


def drive(monkeypatch, plans, pages=(EMPTY, FILLED), goal=GOAL, errors=()):
    env = Site(goal, pages, errors)
    requests = []

    async def complete(self, req):
        assert "should_not_appear" not in str(req) and "73919" not in str(req)
        requests.append(req)
        plan = plans[len(requests) - 1]
        if isinstance(plan, Exception):
            raise plan
        return gateway.ModelReply(json.dumps({"plan": plan}), "offline", gateway.ModelUsage(11, 6))

    monkeypatch.setattr(gateway.OpenAICompatibleGateway, "complete", complete)
    row = p.interact(env, 73919, "offline", lambda tree, **kw: tree)
    replay.checked_steps(row, "adaptive")
    return row, env.commands, requests


def test_ambiguous_effect_keeps_distinct_queued_action(monkeypatch):
    page = "[1] generic, clickable\nStaticText 'Red'\n[2] button 'Submit'"
    row, commands, requests = drive(
        monkeypatch, [[SUBMIT | {"target": "1"}, SUBMIT]], (page, page), "Choose a card and submit"
    )
    assert len(requests) == 1 and commands == ["click('1')", "click('2')"]
    assert row["steps"][0]["verify"] == "effect_unknown"
    assert row["steps"][1]["semantic"] == "unknown"


def test_positive_readback_can_skip_and_resume_only_verified_prefix(monkeypatch):
    row, commands, _ = drive(monkeypatch, [[FILL, FILL, SUBMIT]], goal="Provide a name then submit")
    assert commands == ["fill('1', 'Ada')", "click('2')"]
    first, skip, last = row["steps"]
    assert skip["skipped"] and "command" not in skip
    for bad in (
        skip | {"page": EMPTY},
        skip | {"command": "click('2')"},
        skip | {"verify": "other"},
        skip | {"model_call": True},
        skip | {"plan_index": 0},
        skip | {"skipped": False},
    ):
        with pytest.raises(ValueError):
            replay.checked_steps({"steps": [first, bad, last]}, "adaptive")
    with pytest.raises(ValueError):
        replay.checked_steps(row, "full")
    with pytest.raises(ValueError):
        replay.checked_steps({"steps": [first, skip, last | {"page": EMPTY}]}, "adaptive")


@pytest.mark.parametrize(
    "bad,reason", [(FILL | {"text": "ada"}, "wrong_value"), (SUBMIT, "unfinished_fields")]
)
def test_repair_uses_original_reply_not_a_fabricated_fill(monkeypatch, bad, reason):
    row, cmd, requests = drive(monkeypatch, [[bad], [FILL], [SUBMIT]])
    first, second, third = row["steps"]
    assert first["verify"] == reason and not first.get("command")
    assert second["replan"] == "precondition" and third["semantic"] == "observed_match"
    assert reason in requests[1].messages[1]["content"]
    assert cmd == ["fill('1', 'Ada')", "click('2')"]
    schema = requests[1].response_schema["properties"]["plan"]
    assert schema["maxItems"] == 1 and schema["items"]["anyOf"][0]["properties"]["text"][
        "enum"
    ] == ["Ada"]


@pytest.mark.parametrize("errors,expected", [((), "value_mismatch"), ((1,), "action_error")])
def test_failed_write_invalidates_submit(monkeypatch, errors, expected):
    row, cmd, _ = drive(
        monkeypatch,
        [[FILL, SUBMIT], [FILL, SUBMIT]],
        (EMPTY, EMPTY.replace("clickable", "focused"), FILLED),
        errors=errors,
    )
    assert cmd == ["fill('1', 'Ada')"] * 2 + ["click('2')"]
    assert row["steps"][1]["replan"] == expected


@pytest.mark.parametrize(
    "changed",
    [
        FILLED.replace("Submit", "Cancel") + "\n[3] button 'Submit'",
        FILLED.replace("Submit", "Cancel"),
    ],
)
def test_layout_change_cancels_queue(monkeypatch, changed):
    next_step = SUBMIT | {"target": "3"} if "[3]" in changed else SUBMIT
    row, cmd, _ = drive(monkeypatch, [[FILL, SUBMIT], [next_step]], (EMPTY, changed))
    assert row["steps"][1]["replan"] == "layout_changed"
    assert row["steps"][1]["model_call"] and len(cmd) == 2


def test_same_ids_different_label_triggers_replan(monkeypatch):
    row, _, _ = drive(
        monkeypatch,
        [[FILL, SUBMIT], [SUBMIT]],
        ("StaticText 'Name'\n" + EMPTY, "StaticText 'City'\n" + FILLED),
    )
    assert row["steps"][1]["replan"] == "layout_changed"


def test_loop_is_still_bounded(monkeypatch):
    page = "[1] button 'Next'\n[2] button 'Done'"
    row, cmd, _ = drive(monkeypatch, [[SUBMIT]] * 3, (page, page), "Continue")
    assert cmd == ["click('2')"] and row["outcome"] == "loop_stop"


def test_guard_budget_counts_state_and_action_not_reason():
    history = p.History()
    assert not history.reject({"page": "A"}, "precondition", "bad", "x")
    assert not history.reject({"page": "A"}, "precondition", "bad", "y")
    assert not history.reject({"page": "B"}, "precondition", "bad", "x")
    assert history.reject({"page": "A"}, "precondition", "bad", "x")


def test_copy_uses_initial_ordinal_and_exact_value():
    page = "[7] textbox '' value='One'\n[8] textbox '' value='Two  '\n" + EMPTY
    goal = "Copy from the 2nd text area and paste into the input"
    facts = p.infer(goal, page)
    assert facts.values == {"1": "Two  "} and facts.sources == {"7", "8"}
    assert p.actions(goal, page, facts) == {"fill": ["1"], "click": ["2"]}
    assert (
        p.conflict(policy.Action.model_validate(FILL | {"target": "7"}), facts, p.snapshot(page))
        == "source_is_read_only"
    )
    assert not p.infer("Copy and paste", page).values


def test_read_table_two_directions_and_conflict():
    table = "[4] row ''\n[5] cell 'Team'\n[6] cell 'Blue'\n"
    for page in (
        table + "StaticText 'Team:'\n" + EMPTY,
        table + EMPTY.replace("\n", "\nStaticText 'Team:'\n"),
    ):
        assert p.infer("Fill each label", page).values == {"1": "Blue"}
    assert p.pairs(table + table) == {}
    assert p.adjacent("StaticText 'A'\n[1] textbox ''\nStaticText 'B'", ["1"]) == {}


def test_click_choice_and_combobox():
    box = (
        "[4] checkbox 'Red', clickable, checked='false'\n"
        "[5] checkbox 'Blue', checked='false'\n[2] button 'Submit'"
    )
    goal = "Select Red and click Submit."
    facts = p.infer(goal, box)
    assert p.actions(goal, box, facts) == {"click": ["4", "2"]}
    assert not p.infer("Select warm colors and click Submit.", box).checked
    assert p.conflict(
        policy.Action.model_validate(SUBMIT | {"target": "5"}), facts, p.snapshot(box)
    )
    menu = "[7] combobox ''\n[8] option 'Red'\n[9] button 'Submit'"
    assert p.actions(goal, menu, p.infer(goal, menu)) == {"select_option": ["7"], "click": ["9"]}


def test_quoted_label_does_not_block_an_intermediate_control():
    page = "[1] button 'More'\n[2] button 'OK'"
    assert p.infer('Click the "OK" button.', page).direct == {"2"}
    assert not p.infer('Click More and then "OK".', page).direct
    assert p.label(p.snapshot("[9] listitem '', clickable\nStaticText 'Alex'")["9"]) == "Alex"


@pytest.mark.parametrize(
    "bad", [FILL | {"target": "2"}, FILL | {"target": "99"}, SUBMIT | {"text": "x"}]
)
def test_reject_out_of_schema(monkeypatch, bad):
    row, cmd, _ = drive(monkeypatch, [[bad], [bad]])
    assert not cmd and row["outcome"] == "invalid_plan"


def test_gateway_failure(monkeypatch):
    row, cmd, _ = drive(monkeypatch, [gateway.GatewayError("timeout")])
    assert (
        not cmd and row["outcome"] == "gateway_timeout" and row["steps"][0]["input_tokens"] is None
    )


def test_unsupported_transform_is_not_a_hard_constraint():
    assert not p.infer('Type "abc" twice.', EMPTY).values
    assert p.infer(
        'Type "ABC" in all lower case letters in the text input and press Submit.', EMPTY
    ).values == {"1": "abc"}


def test_trimmed_source_echo_does_not_cancel_correct_queue(monkeypatch):
    before = "[1] textbox ''\n[3] textbox '' value='Ada '\nStaticText 'Ada'\n[2] button 'Submit'"
    after = before.replace(
        "[1] textbox ''", "[1] textbox '' value='Ada ', focused\nStaticText 'Ada'"
    )
    row, commands, requests = drive(
        monkeypatch,
        [[FILL | {"text": "Ada "}, SUBMIT]],
        (before, after),
        "Copy the textarea and paste it in the textbox.",
    )
    assert commands == ["fill('1', 'Ada ')", "click('2')"]
    assert len(requests) == 1 and row["steps"][1]["semantic"] == "observed_match"
    assert p.adjacent("[1] textbox '' value='X'\nStaticText 'X'\nStaticText 'Team'", ["1"]) == {
        "1": "Team"
    }


def test_only_local_echo_is_ignored():
    page = "StaticText 'A'\n[4] textbox ''\n[5] textbox '' value='A'\nStaticText 'A'"
    assert p.adjacent(page, ["4", "5"]) == {"4": "A"}


def test_skipped_same_value_offers_other_controls_for_one_turn(monkeypatch):
    row, cmd, requests = drive(
        monkeypatch, [[FILL], [FILL], [SUBMIT]], goal="Type a name and submit"
    )
    assert cmd == ["fill('1', 'Ada')", "click('2')"]
    assert row["steps"][-1]["replan"] == "redundant_proposal"
    assert json.loads(requests[-1].messages[1]["content"])["allowed_targets"] == {"click": ["2"]}
    assert p.alternatives({"fill": ["1"]}, "1") == {"fill": ["1"]}


def test_fragments_only_constrain_verbatim_requests():
    page = "StaticText 'B'\nStaticText 'e'\n" + EMPTY
    assert p.infer("Type the text below into the text field and press Submit.", page).values == {
        "1": "Be"
    }
    assert not p.infer("Reverse the text below.", page).values


def test_row_headers_bind_fields_in_any_order():
    rows = "[7] table ''\n[9] row ''\n[11] rowheader 'Unit'\n[15] cell ''\n[19] textbox ''\n"
    other = "[8] row ''\n[10] rowheader 'Size'\n[12] cell ''\n[17] textbox ''"
    assert p.field_labels(rows + other, ["19", "17"]) == {"19": "Unit", "17": "Size"}
    assert p.field_labels(rows + "[21] textbox ''", ["19", "21"]) == {}


def test_ordinal_and_unknown_orders():
    page = "[9] textbox ''\n[2] textbox ''"
    assert p.actions("Focus the 2nd field", page, p.Evidence()) == {"focus": ["2"]}
    assert p.actions("Focus the 3rd field", page, p.Evidence()) == {"focus": ["9", "2"]}


def test_exploration_uses_observed_expansion_and_exact_destination(monkeypatch):
    goal = 'Find and click the link "North".'
    tabs = "[1] tab 'A', expanded=False\n[2] tab 'B', expanded=False"
    a = tabs.replace("'A', expanded=False", "'A', expanded=True") + "\n[3] link 'West'"
    b = (
        tabs.replace("'B', expanded=False", "'B', expanded=True")
        + "\n[4] generic, clickable\nStaticText 'North'"
    )
    row, commands, _ = drive(
        monkeypatch, [[SUBMIT | {"target": k}] for k in ("1", "2", "4")], (tabs, a, b), goal
    )
    assert commands == ["click('1')", "click('2')", "click('4')"]
    assert [s["search_candidates"] for s in row["steps"]] == [["1", "2"], ["2"], ["4"]]
    assert p.narrow_search(goal, tabs, {("2", "B")}) == {"1"}
    assert not p.narrow_search('Do not find the link "North".', tabs, set())


def test_followup_does_not_reuse_templates_across_strata():
    panels = panels26.PANELS
    old = {
        case["task"] for k in ("regression", "smoke", "transfer", "fresh27") for case in panels[k]
    }
    assert len(panels["adapt27"]) == 36
    for group in ("diagnostic", "holdout"):
        tasks = {c["task"] for c in panels["adapt27"] if c["group"] == group}
        assert len(tasks) == 6 and (
            tasks <= old if group == "diagnostic" else tasks.isdisjoint(old)
        )
