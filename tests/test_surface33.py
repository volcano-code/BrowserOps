import json

import pytest

from evals.miniwob import replay31, surface33

GOAL = "Set the requested code, then save."
START = "[2] textbox 'Code' value='preset', clickable\n[4] button 'Save'"
DONE = START.replace("preset", "target")


def projection() -> dict:
    return dict(size=[200, 200], boxes={}, anchors=dict(labels={}, scroll={}, hint=""), glyphs=[])


def propose(key, text="", effect="change", plan=None):
    return json.dumps(dict(next="advance", option=key, text=text, expect=effect, plan=plan or []))


def present(state, page=START, frame=None, goal=GOAL):
    req = state.prepare(goal, page, frame or projection(), 14)
    assert req
    return json.loads(req.messages[1]["content"])


def key(data, match):
    return next(k for k, v in data["context"]["options"].items() if match in v)


def test_can_revise_prefilled_edit_and_check_readback():
    s = surface33.Surface()
    data = present(s)
    opt = key(data, "prefilled")
    with pytest.raises(ValueError, match="already present"):
        s.decide(propose(opt, "preset", "value"))
    data = present(s)
    assert "already present" in data["rejected"]
    cmd = s.decide(propose(opt, "target", "value", ["save"]))
    assert cmd == "fill('2', 'target')"
    replay31.check_command(cmd, START, "fresh31")
    with pytest.raises(ValueError, match="missing observation"):
        present(s)
    with pytest.raises(ValueError, match="dispatch mismatch"):
        s.observe("click('2')", DONE, False)
    s.observe(cmd, DONE, False)
    data = present(s, DONE)
    assert data["readback"] == dict(expected="value", observed="verified value", replan=False)
    assert data["plan"] == ["save"]
    assert s.decide(propose(key(data, "Save"), effect="finish")) == "click('4')"


def test_unverified_write_blocks_commit_until_corrected():
    s = surface33.Surface()
    data = present(s)
    cmd = s.decide(propose(key(data, "prefilled"), "target", "value"))
    s.observe(cmd, START, False)
    data = present(s)
    assert data["readback"]["replan"]
    assert "Save" not in str(data["context"]["options"])
    with pytest.raises(ValueError, match="repeated action"):
        s.decide(propose(key(data, "prefilled"), "target", "value"))
    cmd = s.decide(propose(key(data, "focus"), effect="focus"))
    after = START.replace(", clickable", ", clickable, focused")
    s.observe(cmd, after, False)
    data = present(s, after)
    assert data["readback"]["observed"] == "focused"
    cmd = s.decide(propose(key(data, "prefilled"), "target", "value"))
    s.observe(cmd, DONE, False)
    assert key(present(s, DONE), "Save")


def test_never_override_bound_or_protected_fields():
    s = surface33.Surface()
    page = (
        START
        + "\n[7] textbox 'Other' value='skip', readonly=True"
        + "\n[9] textbox 'Bad' value='skip', disabled=True"
    )
    assert "skip" not in str(present(s, page)["context"]["options"])
    form = present(s, START, goal='Enter "signed".')["context"]["options"]
    assert "signed" in str(form) and "prefilled" not in str(form)
    protected = present(s, START, goal="Do not change the code. Save.")
    assert "prefilled" not in str(protected["context"]["options"])


def test_stalled_click_replans_with_new_affordance_despite_remount():
    s = surface33.Surface()
    page = "[7] button 'Details'"
    data = present(s, page)
    cmd = s.decide(propose(key(data, "click")))
    again = "[42] button 'Details', focused"
    s.observe(cmd, again, False)
    data = present(s, again)
    assert data["readback"]["replan"]
    assert "click [" not in str(data["context"]["options"])
    assert s.decide(propose(key(data, "hover"))) == "hover('42')"


def test_cycle_detection_with_an_alternative():
    s = surface33.Surface()
    a = "[1] link 'Open'\n[2] link 'Other'"
    b = "[2] link 'Back'"
    cmd = s.decide(propose(key(present(s, a), "Open")))
    s.observe(cmd, b, False)
    cmd = s.decide(propose(key(present(s, b), "Back")))
    s.observe(cmd, a, False)
    data = present(s, a)
    assert data["readback"]["cycle"] and data["readback"]["replan"]
    assert "Open" not in str(data["context"]["options"])


def test_keep_rendered_labels_and_recheck_viewport():
    s = surface33.Surface()
    frame = projection()
    frame["glyphs"] = [["target", 33, 45]]
    frame["anchors"]["labels"] = {"4": "row Q"}
    data = present(s, frame=frame)
    assert key(data, "row Q")
    cmd = s.decide(propose(key(data, "rendered"), effect="viewport"))
    assert cmd == "mouse_click(33, 45)"
    s.observe(cmd, START, False)
    data = present(s, frame=frame)
    assert data["readback"]["observed"] == "unchanged viewport"
    assert "rendered" not in str(data["context"]["options"])


@pytest.mark.parametrize(
    "change",
    [
        dict(plan="fake"),
        dict(plan=["a"] * 4),
        dict(next=""),
        dict(expect="unknown"),
        dict(option="99"),
        dict(text="x\n"),
        dict(option="click('2')"),
        dict(extra="free"),
    ],
)
def test_reject_bad_decisions_without_dispatch(change):
    s = surface33.Surface()
    data = present(s)
    value = json.loads(propose(key(data, "Save")))
    value.update(change)
    with pytest.raises(ValueError):
        s.decide(json.dumps(value))
    assert not s.pending and not s.tools.pending
