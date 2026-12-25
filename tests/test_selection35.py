import pytest

from evals.miniwob import selection35


def record() -> dict:
    return dict(
        trace=[
            dict(action="reference", item=dict(price="0", url="source")),
            *(
                dict(action="inspect", item=dict(price=str(i), url=letter))
                for i, letter in enumerate("ABC", 1)
            ),
            dict(action="submit"),
        ],
        decisions=[dict(stage="review", reply={"r1": "+", "r2": "+", "r3": "+"})],
        verification=dict(
            plan=dict(mode="lowest"),
            relation="compatible",
            facts=[dict(ddr=["ddr5"])],
            checks={
                f"r{i}": dict(status=s)
                for i, s in enumerate(["conflict", "unknown", "supported"], 1)
            },
        ),
        operations=[dict(args=[["B"]])],
    )


def test_filter_before_repricing_and_ignore_reference():
    row = record()
    obs = selection35.compare(row, ["B"])
    assert obs and obs["as_run"] == dict(correct=1, wrong=0, urls=["B"])
    assert obs["model_only"] == dict(correct=0, wrong=1, urls=["A"])
    assert obs["supported_only"] == dict(correct=0, wrong=1, urls=["C"])
    assert row == record()


def test_do_not_invent_a_submission():
    row = record()
    row["trace"].pop()
    assert selection35.compare(row, ["B"]) is None


def test_exclude_unknown_provenance():
    row = record()
    row["verification"]["checks"].pop("r3")
    with pytest.raises(ValueError, match="unaligned"):
        selection35.compare(row, ["B"])
