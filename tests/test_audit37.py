"""Separate visibility, ranking, detail inspection, submission and censored forecasts."""

from __future__ import annotations

import pytest

from evals.miniwob import audit37, panels37


def example(arm="hybrid37", *, turn=True, allow=True) -> dict:
    moved = "next_page" if turn else "retry"
    term = "notebook" if turn else "laptop"
    event = dict(
        at=1,
        site="1",
        term=term,
        move=moved,
        executed=allow,
        allow=allow,
        value=0.7 if allow else 0.01,
        threshold=0.04,
    )
    first = [dict(url="A")]
    second = [dict(url=v) for v in ("A", "B", "C")]
    frames = [
        dict(action="start"),
        dict(action="search", shop=1, query="notebook", items=first),
    ]
    if allow:
        frames.append(
            dict(
                action="next_page" if turn else "search",
                shop=1,
                query=term,
                items=second,
            )
        )
    frames.extend(
        [dict(action="fill_answer", text="B" if allow else "Done"), dict(action="submit")]
    )
    log: dict = dict(forecasts=[event])
    if arm != panels37.OLD:
        log.update(
            pool=second if allow else first,
            ranking=[dict(index=n) for n in ([2, 1, 0] if allow else [0])],
        )
    return dict(
        task="case",
        panel="specific",
        arm=arm,
        trace=frames,
        verification=log,
        required=3,
        visible=2 if allow else 1,
        opened=int(allow),
        correct=int(allow),
        wrong=0,
        turns=int(allow and turn),
        replans=int(allow),
        barren=0,
        extra_correct_visible=int(allow),
        extra_correct_submitted=int(allow),
    )


@pytest.mark.parametrize("arm", panels37.ARMS)
@pytest.mark.parametrize("allow", [True, False])
def test_executed_gain_is_new_and_submitted(arm, allow):
    row = example(arm, turn=arm != "single37", allow=allow)
    stats, events = audit37.diagnostics(row, ["A", "B", "D"])
    assert stats["blocked"] == int(not allow)
    assert stats["retries"] == int(arm == "single37" and allow)
    assert stats["not_listed"] + stats["not_opened"] + stats["not_submitted"] + row["correct"] == 3
    assert len(events) == int(allow)
    if allow:
        assert events[0]["gain"] == events[0]["submitted_gain"] == 1
    if arm == panels37.OLD:
        assert stats["first_rank"] is None and stats["ranked10"] is None
    else:
        assert stats["first_rank"] == 1 + int(allow)
        assert stats["ranked10"] == 1 + int(allow)


@pytest.mark.parametrize(
    "field,value,why",
    [
        ("required", 1, "discovery funnel"),
        ("turns", 2, "replan count"),
        ("arm", "single37", "forbidden page"),
        ("extra_correct_submitted", 0, "submitted count"),
        ("extra_correct_visible", 2, "novel product count"),
        ("barren", 1, "forecast yield"),
    ],
)
def test_inconsistent_discovery_metrics(field, value, why):
    row = example()
    row[field] = value
    with pytest.raises(ValueError, match=why):
        audit37.diagnostics(row, ["A", "B", "D"])


@pytest.mark.parametrize("field,value", [("value", 0.02), ("threshold", None), ("executed", False)])
def test_threshold_binding(field, value):
    row = example()
    row["verification"]["forecasts"][0][field] = value
    with pytest.raises(ValueError, match="invalid replan threshold"):
        audit37.diagnostics(row, ["A", "B", "D"])


@pytest.mark.parametrize("field", ["pool", "ranking"])
def test_no_duplicate_rank_credit(field):
    row = example()
    log = row["verification"]
    log[field][0] = log[field][1]
    with pytest.raises(ValueError, match="candidate"):
        audit37.diagnostics(row, ["A", "B", "D"])


def test_rank_cutoffs_are_positions_before_model_selection():
    pool = [dict(url=str(i)) for i in range(33)]
    log = dict(pool=pool, ranking=[dict(index=i) for i in range(33)])
    row = dict(
        verification=log,
        trace=[dict(items=pool)],
        arm=panels37.NEW,
        aborted=False,
        visible=4,
    )
    assert audit37.ranks(row, ["9", "19", "31", "32"]) == dict(
        first_rank=10, ranked10=1, ranked20=2, ranked32=3
    )


def test_paired_start_and_signs():
    base = dict(first="a", goal="same", start_text="url", seed=0)
    rows = [
        dict(
            **base,
            arm=arm,
            task=str(i),
            success=arm == panels37.NEW,
            score=float(arm == panels37.NEW),
        )
        for i in range(3)
        for arm in (panels37.OLD, panels37.NEW)
    ]
    result = audit37.paired(rows, panels37.OLD)
    assert result["sign_p"] == 0.25 and result["new_only"] == 3
    rows[0]["first"] = "other"
    with pytest.raises(ValueError, match="initial observation"):
        audit37.paired(rows, panels37.OLD)


def test_same_plan_and_same_pool_are_distinct():
    a = example()
    b = example("sparse37")
    for row in [a, b]:
        row["seed"] = 0
        row["decisions"] = [dict(stage="plan", request="same", reply=dict(query=row["arm"]))]
    assert audit37.same_prefix([a, b], "sparse37") == dict(
        n=1, same_request=1, same_plan=0, same_searches=1, same_pool=1
    )
    b["verification"]["pool"][0]["title"] = "changed"
    assert not audit37.same_prefix([a, b], "sparse37")["same_pool"]


def test_fixed_pool_never_fetches_embeddings(monkeypatch):
    def forbidden(texts):
        pytest.fail("embedding fetch")

    monkeypatch.setattr(audit37.rank37, "fetch", forbidden)
    row = example()
    row.update(aborted=False, goal="notebook")
    for item, title in zip(
        row["verification"]["pool"], ["notebook", "notebook", "bag"], strict=True
    ):
        item["title"] = title
    fixed = audit37.fixed_pool([row, dict(row, arm="sparse37")], {"case": ["A", "B", "D"]})
    assert fixed["n"] == 1 and fixed["required"] == 3 and fixed["visible"] == 2
    assert fixed["hybrid37"]["mrr"] == 0.5
    assert fixed["sparse37"]["mrr"] == 1
    assert fixed["sparse37"]["ranked10"] == fixed["hybrid37"]["ranked10"] == 2


def test_aborted_cases_are_not_in_the_fixed_pool_contrast():
    result = audit37.fixed_pool([dict(example(), aborted=True)], {})
    assert result["n"] == 0 and result["hybrid37"]["mrr"] is None
