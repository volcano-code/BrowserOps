"""Independent reference actions against real offline pages, with no model or benchmark data."""

from contextlib import closing

import pytest

from evals.miniwob import layout33 as layout
from evals.miniwob import run30, uirun33


def test_cases_and_hidden_reference():
    assert len({c["task"] for c in layout.CASES}) == 4
    assert {c["seed"] for c in layout.CASES} == {3301}
    for case in layout.CASES:
        spec = layout.scenario(case["task"], case["seed"])
        assert spec == layout.scenario(case["task"], case["seed"])
        assert spec.recovery == (case["group"] == "recovery")
        assert case["task"] not in spec.goal
        # Each form expects at least one new value not present in any page.
        assert any(
            value in spec.goal and value not in repr(spec.pages) for value in spec.expected.values()
        )
        assert all("http://" not in body and "https://" not in body for body in spec.pages.values())
    with pytest.raises(ValueError):
        layout.scenario("unknown", 0)


def reference(task, spec):
    if task == "studio-seating":
        return [f"fill('17', {spec.expected['Afternoon seats']!r})"]
    if task == "press-proof":
        return [
            f"select_option('23', {spec.expected['Binding']!r})",
            f"fill('26', {spec.expected['Footer']!r})",
        ]
    if task == "garden-label":
        return [f"fill('30', {spec.expected['Plant label']!r})"] * 2
    link = spec.route.split("-")[1]
    return [f"click({link!r})", *[f"fill('43', {spec.expected['Crate tag']!r})"] * 2, "click('45')"]


@pytest.mark.parametrize("case", layout.CASES, ids=[c["task"] for c in layout.CASES])
def test_real_chromium_receipt_and_editor_refresh(case, tmp_path):
    with closing(layout.Layout(case["task"])) as site:
        start, _ = site.reset(seed=case["seed"])
        frame = run30.frame(start, layout.flatten, tmp_path)
        assert frame["page"] and frame["image"]
        assert not site.posts and not site.lost
        assert "expected" not in start and "posts" not in start
        actions = reference(case["task"], site.spec)
        steps = []
        for command in actions:
            obs, reward, done, truncated, info = site.step(command)
            assert not obs["last_action_error"] and not done and not truncated
            assert reward == info["task_info"]["RAW_REWARD_GLOBAL"] == 0
            steps.append(layout.flatten(obs["axtree_object"]))
        if site.spec.recovery:
            first = next(i for i, c in enumerate(actions) if c.startswith("fill("))
            assert "edit was lost" in steps[first]
            assert steps[first] != steps[first + 1]
        obs, reward, done, truncated, info = site.step("click('81')")
        assert done and not truncated and site.success()
        assert reward == info["task_info"]["RAW_REWARD_GLOBAL"] == 1
        assert site.lost == site.spec.recovery
        assert len(site.posts) == 1
        with pytest.raises(ValueError):
            site.step("click('81')")


@pytest.mark.parametrize("case", layout.CASES)
def test_reject_near_misses(case):
    with closing(layout.Layout(case["task"])) as site:
        site.reset(seed=case["seed"])
        steps = reference(case["task"], site.spec)
        submit = "click('81')"
        if site.task == "studio-seating":
            steps.append("fill('11', '88')")
        elif site.task == "press-proof":
            submit = "click('80')"
        elif site.task == "garden-label":
            steps.pop()
        else:
            steps[0] = "click('2')" if steps[0] == "click('1')" else "click('1')"
        for cmd in steps:
            site.step(cmd)
        _, reward, done, _, info = site.step(submit)
        assert done and not site.success()
        assert reward == 0 and info["task_info"]["RAW_REWARD_GLOBAL"] == -1


def test_scoped_runner_and_offline_replay(tmp_path):
    original = uirun33.run29

    def stop(req, stage, at, feedback):
        assert stage == "ui" and at == 0
        return {"next": "stop", "option": "stop", "text": "", "expect": "finish", "plan": []}

    row = layout.execute(tmp_path, layout.CASES[0], "surface33", stop)
    assert original is uirun33.run29 and row["outcome"] == "model_stop"
    uirun33.verify(tmp_path, row, "surface33", stop)
    proof = layout.replay(row, "surface33")
    assert proof["verdict_match"] and original is uirun33.run29
