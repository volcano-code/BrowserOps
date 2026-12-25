"""The late-veto contrast may only restore the exact pre-veto proposal."""

from __future__ import annotations

import pytest

from evals.miniwob import native32, veto38

A = native32.SHOPS[1] + "/product/blue"
B = native32.SHOPS[3] + "/product/green"
C = native32.SHOPS[4] + "/product/red"


def source() -> dict:
    return dict(
        trace=[
            dict(action="reference", item=dict(url=C)),
            dict(action="inspect", item=dict(url=A)),
            dict(action="inspect", item=dict(url=B)),
            dict(action="open_answer"),
            dict(action="fill_answer", text=A),
            dict(action="submit"),
        ],
        operations=[dict(op="submit", args=[[A]], start=3)],
        decisions=[dict(stage="plan"), dict(stage="challenge"), dict(stage="submit")],
        verification=dict(
            provisional=["r1", "r2"],
            selected=["r1"],
            challenge={"r1": "eligible", "r2": "eligible"},
            final={"r1": "submit", "r2": "spec_conflict"},
        ),
    )


def test_mapping_uses_inspected_ids_not_reference():
    original = source()
    assert veto38.proposal(original) == [A, B]
    assert original["operations"][-1]["args"] == [[A]]


@pytest.mark.parametrize(
    "field,value",
    [
        ("provisional", ["r1", "r1"]),
        ("provisional", ["r3"]),
        ("selected", []),
        ("final", {"r1": "submit", "r2": "submit"}),
        ("challenge", {"r1": "eligible", "r2": "unsupported"}),
    ],
)
def test_invalid_proposal(field, value):
    row = source()
    row["verification"][field] = value
    with pytest.raises(ValueError):
        veto38.proposal(row)


def test_proposal_must_match_previous_submission():
    row = source()
    row["operations"][-1]["args"] = [[B]]
    with pytest.raises(ValueError, match="unbound"):
        veto38.proposal(row)


@pytest.mark.parametrize("failure", ["prefix", "form", "readback", "length", "none"])
def test_second_submission_needs_matching_evidence(monkeypatch, failure):
    monkeypatch.setattr(veto38.replay34, "coverage", lambda row, answers: {"strict": True})
    row = source()
    copy = source()
    text = "###".join([A, B])
    copy["trace"][-2]["text"] = text
    copy["host"] = dict(submitted=text)
    if failure == "prefix":
        copy["trace"][1]["item"]["url"] = C
    elif failure == "form":
        copy["trace"][-1]["action"] = "no_submit"
    elif failure == "readback":
        copy["host"]["submitted"] = C
    elif failure == "length":
        copy["trace"].append(copy["trace"][-1])
    if failure != "none":
        with pytest.raises(ValueError):
            veto38.verify(row, copy, [A])
    else:
        report = veto38.verify(row, copy, [A])
        assert report["no_veto_calls"] == 2
        assert report["actions"] == 5
