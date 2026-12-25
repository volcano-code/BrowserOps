"""ESCI scoring on synthetic groups only, without a model or a real label file."""

import json
import math
from copy import deepcopy

import pytest

from evals.miniwob import score37 as score


def fixture():
    ids = [str(i) for i in range(1, 27)]
    case = dict(
        id="q",
        query="pen",
        items=[dict(id=k, title="pen" if k == "7" else "marker") for k in ids],
    )
    truth = dict.fromkeys(ids, "I")
    truth.update(dict.fromkeys(("7", "8", "10", "25", "26"), "E"))
    forecasts = [
        dict(value=0.9, allow=True),
        dict(value=0.2, allow=False),
        dict(value=0.95, allow=True),
    ]
    rows = []
    for arm, size, lead, pick, count in (
        ("first", 8, [], "2", 0),
        ("hybrid37", 16, ["10", "7"], "7", 2),
        ("single37", 8, ["7"], "", 0),
        ("sparse37", 16, ["7"], "1", 2),
        ("all37", 26, ["1", "7", "10"], "7", 3),
    ):
        rows.append(
            dict(
                engine="qwen",
                arm=arm,
                id="q",
                visible=ids[:size],
                ranked=lead + [k for k in ids[:size] if k not in lead],
                pick=pick,
                forecasts=deepcopy(forecasts[:count]),
            )
        )
    return rows, {"q": truth}, [case]


def test_separate_final_pick_from_coverage_and_rank(monkeypatch):
    monkeypatch.setattr(score.rank37, "fetch", lambda _: pytest.fail("online scoring"))
    args = fixture()
    frozen = deepcopy(args)
    data = score.evaluate(*args)
    assert args == frozen
    assert data == score.evaluate(args[0][::-1], *args[1:])
    json.dumps(data, allow_nan=False)
    stats = data["summary"]["qwen"]
    full = stats["hybrid37"]
    assert (full["listed"], full["top5"], full["required"]) == (3, 2, 5)
    assert full["coverage"] == 3 / 5 and full["recall5"] == 2 / 5
    assert (full["valid"], full["hit"], full["labels"]["E"]) == (1, 1, 1)
    assert (full["seen"], full["total"], full["pages"]) == (16, 26, 2)
    assert (full["extra"], full["extra_e"], full["useful"]) == (1, 1, 1)
    assert (full["forecasts"], full["blocked"]) == (2, 1)
    assert (stats["first"]["seen_hit"], stats["first"]["top5_hit"]) == (1, 0)
    assert stats["sparse37"]["rank_hit"] == 1 and stats["sparse37"]["e1"] == 0
    assert stats["single37"]["hit"] == stats["single37"]["valid"] == 0
    rows = {r["arm"]: r for r in data["rows"]}
    assert rows["first"]["first_e"] == 7
    assert rows["single37"]["label"] == ""
    assert [arm for arm, row in rows.items() if "ndcg" in row] == ["all37"]
    assert [arm for arm, row in rows.items() if "next_e" in row] == ["all37"]


def test_next_page_and_cumulative_cost_of_stopping_differ():
    gate = score.evaluate(*fixture())["gate"]["qwen"]
    assert gate["n"] == 3 and gate["positive"] == 2
    assert gate["rejected"] == gate["first_denials"] == 1
    assert gate["false_reject"] == gate["first_false"] == 0
    assert gate["skipped"] == 2 and gate["skipped_useful"] == 1
    assert gate["skipped_e"] == 2 and gate["affected"] == 1
    assert gate["brier"] == pytest.approx((0.1**2 + 0.2**2 + 0.05**2) / 3)
    p = 378 / 408
    assert gate["prior"] == p
    assert gate["prior_brier"] == pytest.approx((2 * (1 - p) ** 2 + p**2) / 3)


def test_full_holdout_denials_are_not_gated_policy_decisions():
    rows, labels, cases = fixture()
    rows[-1]["forecasts"][-1] = dict(value=0.05, allow=False)
    labels["q"]["20"] = "E"
    gate = score.evaluate(rows, labels, cases)["gate"]["qwen"]
    assert gate["rejected"] == gate["false_reject"] == 2
    assert gate["first_denials"] == gate["first_false"] == 1
    assert gate["skipped_e"] == 3


def test_ndcg_full_group_only_lexical_and_move_to_front():
    rows, labels, cases = fixture()
    data = score.evaluate(rows, labels, cases)
    truth = labels["q"]
    gains = score.GAINS["linear"]
    ndcg = data["ndcg"]["qwen"]["linear"]
    order = rows[-1]["ranked"]
    assert ndcg["hybrid"] == score.ndcg(order, truth, gains)
    assert ndcg["model"] == score.ndcg(["7", "1"] + order[2:], truth, gains)
    original = rows[-1]["visible"]
    assert ndcg["bm25"] == score.ndcg(["7", *(k for k in original if k != "7")], truth, gains)
    assert ndcg["model"] > ndcg["hybrid"]
    rows[-1]["pick"] = ""
    assert score.evaluate(rows, labels, cases)["ndcg"]["qwen"]["linear"]["model"] == ndcg["hybrid"]


def test_gain_sensitivity():
    truth = dict(a="S", b="C")
    assert score.ndcg("ab", truth, score.GAINS["linear"]) == 1
    expected = (0.01 + 0.1 / math.log2(3)) / (0.1 + 0.01 / math.log2(3))
    assert score.ndcg("ab", truth, score.GAINS["script"]) == pytest.approx(expected)
    assert score.ndcg("ab", dict(a="I", b="I"), score.GAINS["script"]) == 0


def test_no_exact_product_and_no_continuation_are_not_imputed():
    rows, _, cases = fixture()
    cases[0]["items"] = cases[0]["items"][:2]
    for row in rows:
        row.update(visible=["1", "2"], ranked=["1", "2"], pick="1", forecasts=[])
    data = score.evaluate(rows, {"q": {"1": "C", "2": "S"}}, cases)
    stats = data["summary"]["qwen"]["first"]
    assert stats["e1"] == 0 and stats["no_e"] == 1
    assert stats["e1_eligible"] is stats["coverage"] is stats["recall5"] is None
    assert data["gate"]["qwen"]["brier"] is None
    assert all(r["first_e"] is None for r in data["rows"])


def test_registered_engine_slice_and_exact_pairs():
    rows, labels, cases = fixture()
    batch = []
    tasks = []
    truth = {}
    for i in range(32):
        k = str(i)
        tasks.append(dict(cases[0], id=k))
        truth[k] = labels["q"]
        batch.extend(dict(row, id=k) for row in rows)
        if i < 12:
            for row in rows:
                pick = "1" if row["arm"] == "hybrid37" and i < 6 else row["pick"]
                batch.append(dict(row, id=k, engine="r1", pick=pick))
    data = score.evaluate(batch[::-1], truth, tasks)
    assert len(data["rows"]) == 220
    assert data["summary"]["qwen"]["hybrid37"]["n"] == 32
    assert data["summary"]["r1"]["hybrid37"]["e1"] == 0.5
    assert data["bridge"]["hybrid37"] == dict(
        n=12, win=0, loss=6, both=6, neither=0, delta=-0.5, p=2 / 64
    )
    assert data["pairs"]["r1"]["first"]["win"] == 6
    assert data["pairs"]["qwen"]["all37"]["p"] == 1
    assert data["gate"]["r1"]["n"] == 36


def test_wilson_and_zero_discordance():
    assert score.wilson(6, 12) == pytest.approx([0.2537816, 0.7462184])
    assert score.wilson(12, 12)[1] == 1
    assert score.wilson(0, 12)[0] == 0
    with pytest.raises(ValueError):
        score.paired({"q": dict(hit=1)}, {"other": dict(hit=1)})


@pytest.mark.parametrize(
    "change",
    [
        lambda rows: rows.pop(),
        lambda rows: rows.append(rows[1]),
        lambda rows: rows[0].update(arm="bogus"),
        lambda rows: rows[0].update(engine="unknown"),
        lambda rows: rows[0].update(id="other"),
        lambda rows: rows[0]["visible"].reverse(),
        lambda rows: rows[0]["ranked"].reverse(),
        lambda rows: rows[1]["ranked"].pop(),
        lambda rows: rows[1].update(pick="6"),
        lambda rows: rows[1]["forecasts"][0].update(value=float("nan")),
        lambda rows: rows[1]["forecasts"][1].update(allow=True),
        lambda rows: rows[1]["forecasts"][1].update(allow=0),
        lambda rows: rows[1]["forecasts"].pop(),
        lambda rows: rows[-1]["forecasts"][0].update(value=0.95),
        lambda rows: rows[-1].update(visible=rows[1]["visible"], ranked=rows[1]["ranked"]),
    ],
)
def test_incomplete_pair_or_invalid_policy(change):
    rows, labels, cases = fixture()
    change(rows)
    with pytest.raises(ValueError):
        score.evaluate(rows, labels, cases)


def test_invalid_truth_rejected():
    rows, labels, cases = fixture()
    for bad in ({}, {"q": {}}, {"q": dict(labels["q"], extra="E")}):
        with pytest.raises(ValueError):
            score.evaluate(rows, bad, cases)
    labels["q"]["1"] = "X"
    with pytest.raises(ValueError):
        score.evaluate(rows, labels, cases)
