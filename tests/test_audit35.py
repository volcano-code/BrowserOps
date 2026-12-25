"""Ensure R35 replay and attribution reject detached or exaggerated evidence."""

import pytest

from evals.miniwob import audit35, panels35, replay35

LINK = "http://localhost:18081/product/sample"
GOAL = f"Find a substitute for {LINK}"


def record() -> dict:
    return dict(
        goal=GOAL,
        trace=[
            dict(action="start"),
            dict(action="reference", url=LINK + "/", shop=1, item=dict(url=LINK)),
        ],
        operations=[dict(op="reference", start=1, end=2, args=[LINK])],
    )


def test_correct_reference():
    row = record()
    tape = replay35.Tape(row, panels35.NEW)
    assert tape.reference(LINK) == {"url": LINK}
    assert (tape.position, tape.executed) == (2, 1)


@pytest.mark.parametrize("arm", ["no_ref35", panels35.OLD])
def test_disabled_reference(arm):
    with pytest.raises(ValueError, match="unbound reference"):
        replay35.Tape(record(), arm).reference(LINK)


@pytest.mark.parametrize(
    "change",
    [dict(url=LINK + "2"), dict(shop=2), dict(item=dict(url=LINK + "2")), dict(action="inspect")],
)
def test_substituted_reference(change):
    row = record()
    row["trace"][-1].update(change)
    with pytest.raises(ValueError, match="wrong reference"):
        replay35.Tape(row, panels35.NEW).reference(LINK)


def test_reference_not_search():
    row: dict = dict(record(), verification=dict(relation="substitute"))
    row["trace"].extend([dict(action="search", query=q) for q in ["SSD", "ssd", "drive"]])
    row["trace"].extend([dict(action="next_page"), dict(action="submit")])
    assert replay35.retrieval(row, panels35.NEW, 1, 0) == dict(
        references=1, reads=1, switches=1, relation="substitute"
    )
    with pytest.raises(ValueError, match="static search"):
        replay35.retrieval(row, "no_replan35", 1, 0)
    with pytest.raises(ValueError, match="adaptive search budget"):
        replay35.retrieval(row, panels35.NEW, 1, 1)
    with pytest.raises(ValueError, match="reference"):
        replay35.retrieval(row, "no_ref35", 1, 0)
    row["trace"].pop(1)
    with pytest.raises(ValueError, match="missing reference"):
        replay35.retrieval(row, panels35.NEW, 1, 0)


def example() -> dict:
    return dict(
        required=10,
        visible=8,
        opened=5,
        correct=4,
        relation="compatible",
        arm=panels35.NEW,
        verification=dict(
            steps=[
                dict(requested="advance", move="retry"),
                dict(requested="next_page", move="next_page"),
                dict(requested="advance", move="advance"),
                dict(move="advance"),
            ],
            selected=["r1", "r2"],
            checks={"r1": dict(status="supported"), "r2": dict(status="unknown")},
        ),
        trace=[dict(action="submit")],
        replans=2,
    )


def test_disjoint_losses_and_interventions():
    d = audit35.diagnostics(example())
    assert d == dict(
        not_listed=2,
        not_opened=3,
        not_submitted=1,
        consulted=3,
        model_moves=1,
        forced_moves=1,
        supported_selected=1,
        unknown_selected=1,
    )


def test_reject_misattribution():
    with pytest.raises(ValueError, match="discovery"):
        audit35.diagnostics(dict(example(), visible=1))
    with pytest.raises(ValueError, match="decision"):
        audit35.diagnostics(dict(example(), replans=0))
    bad = example()
    bad["verification"]["checks"]["r2"]["status"] = "conflict"
    with pytest.raises(ValueError, match="conflicting"):
        audit35.diagnostics(bad)


def test_no_link_negative_control():
    row = dict(
        task="A",
        references=0,
        trace=[dict(image="1", action="start")],
        success=False,
        arm=panels35.NEW,
    )
    other: dict = dict(row, arm="no_ref35", trace=[dict(image="2", action="start")])
    assert audit35.control([row, other]) == dict(n=1, same_trajectory=1, same_verdict=1)
    other["trace"][0]["action"] = "search"
    assert audit35.control([row, other])["same_trajectory"] == 0
    with pytest.raises(ValueError, match="negative control"):
        audit35.control([dict(row, references=1), other])


def test_sign_probability_and_unequal_start():
    rows = [
        dict(
            task=i,
            goal="example",
            first="1",
            start_text="q",
            seed=1,
            score=float(arm == panels35.NEW),
            success=arm == panels35.NEW,
            arm=arm,
        )
        for i in range(4)
        for arm in [panels35.NEW, panels35.OLD]
    ]
    assert audit35.paired(rows, panels35.OLD)["sign_p"] == 0.125
    rows[0]["first"] = "2"
    with pytest.raises(ValueError, match="starting page"):
        audit35.paired(rows, panels35.OLD)
