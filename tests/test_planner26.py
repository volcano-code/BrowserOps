"""Pin the planner's behaviour independently of browser versions and model quality."""

import json

import pytest

from browserops_agent import gateway
from evals.miniwob import panels26, policy, replay
from evals.miniwob import planner26 as p

FORM = "[1] textbox ''\n[2] button 'Submit'"
FILLED = "[1] textbox '' value='A'\n[2] button 'Submit'"
FILL = {"action": "fill", "target": "1", "text": "A"}
CLICK = {"action": "click", "target": "2", "text": ""}


def test_frozen_transfer_and_ablation():
    panels = panels26.PANELS
    old = {c["task"] for c in panels["regression"] + panels["smoke"]}
    new = {c["task"] for c in panels["transfer"]}
    assert len(new) == 12 and new.isdisjoint(old)
    assert len({(c["task"], c["seed"]) for c in panels["transfer"]}) == 36
    assert len(panels["ablation"]) == 40
    assert panels["ablation"] == panels["regression"][:40]


class Site:
    def __init__(self, pages, error):
        self.pages = pages
        self.commands = []
        self.error = error

    def observation(self):
        return {
            "axtree_object": self.pages[len(self.commands)],
            "goal": "Enter A then submit",
            "extra_element_properties": {},
            "last_action_error": self.error,
            "reward": "never_in_prompt",
        }

    def reset(self, seed):
        assert seed == 109876
        return self.observation(), {"reference": "never_in_prompt"}

    def step(self, command):
        self.commands.append(command)
        done = len(self.commands) == len(self.pages)
        return (
            {"last_action_error": ""} if done else self.observation(),
            int(done),
            done,
            False,
            {"task_info": {"RAW_REWARD_GLOBAL": int(done), "label": "never_in_prompt"}},
        )


def drive(monkeypatch, replies, pages=(FORM, FILLED), strategy="full", error=False):
    env = Site(pages, error)
    requests = []

    async def complete(self, request):
        assert "never_in_prompt" not in str(request) and "109876" not in str(request)
        requests.append(request)
        answer = replies[len(requests) - 1]
        if isinstance(answer, Exception):
            raise answer
        return gateway.ModelReply(json.dumps({"plan": answer}), "test", gateway.ModelUsage(10, 5))

    monkeypatch.setattr(gateway.OpenAICompatibleGateway, "complete", complete)
    row = p.interact(env, 109876, "test", lambda tree, **kwargs: tree, strategy)
    replay.checked_steps(row, strategy)
    return row, env.commands, requests


def test_queued_actions_read_back_and_stop_on_terminal(monkeypatch):
    row, commands, requests = drive(monkeypatch, [[FILL, CLICK, CLICK]])
    assert row["outcome"] == "success"
    assert commands == ["fill('1', 'A')", "click('2')"]
    first, second = row["steps"]
    assert first["verify"] == "value_confirmed" and not second["model_call"]
    assert second["plan_index"] == 1 and second["input_tokens"] == 0
    assert len(requests) == 1


@pytest.mark.parametrize("error,reason", [(False, "value_mismatch"), (True, "action_error")])
def test_replan_discards_submit_after_failed_fill(monkeypatch, error, reason):
    row, commands, requests = drive(
        monkeypatch, [[FILL, CLICK], [FILL]], (FORM, FORM + ", focused"), error=error
    )
    assert commands == ["fill('1', 'A')"] * 2
    assert row["steps"][1]["replan"] == reason
    assert reason in requests[1].messages[1]["content"]


def test_stale_target_is_not_reused_even_in_ablation(monkeypatch):
    changed = FILLED.replace("Submit", "Cancel") + "\n[3] button 'Submit'"
    row, cmds, _ = drive(
        monkeypatch, [[FILL, CLICK], [CLICK | {"target": "3"}]], (FORM, changed), "no_verify"
    )
    assert row["steps"][1]["verify"] == "stale_target"
    assert cmds == ["fill('1', 'A')", "click('3')"]


def test_new_layout_cancels_dependent_steps(monkeypatch):
    row, cmds, _ = drive(
        monkeypatch, [[CLICK, CLICK], [CLICK | {"target": "4"}]], (FORM, "[4] button 'Next'")
    )
    assert cmds == ["click('2')", "click('4')"]
    assert row["steps"][1]["replan"] == "layout_changed"


def test_ablate_plan(monkeypatch):
    row, cmds, requests = drive(monkeypatch, [[FILL, CLICK], [FILL], [CLICK]], strategy="no_plan")
    assert len(cmds) == 2 and len(requests) == 3
    assert row["steps"][0]["error"] == "invalid_plan"
    assert all(json.loads(r.messages[1]["content"])["maximum_actions"] == 1 for r in requests)


def test_ablate_replan(monkeypatch):
    row, cmds, _ = drive(monkeypatch, [[FILL, CLICK]], (FORM, FORM), "no_replan")
    assert row["outcome"] == "plan_exhausted"
    assert len(cmds) == 1


def test_ablate_verification(monkeypatch):
    row, cmds, _ = drive(monkeypatch, [[FILL, CLICK]], (FORM, FORM), "no_verify")
    assert row["steps"][0]["verify"] == "dispatched"
    assert cmds[-1] == "click('2')"


def test_loop_prevention_and_ablation(monkeypatch):
    row, cmds, _ = drive(monkeypatch, [[CLICK]] * 3, (FORM,) * 4)
    assert len(cmds) == 1 and row["steps"][1]["loop"] == "no_progress"
    assert row["steps"][2]["replan"] == "loop"
    assert row["outcome"] == "loop_stop" and row["reward"] == 0
    row, cmds, _ = drive(monkeypatch, [[CLICK]] * 6, (FORM,) * 7, "no_loop")
    assert len(cmds) == 6 and row["outcome"] == "step_limit"


def test_cycle_signals_state_and_order():
    a, b, c = p.Attempt("a", "X"), p.Attempt("b", "Y"), p.Attempt("c", "Z")
    assert p.cycle("a", "X", [a, b]) == "alternating"
    assert p.cycle("a", "X", [a, b, c]) == "state_revisited"
    assert p.cycle("d", "Y", [a, b, p.Attempt("c", "X")]) == "alternating"
    assert p.cycle("b", "X", [a]) is None
    assert p.cycle("c", "X", [a, p.Attempt("b", "X")]) == "repeated"


def test_no_dispatch_on_invalid_plans_or_gateway_failure(monkeypatch):
    row, commands, _ = drive(monkeypatch, [[FILL, CLICK | {"target": "99"}]] * 2)
    assert not commands and row["outcome"] == "invalid_plan"
    row, commands, _ = drive(monkeypatch, [gateway.GatewayError("timeout")])
    assert not commands and row["outcome"] == "gateway_timeout"
    assert row["steps"][0]["input_tokens"] is None


def test_input_labels_and_role_constraints():
    page = "[2] button 'Okay'\n[3] button 'okay'"
    action = policy.Action.model_validate(CLICK)
    assert p.precondition(action, "button 'Okay'", 'Click "okay".', page)
    assert not p.precondition(action, "button 'Okay'", 'Click "Okay".', page)
    assert p.precondition(
        action.model_copy(update={"action": "select_option"}), "radio 'x'", "select x", page
    )
    assert p.precondition(
        policy.Action.model_validate(FILL),
        "textbox ''",
        "Copy and paste",
        "[1] textbox ''\n[2] textbox '' value='A '",
    )
    assert p.value("textbox '' value=\"a'b \", focused") == "a'b "
    assert p.contextualize("[1] row ''\n[2] cell 'a'\n[3] cell 'b'").endswith("| 'a' | 'b'")


@pytest.mark.parametrize(
    "before,after,result",
    [
        ("checkbox checked='false'", "checkbox checked='true'", "toggled"),
        ("radio checked='false'", "radio checked='false'", "toggle_mismatch"),
        ("button 'A'", "button 'B'", "page_changed"),
    ],
)
def test_observed_effect(before, after, result):
    assert (
        p.check(policy.Action.model_validate(CLICK), "[2] " + before, "[2] " + after, False)
        == result
    )


def test_discard_queue_preserves_same_first_plan_and_checks_effects(monkeypatch):
    kept, a, left = drive(monkeypatch, [[FILL, CLICK]])
    discarded, b, right = drive(monkeypatch, [[FILL, CLICK], [CLICK]], strategy="no_queue")
    assert left[0] == right[0] and len(left) == 1 and len(right) == 2
    assert a == b
    assert kept["steps"][0]["verify"] == discarded["steps"][0]["verify"] == "value_confirmed"
    assert discarded["steps"][1]["plan_index"] == 0
    assert discarded["steps"][1]["model_call"]
    assert discarded["steps"][1]["replan"] == "continue"


def test_reject_duplicate_filled_input_and_allow_revised_value(monkeypatch):
    repair = FILL | {"text": "B"}
    row, commands, _ = drive(monkeypatch, [[FILL], [repair]], (FILLED,))
    assert row["steps"][0]["verify"] == "input already confirmed"
    assert row["steps"][1]["replan"] == "precondition"
    assert commands == ["fill('1', 'B')"]
