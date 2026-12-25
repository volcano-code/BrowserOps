"""R30 contract checks. The model never receives the reference or site map."""

import json

import pytest

from evals.miniwob import cross30 as c
from evals.miniwob import planner26


def test_contract():
    cases = {(r["task"], r["seed"]) for r in c.CASES}
    assert len(cases) == len(c.CASES) == 6
    assert len(set(c.ORIGINS)) == 3
    for task, seed in cases:
        s = c.workflow(task, seed)
        assert s == c.workflow(task, seed) and s != c.workflow(task, seed + 1)
        assert task not in s.goal and str(seed) not in s.goal
        html = c.documents(s)
        assert len(s.urls) == 6 and all(key in html for key in zip(c.METHODS, s.urls, strict=True))
        for value in s.records[s.title].values():
            assert value in html["GET", s.urls[1]]
            assert value not in s.goal
            assert all(value not in body for (_, url), body in html.items() if url != s.urls[1])
        for value in s.receipt.values():
            assert all(value not in body for (_, url), body in html.items() if url != s.urls[3])
            assert value not in s.goal
    with pytest.raises(ValueError):
        c.make("unknown")


def reference(spec: c.Spec):
    commands = [f"click('{list(spec.records).index(spec.title) + 1}')", "click('12')"]
    records = spec.records[spec.title]
    for i, key in enumerate(spec.service_fields, 20):
        commands.append(f"fill('{i}', {records[key]!r})")
    submit = 20 + len(spec.service_fields)
    if spec.option:
        commands.append(f"click('{submit}')")
        submit += 1
    commands.extend([f"click('{submit}')", "click('30')"])
    for i, key in enumerate(spec.archive_fields, 40):
        commands.append(f"fill('{i}', {dict(records, **spec.receipt)[key]!r})")
    commands.append(f"click('{40 + len(spec.archive_fields)}')")
    return commands


@pytest.mark.browser
@pytest.mark.parametrize("case", c.CASES)
def test_cross_origin_submission_and_isolated_reset(case):
    env, flatten = c.make(case["task"])
    try:
        obs, _ = env.reset(seed=case["seed"])
        initial = planner26.observe(obs, flatten)
        assert len(initial[1]) == 3
        assert len(obs["screenshot"]) and "submitted" not in obs and "correct" not in obs
        commands = reference(env.spec)
        assert len(commands) == (12 if env.spec.option else 9)
        for i, cmd in enumerate(commands, 1):
            obs, reward, done, truncated, info = env.step(cmd)
            assert not obs["last_action_error"] and not truncated
            assert done == (i == len(commands))
            assert reward == info["task_info"]["RAW_REWARD_GLOBAL"] == int(done)
            if i == 2:
                assert env.page.url == c.SERVICE + "/"
                assert all(
                    x not in str(obs["axtree_object"])
                    for x in env.spec.expected[0].values()
                    if x != "on"
                )
        result = env.audit()
        assert json.loads(json.dumps(result)) == result
        assert result["ordered"] and result["source_match"] and result["receipt_match"]
        assert result["success"] and result["storage_isolated"]
        assert result["origins"] == list(c.ORIGINS)
        assert result["documents"] == 6
        assert result["submitted"] == env.spec.expected
        assert all(all(m.values()) for m in result["correct"])
        stored = env.context.storage_state()["origins"]
        assert {site["origin"]: site["localStorage"] for site in stored} == {
            domain: [dict(name=c.KEY, value=domain)] for domain in c.ORIGINS
        }
        with pytest.raises(ValueError):
            env.step(commands[-1])
        fresh, _ = env.reset(seed=case["seed"])
        assert planner26.observe(fresh, flatten) == initial
        assert env.audit()["origins"] == [c.SOURCE]
        assert env.audit()["storage_isolated"] and not env.audit()["submitted"]
    finally:
        env.close()


@pytest.mark.browser
@pytest.mark.parametrize(
    "fault",
    ["wrong_record", "origin_storage", "bad_source", "bad_receipt", "skip_record", "unchecked"],
)
def test_terminal_page_alone_cannot_score(fault):
    env, _ = c.make(c.TASKS[1])
    try:
        env.reset(seed=3001)
        cmds = reference(env.spec)
        if fault == "wrong_record":
            cmds[0] = "click('2')"
        elif fault == "origin_storage":
            env.page.evaluate("localStorage.clear()")
        elif fault == "bad_source":
            cmds[2] = "fill('20', 'X')"
        elif fault == "bad_receipt":
            key = next(iter(env.spec.receipt))
            i = env.spec.archive_fields.index(key)
            cmds[-4 + i] = f"fill('{40 + i}', 'Y')"
        elif fault == "skip_record":
            env.page.goto(c.SERVICE + "/")
            env._observe()
            cmds = cmds[2:]
        elif fault == "unchecked":
            cmds.pop(5)
        for cmd in cmds:
            obs, reward, done, truncated, info = env.step(cmd)
            assert not reward and not truncated and not obs["last_action_error"]
        assert done and info["task_info"]["RAW_REWARD_GLOBAL"] == -1
        result = env.audit()
        assert not result["success"]
        if fault in {"wrong_record", "skip_record"}:
            assert not result["source_match"] and not result["ordered"]
        if fault == "origin_storage":
            assert not result["storage_isolated"]
        if fault in {"bad_source", "bad_receipt", "unchecked"}:
            assert sum(not ok for m in result["correct"] for ok in m.values()) == 1
    finally:
        env.close()


@pytest.mark.browser
def test_fresh_controls_keys_and_allowlist():
    env, _ = c.make(c.TASKS[0])
    try:
        env.reset(seed=3001)
        with pytest.raises(ValueError):
            env.step("click('20')")
        env.step("focus('1')")
        env.step("press('1', 'Enter')")
        assert env.audit()["source_match"]
        with pytest.raises(ValueError):
            env.step("click('1')")
        with pytest.raises(env.action_error):
            env.page.goto("https://unlisted.test/")
        assert len(env.requests) == 2
    finally:
        env.close()
