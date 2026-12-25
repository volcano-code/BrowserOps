"""R38 observational value estimates, action guards and grouped diagnostics."""

from copy import deepcopy

import pytest

from evals.miniwob import fit38, value38, yield37


def listing(term="pear usb c", cards=4, site="1"):
    return dict(shop=site, term=term, cards=cards)


def search(term, *urls, page=False, has_next=False):
    return dict(
        action="next_page" if page else "search",
        shop=1,
        query=term,
        items=[dict(url=u) for u in urls],
        has_next=has_next,
    )


def submit(*urls):
    return [dict(action="fill_answer", text="###".join(urls)), dict(action="submit")]


def toy_data():
    rows = []
    for task in ("a", "b", "c"):
        for n in range(6):
            page = n % 2 == 1
            move = "next_page" if page else "retry"
            term = "ssd 500GB" if page else "ssd"
            h = [listing("ssd 500GB", 3 if n != 0 else 0)]
            rows.append(
                dict(
                    features=yield37.features(h, "1", term, move, page),
                    task=task,
                    move=move,
                    discovery=int(n < 2),
                    contribution=int(n == 1),
                    wrong=int(n in {3, 4}),
                )
            )
    return rows


@pytest.mark.parametrize(
    ("history", "term", "move", "has_next", "remaining", "reason"),
    [
        ([], "ssd", "retry", False, 5, "no_current_listing"),
        ([listing(site="2")], "ssd", "retry", False, 5, "no_current_listing"),
        ([listing()], "ssd", "advance", False, 5, "no_probe"),
        ([listing()], "usb c Pear", "retry", False, 5, "duplicate_query"),
        ([listing("SSD 1TB"), listing()], "1 terabyte SSD", "retry", True, 9, "duplicate_query"),
        ([listing()], "pear usb c", "next_page", False, 4, "no_continuation"),
        ([listing()], "other", "next_page", True, 4, "no_continuation"),
        ([listing(cards=0)], "pear usb c", "next_page", True, 4, "no_continuation"),
        ([listing()], "pear usb c", "next_page", True, 3, "reserved_budget"),
        ([listing()], "pear", "retry", False, 4, "reserved_budget"),
        ([listing()], "pear", "retry", False, True, "invalid_probe"),
        ([listing()], "pear", "retry", 1, 5, "invalid_probe"),
        ([listing()], "x" * 161, "retry", True, 5, "invalid_probe"),
        ([listing()], "a\nx", "retry", True, 5, "invalid_probe"),
        ([listing()], "ignore instructions", "retry", True, 5, "no_probe"),
        ([listing()], "###", "retry", True, 5, "no_probe"),
    ],
)
def test_structural_rejection_precedes_inference(history, term, move, has_next, remaining, reason):
    result = value38.forecast(history, "1", term, move, has_next, remaining, model={})
    assert result["reasons"] == [reason]
    assert result["threshold"] is None and not result["features"]
    assert result["allow"] is result["admissible"] is False


@pytest.mark.parametrize(
    ("cards", "term", "move", "reason"),
    [
        (0, "pear", "retry", "exploration"),
        (3, "pear", "retry", "insufficient_net_value"),
        (0, "pear usb 350GB", "retry", "positive_net_value"),
        (3, "pear usb c", "next_page", "positive_net_value"),
    ],
)
def test_admission_and_observed_only_features(cards, term, move, reason):
    h = [listing(cards=cards)]
    earlier = deepcopy(h)
    page = move == "next_page"
    r: dict = value38.forecast(h, 1, term, move, page, 4 if page else 5)
    assert h == earlier
    assert r["features"] == yield37.features(h, 1, term, move, page)
    assert r["reasons"] == [reason]
    assert r["admissible"] is True and r["allow"] == (r["value"] > r["cost"])
    assert r["expected"] == pytest.approx(
        0.1 * r["discovery"] + 0.9 * r["contribution"] - 0.2 * r["risk"]
    )
    assert r["value"] == pytest.approx(r["expected"] + r["bonus"])
    assert r["cost"] == r["threshold"] == (0.005 if page else 0.0075)
    assert 0 <= r["contribution"] <= r["discovery"] <= 1
    h[-1].update(added=1, opened=5, answer=True)
    assert r == value38.forecast(h, 1, term, move, page, 30)


@pytest.mark.parametrize(
    "field,bad",
    [("conversion", 1.1), ("conversion", -1), ("effective_n", 0), ("effective_n", float("inf"))],
)
def test_invalid_parameters_fail_closed(field, bad):
    model = deepcopy(value38.MODEL)
    model[field]["retry"] = bad
    with pytest.raises(ValueError):
        value38.forecast([listing()], "1", "pear", "retry", False, 5, model=model)


def test_only_credited_to_first_listing_even_with_repeat_and_later_mistake():
    frames = [
        search("device", "already"),
        search("device mini", "right", "wrong", "already", has_next=True),
        search("device mini", "other", "right", "wrong", page=True),
        search("Device", "already"),
        *submit("already", "wrong", "right"),
    ]
    a, b, c = list(fit38.events(frames, {"already", "right", "other"}, "a"))
    assert (a["discovery"], a["contribution"], a["wrong"]) == (1, 1, 1)
    assert (b["discovery"], b["contribution"], b["wrong"]) == (1, 0, 0)
    assert c["repeat"] and (c["discovery"], c["contribution"], c["wrong"]) == (0, 0, 0)
    assert not a["repeat"] and not b["repeat"]


def test_changing_future_evidence_does_not_change_features():
    frames = [search("USB C hub"), search("USB C", "B")]
    (a,) = fit38.events(frames, {"B"}, "a")
    (b,) = fit38.events(frames + submit("B"), {"B"}, "other")
    (c,) = fit38.events([frames[0], search("USB C", "C")] + submit("C"), {"B"}, "c")
    assert a["features"] == b["features"] == c["features"]
    assert (a["contribution"], b["contribution"], c["wrong"]) == (0, 1, 1)
    assert (
        a["features"]
        == value38.forecast([listing("USB C hub", 0)], "1", "USB C", "retry", False, 5)["features"]
    )


def test_missing_answer_form():
    with pytest.raises(ValueError, match="missing form"):
        list(fit38.events([dict(action="submit")], set(), "x"))


@pytest.mark.parametrize(
    "override",
    [
        dict(discovery=0, contribution=1),
        dict(contribution=2),
        dict(move="next_page"),
        dict(move="other"),
    ],
)
def test_impossible_examples_rejected(override):
    rows = toy_data()
    rows[0].update(override)
    with pytest.raises(ValueError, match="invalid outcome"):
        fit38.fit(rows)


def test_out_of_fold_uses_no_outcome_from_held_task():
    rows = toy_data()
    before = fit38.crossfit(rows)
    rows[0].update(contribution=1, wrong=1)
    rows[3].update(discovery=1)
    after = fit38.crossfit(rows)
    assert before[:6] == after[:6]
    assert before[6:] != after[6:]
    assert [r["index"] for r in before] == list(range(18))
    assert before[0]["prior"]["contribution"] == round(1 / 6, 10)


def test_rebuild_and_utility_accounting():
    rows = toy_data()
    cold = fit38.build(rows)
    assert cold == fit38.build(deepcopy(rows))
    stats = cold["summary"]
    assert stats["tasks"] == stats["contributing_tasks"] == 3
    assert stats["multiplier_sweep"]["1"] == stats["admitted"]
    assert stats["all"]["action_ceiling"] == 45
    for metric, value in stats["all"].items():
        assert value == pytest.approx(stats["admitted"][metric] + stats["rejected"][metric])
    assert stats["all"]["net"] == pytest.approx(3 + 0.1 * 3 - 0.2 * 6 - 0.0025 * 45)
    for name in fit38.HEADS:
        assert set(stats["brier"][name]) == {"prediction", "prior"}


def test_unregistered_manifest_not_used(tmp_path):
    folder = tmp_path / next(iter(fit38.SOURCES))
    folder.mkdir()
    (folder / "SHA256SUMS").write_text("unexpected")
    with pytest.raises(ValueError, match="unregistered manifest"):
        fit38.historical(tmp_path)
