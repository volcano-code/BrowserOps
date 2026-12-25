"""Compare scores on identical queries. Test with tiny independent groups."""

import copy
import math

import pytest

from evals.miniwob import cache37, confirm37, learnrank37, rank37


def groups():
    queries = []
    labels = {}
    for k, n in enumerate([3, 5, 6]):
        uid = str(k)
        items = [dict(title="Cup 115" if i == 0 else f"lid {i}", id=f"p{i}") for i in range(n)]
        row: dict = dict(id=uid, query="cup 115", items=items)
        scores = rank37.rank(row["query"], items, dense=False)
        queries.append((row, scores, 0))
        labels[uid] = {item["id"]: ("E" if i == 0 else "I") for i, item in enumerate(items)}
    return queries, labels


def test_per_query_importance():
    data, labels = groups()
    pairs, n = learnrank37.comparisons(data, labels)
    assert len(pairs) == 11 and n == 3 and math.isclose(sum(v for v, _ in pairs), 3)
    assert math.isclose(pairs[0][0], 0.5) and math.isclose(pairs[-1][0], 0.2)


def test_pairwise_orders_and_scores():
    data, labels = groups()
    pairs, n = learnrank37.comparisons(data, labels)
    lex = learnrank37.fit(pairs, n, learnrank37.LEXICAL)
    both = learnrank37.fit(pairs, n, learnrank37.FEATURES)
    assert both["cosine"] == 0 and both["relative_cosine"] == 0 and lex["id_coverage"] > 0
    assert "cosine" not in lex
    assert both == learnrank37.fit(pairs, n, learnrank37.FEATURES)
    rows = []
    for c, scores, _ in data:
        orders = confirm37.rankings(c, scores, dict(lexical_only=lex, learned=both))
        rows.append(confirm37.evaluate(c, labels[c["id"]], orders))
        for arm in confirm37.ARMS:
            assert orders[arm][0] == "p0"
    report: dict = confirm37.aggregate(rows)
    assert report["summary"]["learned"]["ndcg"] == 1
    assert report["intervals"]["hybrid"]["ci"] == [0, 0]


def test_no_id_features():
    data, _ = groups()
    c, s, _ = data[0]
    changed = [dict(t, id="other") for t in c["items"]]
    assert learnrank37.features(c["query"], changed, s) == learnrank37.features(
        c["query"], c["items"], s
    )


def test_empty_query_stable():
    rows = [dict(title="Gadget")]
    assert all(
        math.isfinite(x)
        for x in learnrank37.features("the", rows, rank37.rank("the", rows, dense=False))[0]
    )


@pytest.mark.parametrize("invalid", ["query", "empty", "item", "label", "missing"])
def test_invalid_inputs(invalid):
    data, labels = groups()
    if invalid == "query":
        labels["foo"] = labels["0"]
    if invalid == "empty":
        labels = {k: dict.fromkeys(v, "E") for k, v in labels.items()}
    if invalid == "item":
        labels["2"].pop("p0")
    if invalid == "label":
        labels["1"]["p2"] = "?"
    if invalid == "missing":
        data[0][1].pop()
    with pytest.raises(ValueError):
        learnrank37.comparisons(data, labels)


def test_score_validates_sets():
    data, labels = groups()
    c, s, _ = data[0]
    truth = labels[c["id"]]
    orders = {arm: list(truth) for arm in confirm37.ARMS}
    with pytest.raises(ValueError):
        confirm37.evaluate(c, {}, orders)
    changed = copy.deepcopy(orders)
    changed["bm25"].pop()
    with pytest.raises(ValueError):
        confirm37.evaluate(c, truth, changed)
    with pytest.raises(ValueError):
        learnrank37.order(dict(cosine=1.0), [[1.0]])
    s[0]["semantic"] = float("inf")
    with pytest.raises(ValueError):
        learnrank37.features(c["query"], c["items"], s)


def test_skipped_pages_stay_unreachable(monkeypatch):
    c = dict(id="q", query="lens", items=[dict(title="item", id=str(i)) for i in range(19)])
    labels = {"q": {str(i): ("E" if i == 18 else "I") for i in range(19)}}
    predictions = iter([False, True])
    monkeypatch.setattr(
        confirm37.yield37, "forecast", lambda *a, **kw: dict(value=0.1, allow=next(predictions))
    )
    data = confirm37.opportunity([c], labels)
    assert (data["n"], data["skipped"], data["useful_skipped"], data["skipped_e"]) == (2, 2, 1, 1)


def test_cache_split_validation(tmp_path):
    with pytest.raises(ValueError):
        cache37.cache(tmp_path, "test")
    (tmp_path / "confirm").mkdir()
    (tmp_path / "confirm" / "test.jsonl").write_text("{}\n")
    with pytest.raises(ValueError):
        cache37.cache(tmp_path, "confirm", offline=True)
