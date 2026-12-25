"""Protocol and scoring tests use mock pages, without hitting a model or website."""

from pathlib import Path

import pytest

from evals.miniwob import (
    audit33,
    inference33,
    native32,
    planning33,
    replay33,
    study33,
)


def test_ordinary_model_jobs_and_credential_boundaries(tmp_path):
    def jobs(engine, **kwargs):
        return list(study33.jobs(tmp_path, engine, Path("fixture"), live_python="ui", **kwargs))

    assert len(jobs("local")) == 12
    full = jobs("local14")
    assert len(full) == 88
    cloud = jobs("cloud", cap_fen=500, key_file=Path("private"))
    assert len(cloud) == len(full)
    for call, replay in zip(cloud[::2], cloud[1::2], strict=True):
        assert "private" in call and "--flash-cap-fen" in call
        assert "private" not in replay and "--flash-cap-fen" not in replay
        assert ("--root" in replay) == ("repair" in call)
    with pytest.raises(ValueError):
        jobs("cloud", cap_fen=501)
    with pytest.raises(ValueError):
        jobs("local14", cap_fen=2)


def test_no_overwrite_and_incomplete_journal_cannot_resume(tmp_path):
    folder = tmp_path / "local/review/hybrid32/1"
    folder.mkdir(parents=True)
    (folder / "events.jsonl").write_text("")
    with pytest.raises(FileExistsError):
        list(study33.jobs(tmp_path, "local", Path("."), live_python="ui"))
    with pytest.raises(ValueError):
        list(study33.jobs(tmp_path, "local", Path("."), live_python="ui", resume=True))


def mock_trial() -> tuple[list[str], dict]:
    frames = []
    keys = []
    for i, shop in native32.SHOPS.items():
        target = f"{shop}/product/fixture"
        keys.append(target)
        frames.extend(
            [
                dict(action="search", shop=i, items=[{"url": target}], url=shop + "/"),
                dict(action="inspect", url=target + "/", item={"url": target}),
            ]
        )
    frames.append(dict(action="submit", url="http://localhost:18085/"))
    return keys, dict(
        trace=frames,
        host=dict(
            searched=list(native32.SHOPS.values()),
            submitted="###".join(keys),
            success=True,
            score=1.0,
        ),
    )


def test_require_visits_even_on_a_visually_perfect_submission():
    keys, row = mock_trial()
    assert replay33.coverage(row, keys)["strict"]
    row["trace"][1]["url"] = row["trace"][0]["url"]
    with pytest.raises(ValueError):
        replay33.coverage(row, keys)


def test_duplicate_may_leave_upstream_score_intact_but_strict_rejects():
    keys, row = mock_trial()
    row["host"]["submitted"] += "###" + keys[0]
    row["host"]["success"] = False
    result = replay33.coverage(row, keys)
    assert result["correct"] == 4 and not result["strict"]
    row["host"]["score"] = 0.5
    with pytest.raises(ValueError, match="checkpoint"):
        replay33.coverage(row, keys)


def test_unobserved_link_and_empty_references_rejected():
    keys, row = mock_trial()
    with pytest.raises(ValueError, match="missing"):
        replay33.coverage(row, [])
    row["host"]["submitted"] = "https://example.org"
    with pytest.raises(ValueError, match="ungrounded"):
        replay33.coverage(row, keys)


def test_decisions_match_request_and_model_feedback():
    req = planning33.request("pick", {}, dict(x=planning33.enum("t")))
    step = dict(request=inference33.fingerprint(req), stage="foo", at=2, feedback="gap", attempt=0)
    rows = [
        dict(**step, error="invalid_json_or_schema", reply={}),
        dict(step, reply={"x": "t"}, attempt=1),
    ]
    assert replay33.Decisions(rows)(req, "foo", 2, "gap") == {"x": "t"}
    for args in (("other", 2, "gap"), ("foo", 3, "gap"), ("foo", 2, "edited")):
        with pytest.raises(ValueError):
            replay33.Decisions(rows)(req, *args)


def test_pairing_detects_screen_change():
    r = dict(
        task="x", seed=42, first="a", start_text="t", goal="pick", arm="a", score=0, success=False
    )
    paired = audit33.paired([r, dict(r, arm="b", success=True, score=1)], "a", "b")
    assert paired["new_only"] == 1 and paired["mean_change"] == 1
    drift = audit33.paired([r, dict(r, arm="b", first="z")], "a", "b")
    assert drift["n"] == 0 and drift["unpaired"] == [["x", 42]]
