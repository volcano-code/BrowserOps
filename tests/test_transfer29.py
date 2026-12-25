"""Independent, scripted reference paths and counterexamples for the R29b holdout."""

import os

import pytest

from evals.miniwob import planner26, todo29, transfer29

BROWSER = pytest.mark.skipif(
    not os.environ.get("BROWSEROPS_TODO_ROOT"), reason="unpack TodoMVC first"
)


def add(*titles):
    return [
        action for title in titles for action in (f"fill('1', {title!r})", "press('1', 'Enter')")
    ]


SETUP = {
    "transfer-a": add("post the letters", "refill the kettle"),
    "transfer-b": add("plan the menu", "polish the table", "sort the plates", "wash the cups"),
    "transfer-c": add("print the outline", "pack the projector"),
    "transfer-d": add("label the boxes", "charge the camera", "test the lamp", "close the window"),
}
SUCCESS = {
    "transfer-a": ["click('3')", "click('92')", "click('91')", "click('90')"],
    "transfer-b": ["click('15')", "click('7')", "click('93')", "click('91')"],
    "transfer-c": [
        "dblclick('4')",
        "fill('5', 'print the agenda')",
        "press('5', 'Tab')",
        "click('3')",
        "click('92')",
    ],
    "transfer-d": ["click('11')", "click('91')", "click('90')", "click('11')"],
}
# Same final browser states as the intended solutions but invalid histories.
WRONG = {
    "transfer-a": ["click('3')", "click('91')", "click('92')", "click('90')"],
    "transfer-b": ["click('7')", "click('15')", "click('93')", "click('91')"],
    "transfer-c": [
        "dblclick('4')",
        "fill('5', 'print the agenda')",
        "press('5', 'Enter')",
        "click('3')",
        "click('92')",
    ],
    "transfer-d": ["click('11')", "click('11')"],
}


def test_held_out_cases_distinct_from_upstream():
    assert len(transfer29.CASES) == len({c["seed"] for c in transfer29.CASES}) == 4
    assert set(SETUP) == set(SUCCESS) == set(WRONG) == {c["task"] for c in transfer29.CASES}
    assert set(SETUP).isdisjoint(todo29.TASKS)
    titles = [x for s in transfer29.SCENARIOS.values() for x in s.items]
    assert len(set(titles)) == len(titles) == 12
    assert set(titles).isdisjoint(todo29.ITEMS)
    assert all(c["group"] == "transfer" for c in transfer29.CASES)
    with pytest.raises(ValueError):
        transfer29.make(todo29.TASKS[0])


@pytest.mark.browser
@BROWSER
@pytest.mark.parametrize("case", transfer29.CASES, ids=lambda c: c["task"])
def test_valid_and_near_miss(case):
    task = case["task"]
    env, flatten = transfer29.make(task)
    try:
        initial = None
        final = None
        for suffix, success in [(SUCCESS[task], True), (WRONG[task], False)]:
            obs, _ = env.reset(seed=case["seed"])
            page, ids = planner26.observe(obs, flatten)
            assert ids == ["1"] and not set(obs).intersection(
                {"phase", "stages", "stored", "answer"}
            )
            assert obs["goal"] == transfer29.SCENARIOS[task].goal
            assert all(name not in obs["goal"] for name in todo29.ITEMS)
            if initial is not None:
                assert initial == page
            initial = page
            steps = SETUP[task] + suffix
            for index, action in enumerate(steps, 1):
                obs, reward, done, truncated, info = env.step(action)
                assert not obs["last_action_error"] and not truncated
                assert done == (success and index == len(steps))
                assert info["task_info"]["RAW_REWARD_GLOBAL"] == reward == int(done)
            state = env.page.evaluate(todo29.GRADE)
            if success:
                assert 7 <= len(steps) <= 12
                final = state
                with pytest.raises(ValueError):
                    env.step("click('1')")
            else:
                assert state == final
    finally:
        env.close()
