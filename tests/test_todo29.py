"""Offline contract tests for the independent Microsoft Playwright workflows."""

import hashlib
import os

import pytest

from evals.miniwob import panels29, planner26, todo29

BROWSER = pytest.mark.skipif(not os.getenv("BROWSEROPS_TODO_ROOT"), reason="unpack TodoMVC first")


def test_todo_contract_pinned():
    assert tuple(todo29.GOALS) == panels29.EXTERNAL
    assert len(todo29.TASKS) == len(set(todo29.GOALS.values())) == 8
    assert len(panels29.PANELS["external29"]) == 8


def test_unknown_task_and_unavailable_assets_rejected(tmp_path, monkeypatch):
    with pytest.raises(ValueError):
        todo29.make("unknown")
    monkeypatch.delenv("BROWSEROPS_TODO_ROOT", raising=False)
    with pytest.raises(ValueError, match="TODO_ROOT"):
        todo29.make("todo-active")
    monkeypatch.setattr(todo29, "MANIFEST", {"index.html": hashlib.sha256(b"x").hexdigest()})
    (tmp_path / "index.html").write_bytes(b"y")
    with pytest.raises(ValueError, match="content mismatch"):
        todo29.assets(tmp_path)
    (tmp_path / "index.html").write_bytes(b"x")
    assert todo29.assets(tmp_path) == {todo29.SITE: b"x"}


@pytest.mark.parametrize(
    "bad",
    [
        "click('9')",
        "press('1', 'Control+r')",
        "click(1)",
        "click('1', '')",
        "fill('1', 'a') # b",
        "press('1', 'Enter'); click('1')",
        "press('1', 'Enter'+'a')",
        "press(target='1', key='Enter')",
        "open('1')",
        "click('1'",
        "fill('1', '\\n')",
    ],
)
def test_invalid_actions_rejected(bad):
    with pytest.raises(ValueError):
        todo29.decode(bad, {"1": "input"})


STEPS = {
    "todo-active": ["click('7')", "click('91')"],
    "todo-completed": ["click('7')", "click('92')"],
    "todo-all": ["click('7')", "click('91')", "click('92')", "click('90')"],
    "todo-clear": ["click('7')", "click('93')"],
    "todo-edit": ["dblclick('8')", "fill('9', 'buy some sausages')", "press('9', 'Tab')"],
    "todo-cancel": ["dblclick('8')", "press('9', 'Escape')"],
    "todo-bulk": ["click('2')"],
    "todo-recheck": ["click('2')", "click('3')", "click('3')"],
}
ADD = [
    item
    for title in ("buy some cheese", "feed the cat", "book a doctors appointment")
    for item in (f"fill('1', {title!r})", "press('1', 'Enter')")
]


@pytest.mark.browser
@BROWSER
@pytest.mark.parametrize("task", todo29.TASKS)
def test_upstream_stages_require_actions_and_browser_state(task):
    env, flatten = todo29.make(task)
    try:
        obs, _ = env.reset(seed=2900)
        page, ids = planner26.observe(obs, flatten)
        assert ids == ["1"] and "What needs to be done?" in page
        assert len(obs["screenshot"]) > 0 and set(obs["extra_element_properties"]) == {"1"}
        assert "stored" not in obs and "selector" not in str(obs["axtree_object"])
        steps = ADD + STEPS[task]
        for i, action in enumerate(steps, 1):
            obs, reward, done, truncated, info = env.step(action)
            assert not obs["last_action_error"] and not truncated
            assert done == (i == len(steps)), (i, planner26.observe(obs, flatten)[0])
            assert reward == info["task_info"]["RAW_REWARD_GLOBAL"] == int(done)
        with pytest.raises(ValueError):
            env.step("click('1')")
        fresh, _ = env.reset(seed=2900)
        assert planner26.observe(fresh, flatten) == (page, ids)
    finally:
        env.close()


@pytest.mark.browser
@BROWSER
@pytest.mark.parametrize(
    "task,tail",
    [
        ("todo-active", ["click('3')", "click('91')"]),
        ("todo-all", ["click('7')", "click('92')", "click('90')"]),
        ("todo-clear", ["click('3')", "click('93')"]),
        ("todo-recheck", ["click('2')", "click('7')", "click('7')"]),
        ("todo-cancel", ["dblclick('8')", "press('9', 'Enter')"]),
    ],
)
def test_wrong_history_cannot_score(task, tail):
    env, _ = todo29.make(task)
    try:
        env.reset(seed=2900)
        for action in ADD + tail:
            obs, reward, done, _, _ = env.step(action)
            assert not obs["last_action_error"]
            assert not done and not reward
    finally:
        env.close()
