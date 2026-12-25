from pathlib import Path

import pytest

from evals.miniwob import audit34, native32, replay34
from evals.miniwob import panels34 as p


def observation(site, query, *urls, action="search"):
    return dict(
        shop=site,
        query=query,
        items=[dict(url=u) for u in urls],
        action=action,
        url=native32.SHOPS[site] + "/",
    )


def test_count_novelty_by_url_not_by_number_of_cards():
    refs = {"blue", "red"}
    frames = [
        observation(1, "Z-32 1 GB", "blue"),
        observation(1, "Z32 1GB", "blue", "brown"),
        observation(1, "Z32 1GB", "red", action="next_page"),
        observation(2, "Z32 1GB"),
        observation(2, "Z", "brown"),
    ]
    assert replay34.extra_metrics(frames, refs) == dict(barren=2, repeat=1, no_new_urls=1, extra=3)


def variant_case() -> tuple[dict, list[str]]:
    short = native32.SHOPS[1] + "/product/device"
    long = short + "-blue"
    frames = [observation(1, "device", long)]
    frames += [dict(url=long + "/", action="inspect", item={"url": long})]
    frames += [observation(i, "device") for i in (2, 3, 4)]
    frames += [dict(url=native32.FRONTEND + "/", action="submit")]
    host = dict(
        submitted=long,
        visited_count=1,
        searched=list(native32.SHOPS.values()),
        score=0.6,
        success=False,
    )
    return dict(host=host, trace=frames), [short, long]


def test_official_and_exact_visit_metrics_are_distinct_and_non_mutating():
    row, refs = variant_case()
    stats = replay34.coverage(row, refs)
    assert stats["prefix_credits"] == 1
    assert not stats["strict"] and stats["visited"] == stats["correct"] == 1
    assert stats["exact_score"] == pytest.approx(0.5)
    assert row["host"]["score"] == 0.6


@pytest.mark.parametrize(
    "patch",
    [
        dict(score=0.5),
        dict(success=True),
        dict(visited_count=2),
        dict(submitted="unknown"),
        dict(searched=[]),
    ],
)
def test_reject_changed_grading(patch):
    row, refs = variant_case()
    row["host"].update(patch)
    with pytest.raises(ValueError):
        replay34.coverage(row, refs)


def test_unobserved_url_rejected_even_when_raw_score_matches():
    row, refs = variant_case()
    row["host"]["submitted"] = refs[0]
    with pytest.raises(ValueError, match="ungrounded"):
        replay34.coverage(row, refs)


def test_additional_bad_trials_do_not_count_as_replicates(tmp_path: Path):
    with pytest.raises(FileNotFoundError):
        audit34.audit(tmp_path)


def test_require_matched_context_and_discordant_statistic():
    row = dict(first="initial", goal="target", start_text="visible", seed=0)
    rows = [
        dict(**row, task=str(n), arm=arm, success=arm == p.NEW, score=float(arm == p.NEW))
        for n in range(5)
        for arm in (p.OLD, p.NEW)
    ]
    data = audit34.paired(rows, p.OLD)
    assert data["new_only"] == 5 and data["old_only"] == 0 and data["sign_p"] == 0.0625
    rows[0]["first"] = "different"
    with pytest.raises(ValueError, match="starting page"):
        audit34.paired(rows, p.OLD)


def test_fixed_trace_distinguishes_a_removed_false_positive_from_a_live_trial():
    from evals.miniwob import shadow34

    offers = {"r1": dict(url="a", title="Desk 2m"), "r2": dict(url="b", title="Desk 1m")}
    delta = shadow34.evaluate(
        "Find all offers for a desk exactly 1m",
        offers,
        {},
        {"r1": "+", "r2": "+", "mode": "all"},
        {"b"},
        {"a", "b"},
        True,
    )
    assert not delta["plain"]["success"] and delta["plain"]["wrong"] == 1
    assert delta["verified"]["success"]
    data = shadow34.summarize([dict(arm=p.NEW, shadow=delta)])
    assert data[p.NEW]["n"] == 1 and data[p.NEW]["recovered"] == 1
    assert data["no_verify34"]["n"] == 0
