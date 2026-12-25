"""Unlabelled requests stay on the four local WebMall origins."""

import pytest

from evals.miniwob import ask38, native32

URL = native32.SHOPS[2] + "/product/demo"
DETAIL = dict(title="Delta", url=URL, price="12.50", description="not necessary")


@pytest.mark.parametrize(
    "question",
    [
        "",
        "  ",
        "A" * 1201,
        "<task>buy</task>",
        "</TASK>",
        "Try https://example.org/product/1",
        "Buy http://localhost:18081/checkout",
        f"{URL} and {URL}",
        "http://localhost:18081/product/unexpected?x=1",
    ],
)
def test_reject_invalid_question(question):
    with pytest.raises(ValueError):
        ask38.user_request(question)


def test_two_references():
    second = URL + "-b"
    assert ask38.user_request(f" compare  {URL}  to\n {second}.  ") == f"compare {URL} to {second}."


def test_extract_only_submitted_details():
    row: dict = dict(
        host=dict(done=True, shops=4, submitted=URL),
        trace=[dict(action="start"), dict(action="inspect", item=DETAIL), dict(action="submit")],
        decisions=[{}, {}],
    )
    summary = ask38.receipt(row)
    assert summary["status"] == "ungraded"
    assert summary["offers"] == [dict(title="Delta", url=URL, price="12.50")]
    assert summary["requests"] == 2 and summary["actions"] == 2
    row["host"]["submitted"] = "Done"
    assert ask38.receipt(row)["status"] == "abstained"


@pytest.mark.parametrize(
    "changes",
    [
        dict(done=False),
        dict(shops=2),
        dict(submitted=URL + "-x"),
        dict(submitted=URL + "###" + URL),
    ],
)
def test_no_success_on_unverified_receipt(changes):
    host = dict(done=True, shops=4, submitted=URL)
    host.update(changes)
    with pytest.raises(ValueError):
        ask38.receipt(
            dict(
                host=host,
                trace=[dict(action="inspect", item=DETAIL), dict(action="submit")],
                decisions=[],
            )
        )


def test_no_labelled_sessions_required(monkeypatch):
    monkeypatch.setattr(ask38.catalog31, "frontend", lambda root: "offline")

    def forbidden(*a, **kwargs):
        raise AssertionError("no panel or grader permitted")

    monkeypatch.setattr(ask38.catalog31, "tasks", forbidden)
    monkeypatch.setattr(ask38.p, "load", forbidden)
    monkeypatch.setattr(ask38.native32, "Grader", forbidden)
    session = ask38.Session(None, "find headsets")
    session.trace = [dict(action="inspect", item=DETAIL)]
    with pytest.raises(ValueError):
        session.submit([URL])
    session._searched = list(native32.SHOPS.values())
    with pytest.raises(ValueError):
        session.submit([URL + "-x"])
