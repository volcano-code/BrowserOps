"""Host-only task contracts plus real, offline Chromium success and failure paths."""

import re

import pytest

from evals.miniwob import journey28 as journey
from evals.miniwob import planner26, policy


@pytest.mark.parametrize("task", journey.TASKS)
def test_only_source_has_reference_and_seeds_change_layout(task):
    orders = set()
    records = set()
    for seed in (2811, 2812, 2813):
        data, screens = journey.workflow(task, seed)
        assert (data, screens) == journey.workflow(task, seed)
        records.add(tuple(data.values()))
        orders.add(tuple(s.fields for s in screens))
        assert all(value not in journey.GOALS[task] for value in data.values())
        assert all(value in journey.document(screens[0], data, 10) for value in data.values())
        assert all(
            value not in journey.document(screen, {}, i * 10)
            for i, screen in enumerate(screens[1:], 2)
            for value in data.values()
        )
    assert len(records) == 3 and len(orders) > 1


@pytest.mark.parametrize(
    "bad",
    [
        "click('1'); click('2')",
        "click(1)",
        "click('2')",
        "click('1', '')",
        "click('1') # comment",
        "eval('1')",
        "click(target='1')",
        "click('1'+'1')",
        "fill('1', __import__('os'))",
        "fill('1', '\\n')",
        "fill('1', 'x', 'y')",
        "fill('1', '" + "z" * 161 + "')",
        "anything.click('1')",
        "fill('1')",
    ],
)
def test_noncanonical_dispatch_rejected(bad):
    with pytest.raises(ValueError):
        journey.decode(bad, ["1"])


def test_valid_action_round_trip():
    action = policy.Action(action="fill", target="1", text="""L'Anse & <site>""")
    assert journey.decode(action.command(["1"]), ["1"]) == action


def test_unrecognized_task_rejected_without_a_browser():
    with pytest.raises(ValueError):
        journey.make("unrecognized")


@pytest.mark.browser
@pytest.mark.parametrize("task,steps", [("journey-contact", 9), ("journey-stock", 10)])
@pytest.mark.parametrize("failure", ["", "wrong_value", "unchecked"])
def test_staged_browser_journey(task, steps, failure):
    # Derive all values and IDs from the public observation, independently of the grader.
    env, flatten = journey.make(task)
    try:
        obs, _ = env.reset(seed=2811)
        page, ids = planner26.observe(obs, flatten)
        remembered = dict(re.findall(r"^StaticText '(\w+): (\w+)'$", page, flags=re.M))
        assert len(remembered) == 3
        assert all(value not in obs["goal"] for value in remembered.values())
        assert len(obs["screenshot"]) > 0
        with pytest.raises(ValueError):
            env.step("fill('10', 'x')")
        with pytest.raises(ValueError):
            env.step("click('11')")
        steps_taken = 0
        seen_documents = []
        while steps_taken < 14:
            seen_documents.append(page)
            if steps_taken:
                assert not any(value in page for value in remembered.values())
                assert not any(value in env.page.content() for value in remembered.values())
                assert "10" not in ids
            targets = planner26.controls(page)
            for bid, line in targets.items():
                if line.startswith("textbox "):
                    field = line.split("'")[1]
                    value = remembered[field] if failure != "wrong_value" else "ZZZZ"
                    action = policy.Action(action="fill", target=bid, text=value)
                elif line.startswith("checkbox ") and failure == "unchecked":
                    continue
                else:
                    action = policy.Action(action="click", target=bid, text="")
                obs, reward, done, truncated, info = env.step(action.command(ids))
                steps_taken += 1
                assert not truncated and not obs["last_action_error"]
                if not done:
                    assert reward == 0 and info["task_info"]["RAW_REWARD_GLOBAL"] == 0
                page, ids = planner26.observe(obs, flatten)
            if done:
                break
        assert done
        assert steps_taken == steps - (2 if failure == "unchecked" else 0)
        assert len(seen_documents) == (4 if task == "journey-contact" else 5)
        assert reward == float(not failure)
        assert info["task_info"]["RAW_REWARD_GLOBAL"] == (-1 if failure else 1)
        with pytest.raises(ValueError):
            env.step("click('10')")
    finally:
        env.close()
