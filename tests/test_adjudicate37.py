"""The optional final pass may reopen uncertainty, never skip an explicit conflict."""

from __future__ import annotations

import copy

import pytest

from evals.miniwob import adjudicate37 as a
from evals.miniwob import checkpoint37 as review


@pytest.mark.parametrize(
    ("title", "fail"),
    [
        ("panel 1280x720", True),
        ("Monitor 1920 × 1080 69Hz", True),
        ("Monitor 2560x1080", False),
        ("2K display", False),
        ("1080x720 3840x2160", False),
    ],
)
def test_resolution_bound(title, fail):
    assert a.resolution_conflict("resolution higher than 1920x1080", title) == fail
    assert not a.resolution_conflict("resolution at least 1920x1080", title)


@pytest.mark.parametrize(
    ("task", "title", "flags", "ok"),
    [
        ("USB adapter for my tablet", "USB-C Adapter", ["target kind tablet"], True),
        ("Monitor with cable", "cable", ["target kind monitor"], False),
        ("Converter to connect devices", "gaming panel", ["target kind monitor"], False),
        ("Converter to connect devices", "VGA Converter", ["wrong connector direction"], False),
        ("Converter to connect devices", "VGA Converter", ["target kind monitor", "price"], False),
        ("USB C cable", "cable", [], False),
    ],
)
def test_conflict_scope(task, title, flags, ok):
    assert a.accessory(task, title, flags) == ok


def specimen() -> dict:
    items = [
        dict(title="Case G-1", price="20", url="old"),
        dict(title="case    G-1", price="9", url="new"),
        dict(title="Case G1", price="8", url="other"),
    ]
    return dict(
        goal="Cheapest offer for case G-1",
        decisions=[{}] * 3,
        trace=[dict(action="inspect", item=item) for item in items],
        verification=dict(
            plan=dict(mode="lowest"),
            selected=["r1"],
            checks={f"r{i}": dict(status="unknown", conflicts=[]) for i in (1, 2, 3)},
        ),
    )


def answer(*args):
    return dict(
        content="[1,1]",
        stop="stop",
        model=review.p.LARGE,
        input=50,
        output=6,
        options=dict(num_ctx=2048, temperature=0, num_predict=16),
    )


def test_same_title_requires_review(monkeypatch):
    row = specimen()
    monkeypatch.setattr(review.external37, "ask", answer)
    result, calls = review.review(row, client=object())
    assert result["urls"] == ["new"] and result["candidates"] == dict(
        r1="selected", r2="identical_title"
    )
    assert len(calls) == 1
    assert review.review(row, record=calls) == (result, calls)
    for field in ("model", "input", "output"):
        bad = copy.deepcopy(calls)
        bad[0]["response"][field] = -1
        with pytest.raises(ValueError):
            review.review(row, record=bad)
    with pytest.raises(ValueError):
        review.review(row, record=[])
    with pytest.raises(ValueError):
        review.review(row, record=calls * 2)
    bad = copy.deepcopy(calls)
    bad[0]["request"] = {}
    with pytest.raises(ValueError):
        review.review(row, record=bad)


def test_budget_and_independent_constraints(monkeypatch):
    row = specimen()
    row["verification"]["checks"]["r2"] = {"status": "conflict", "conflicts": ["wrong size"]}
    monkeypatch.setattr(review.external37, "ask", lambda *a: dict(answer(), content="[1]"))
    result, _ = review.review(row, client=object())
    assert result["urls"] == ["old"]
    row["decisions"] = [{}] * 14
    with pytest.raises(ValueError, match="limit"):
        review.review(row, record=[])


@pytest.mark.parametrize("value", ["", "1", "[0,1,1]", "[true,0]", "[0]", "[1,2]", "null", None])
def test_malformed_answer_abstains(value, monkeypatch):
    monkeypatch.setattr(review.external37, "ask", lambda *a: dict(answer(), content=value))
    result, _ = review.review(specimen(), client=object())
    assert result["invalid"] == 1 and result["urls"] == []


def test_reopen_does_not_approve():
    item = dict(title="HDMI cable", price="5", url="test")
    verification = dict(
        plan=dict(mode="all"),
        selected=[],
        checks=dict(r1=dict(status="conflict", conflicts=["target kind monitor"])),
    )
    original = copy.deepcopy(verification)
    for value in ("[0]", "[1]"):

        def ask(req, reply=value):
            return reply

        result = a.decide("An adapter for my monitor", verification, [item], 1, ask)
        assert result["urls"] == (["test"] if value == "[1]" else [])
        assert verification == original
