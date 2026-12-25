"""The policy may not learn from the scorer or count censored probes as failures."""

import pytest

from evals.miniwob import audit36, panels36, replay36


def trial(arm, allow=False, turn=False) -> dict:
    event = dict(
        site="1",
        term="monitor" if turn else "panel",
        move="next_page" if turn else "retry",
        at=1,
        allow=allow,
        value=0.63 if allow else 0.39,
        executed=arm == "no_gate36" or allow,
    )
    first = dict(action="search", shop=1, query="monitor", items=[dict(url="A")])
    frames: list[dict] = [dict(action="start"), first]
    if event["executed"]:
        frames.append(
            dict(
                action="next_page" if turn else "search",
                query=event["term"],
                shop=1,
                items=[dict(url=v) for v in ("A", "B", "C")],
            )
        )
    frames.append(dict(action="submit"))
    return dict(
        goal="Find monitors",
        task="t",
        arm=arm,
        panel="specific",
        verification=dict(forecasts=[event]),
        trace=frames,
    )


@pytest.mark.parametrize("turn", [True, False])
def test_counterfactuals_only_when_proven(turn):
    off = trial("no_gate36", turn=turn)
    on = trial(panels36.NEW, turn=turn)
    assert not audit36.observations(on, ["A", "C"])
    observed = audit36.observations(off, ["A", "C"])
    assert len(observed) == 1 and observed[0]["novel"] == 2 and observed[0]["gain"] == 1
    on["trace"][0]["image"] = "different pixels"
    pairs = audit36.matched_blocks([on, off], observed)
    assert pairs == observed
    assert audit36.contingency(pairs)["block"] == dict(
        n=1, useful=1, new_correct=1, new_urls=2, submitted_gain=0
    )
    on["trace"][1]["items"].append(dict(url="D"))
    assert not audit36.matched_blocks([on, off], observed)


def test_wrong_next_listing_rejected():
    row = trial("no_gate36")
    row["trace"][2]["query"] = "other"
    with pytest.raises(ValueError, match="wrong forecast"):
        audit36.observations(row, ["A"])


@pytest.mark.parametrize("arm", panels36.ARMS[1:])
@pytest.mark.parametrize("allow", [True, False])
def test_bind_prediction_to_action(arm, allow):
    row = trial(arm, allow)
    extras = int(allow or arm == "no_gate36")
    stats = replay36.retrieval(row, arm, extras, 0)
    assert stats["forecasts"] == 1 and stats["blocked"] == 1 - int(allow)
    event = row["verification"]["forecasts"][0]
    event["executed"] = not event["executed"]
    with pytest.raises(ValueError, match="invalid gate"):
        replay36.retrieval(row, arm, extras, 0)


def test_cannot_count_repeated_hits_as_new():
    row = trial(panels36.NEW, True)
    events = audit36.observations(row, ["A"])
    assert audit36.contingency(events)["allow"] == dict(
        n=1, useful=0, new_correct=0, new_urls=2, submitted_gain=0
    )


def test_replay_requires_reference_and_scoped_operation():
    url = "http://localhost:18081/product/fake"
    row = trial(panels36.NEW)
    row.update(
        goal=f"Alternative for {url}", operations=[dict(op="reference", args=[url], start=1, end=2)]
    )
    with pytest.raises(ValueError, match="missing reference"):
        replay36.retrieval(row, panels36.NEW, 0, 0)
    with pytest.raises(ValueError, match="wrong reference"):
        replay36.Tape(row, panels36.NEW).reference(url)


def test_new_submission_not_just_visibility():
    row = trial("no_gate36")
    row["trace"].insert(-1, dict(action="fill_answer", text="A###B"))
    event = audit36.observations(row, ["A", "B", "C"])[0]
    assert event["gain"] == 2 and event["submitted_gain"] == 1
