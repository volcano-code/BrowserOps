"""Follow-up contract tests using rendered labels, source rows and receipt values."""

import pytest

from evals.miniwob import cross30, planner26, variant30


def test_variants_are_disjoint_and_mix_sources():
    assert len(variant30.CASES) == 4
    assert set(variant30.TASKS).isdisjoint(cross30.TASKS)
    cases = set()
    for c in variant30.CASES:
        spec = variant30.workflow(c["task"], c["seed"])
        assert spec == variant30.workflow(c["task"], c["seed"])
        source = spec.records[spec.title]
        assert len(spec.records) == 4
        assert len(set(source) & set(spec.archive_fields)) == 2
        assert len(set(spec.archive_fields) & set(spec.receipt)) == 2
        assert len(set(spec.receipt) - set(spec.archive_fields)) == 1
        assert len(set(spec.archive_fields) & set(source) - set(spec.service_fields)) == 1
        assert not any(v in spec.goal for v in [*source.values(), *spec.receipt.values()])
        assert c["task"] not in spec.goal
        cases.add(spec.goal)
    assert len(cases) == 4
    with pytest.raises(ValueError):
        variant30.make(cross30.TASKS[0])


def reference(env, seed, fault=""):
    obs, _ = env.reset(seed=seed)
    actions = []
    spec = env.spec

    def dispatch(op, name, arg=""):
        nonlocal obs
        (bid,) = [r["bid"] for r in obs["axtree_object"] if r["bid"] and r["name"] == name]
        cmd = f"{op}({bid!r}" + (f", {arg!r}" if arg else "") + ")"
        actions.append(cmd)
        obs, rew, done, trunc, info = env.step(cmd)
        assert not trunc and not obs["last_action_error"]
        if done:
            assert name == "Save" and rew == int(not fault)
            assert info["task_info"]["RAW_REWARD_GLOBAL"] == (-1 if fault else 1)
        else:
            assert not rew and name != "Save"

    def visible():
        return dict(
            el["name"].split(": ", 1) for el in obs["axtree_object"] if el["role"] == "StaticText"
        )

    dispatch("click", spec.title)
    source = visible()
    dispatch("click", spec.service_label)
    for key in spec.service_fields:
        dispatch("fill", key, source[key])
    if spec.option:
        dispatch("click", spec.option)
    dispatch("click", "Submit")
    receipt = visible()
    dispatch("click", spec.archive_label)
    if fault == "distractor":
        key = next(k for k in spec.archive_fields if k in receipt)
        receipt[key] = next(val for k, val in receipt.items() if k not in spec.archive_fields)
    if fault == "drop":
        source = {k: v for k, v in source.items() if k in spec.service_fields}
    for key in spec.archive_fields:
        if key in source or key in receipt:
            dispatch("fill", key, (source | receipt)[key])
    dispatch("click", "Save")
    return actions


@pytest.mark.browser
@pytest.mark.parametrize("case", variant30.CASES)
def test_cross_site_variation(case):
    env, flatten = variant30.make(case["task"])
    try:
        assert len(reference(env, case["seed"])) == (13 if env.spec.option else 11)
        result = env.audit()
        assert result["success"] and result["ordered"] and result["storage_isolated"]
        assert result["documents"] == 6 and result["origins"] == list(cross30.ORIGINS)
        assert result["submitted"] == env.spec.expected
        fresh, _ = env.reset(seed=case["seed"])
        assert len(planner26.observe(fresh, flatten)[1]) == 4
        assert not env.audit()["submitted"]
    finally:
        env.close()


@pytest.mark.browser
@pytest.mark.parametrize("task", variant30.TASKS)
@pytest.mark.parametrize("fault", ["distractor", "drop"])
def test_unrelated_receipt_and_forgotten_source_are_rejected(task, fault):
    env, _ = variant30.make(task)
    try:
        reference(env, 3051, fault)
        result = env.audit()
        assert result["ordered"] and not result["success"]
        assert all(result["correct"][0].values())
        assert sum(not ok for ok in result["correct"][1].values()) == 1
    finally:
        env.close()
