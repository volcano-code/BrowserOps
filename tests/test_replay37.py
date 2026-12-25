"""An action replay must prove the actual listing, not just the product's presence."""

from __future__ import annotations

import pytest

from evals.miniwob import native32, panels37, rank37, replay37, run37


def tape(index=18, *, returned="first", item="A"):
    frames = [
        dict(action="start"),
        dict(action="search", shop=1, url="first", items=[dict(url="A")]),
        dict(action="search", shop=2, url="elsewhere", items=[dict(url="X")]),
        dict(action="next_page", shop=1, url="second", items=[dict(url="B")]),
    ]
    if returned:
        frames.append(dict(action="return_results", shop=1, url=returned))
    frames.append(dict(action="inspect", shop=1, index=index, url=item + "/", item=dict(url=item)))
    op = dict(op="inspect", start=4, end=len(frames), args=[1, index])
    record = replay37.Tape(dict(trace=frames, operations=[op]), "hybrid37")
    record.position = 4
    return record


@pytest.mark.parametrize(
    "index,returned,item", [(18, "first", "A"), (36, "second", "B"), (0, "", "B"), (36, "", "B")]
)
def test_inspection_scope(index, returned, item):
    recording = tape(index, returned=returned, item=item)
    assert recording.inspect(1, index) == dict(url=item)
    assert recording.executed == 1 and recording.position == 5 + int(bool(returned))


@pytest.mark.parametrize(
    "index,returned,item,why",
    [
        (18, "second", "A", "wrong return"),
        (18, "", "A", "missing return"),
        (36, "second", "A", "different product"),
        (19, "first", "A", "unseen slot"),
        (54, "second", "B", "unseen page"),
        (True, "first", "A", "unbound inspection"),
        (-1, "first", "A", "unbound inspection"),
    ],
)
def test_rejects_mixed_positions(index, returned, item, why):
    with pytest.raises(ValueError, match=why):
        tape(index, returned=returned, item=item).inspect(1, index)


def test_cannot_use_a_future_listing():
    recording = tape()
    recording.position = 1
    with pytest.raises(ValueError, match="unbound inspection"):
        recording.inspect(1, 18)


def test_missing_reference():
    with pytest.raises(ValueError, match="unbound reference"):
        replay37.Tape(dict(goal="Find cables"), "hybrid37").reference(
            "http://localhost:18081/product/reference"
        )


@pytest.mark.parametrize(
    "field,value",
    [
        ("study", "other"),
        ("engine", "other"),
        ("model", "other"),
        ("digest", "other"),
        ("embed", "other"),
        ("thinking", True),
        ("context", 2048),
        ("actions", 61),
        ("calls", 16),
        ("assets", {}),
        ("files", {}),
        ("arm", "other"),
        ("case", {}),
    ],
)
def test_identity_before_decisions(monkeypatch, tmp_path, field, value):
    panel, arm, _, case = panels37.registry()[0]
    h = dict(
        study="R37",
        panel=panel,
        arm=arm,
        case=case,
        engine=panels37.ENGINE,
        model=panels37.MODEL,
        digest=panels37.DIGEST,
        embed=rank37.DIGEST,
        thinking=False,
        context=8192,
        actions=panels37.ACTION_LIMIT,
        calls=panels37.CALL_LIMIT,
        assets=replay37.catalog31.MANIFEST,
        files=run37.sources(),
    )
    h[field] = value
    events = [
        dict(event="run_started", payload=h),
        dict(event="episode", payload=case),
        dict(event="run_finished", payload=dict(episodes=1)),
    ]
    monkeypatch.setattr(replay37.trace, "verify_journal", lambda path: events)
    with pytest.raises(ValueError, match="assignment|model|budget|implementation"):
        replay37.read(tmp_path)


def test_model_replay_never_requests_an_embedding(monkeypatch, tmp_path):
    def fake_policy(goal, arm, browser, ask, report):
        rank37.rank("fruit", [dict(title="apple")])

    def unexpected(texts):
        pytest.fail("contacted local embedding service")

    monkeypatch.setattr(run37, "research", fake_policy)
    monkeypatch.setattr(rank37, "fetch", unexpected)
    monkeypatch.setattr(replay37.audit28, "check_image", lambda *a: None)
    row = dict(
        trace=[dict(url=native32.FRONTEND + "/", action="start", image="hash")],
        decisions=[],
        vectors={},
        outcome="rejected",
        goal="fruit",
    )
    with pytest.raises(ValueError, match="different exception"):
        replay37.verify(tmp_path, row, panels37.NEW)
