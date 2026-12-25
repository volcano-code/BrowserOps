"""Validate the second entity draw on synthetic pairs without trial evidence."""

from pathlib import Path

import pytest

from evals.miniwob import native35
from evals.miniwob import next38 as n
from evals.miniwob import wdc38 as w


def rows() -> list[dict]:
    return [
        dict(id=i, cluster_id=i // 2, label=i // 2, unseen=True, title=f"item {i}")
        for i in range(240)
    ]


def test_next_distinct_entities_in_frozen_order():
    data = rows()
    first, answers, _ = w._sample(data)
    tasks, gold = n.sample(data, first, answers)
    assert n.sample(data[::-1], first, answers) == (tasks, gold)
    assert [task["id"] for task in tasks] == ["w05", "w06", "w07", "w08"]
    assert all(task["family"] == "wdc" for task in tasks)
    original = n._pairs(first, answers)
    assert not n._pairs(tasks, gold) & original
    ids = {w._url(r["id"]): r["cluster_id"] for r in data}
    taken = {ids[u] for u in original}
    assert len(taken) == 4
    for shop, task in enumerate(tasks, 1):
        candidates = [
            r["id"]
            for r in data
            if r["cluster_id"] not in taken
            and w._shop(r["id"]) == shop
            and w._shop(r["id"] ^ 1) != shop
        ]
        selected = min(candidates, key=lambda i: w._key("reference", i))
        assert native35.references(task["goal"]) == [w._url(selected)]
        assert gold[task["id"]] == [w._url(selected ^ 1)]
        taken.add(ids[w._url(selected)])
    assert len(taken) == 8


@pytest.mark.parametrize("part", ["goal", "gold", "assignment"])
def test_refuse_changed_primary_draw(part):
    data = rows()
    first, answers, _ = w._sample(data)
    if part == "goal":
        first[0]["goal"] += " changed"
    if part == "gold":
        answers["w01"] = ["invented"]
    if part == "assignment":
        first.reverse()
    with pytest.raises(ValueError, match="primary"):
        n.sample(data, first, answers)


@pytest.mark.parametrize("bad", ["duplicate", "same_shop", "many", "empty", "leak"])
def test_invalid_pairs(bad):
    tasks, gold, _ = w._sample(rows())
    if bad == "duplicate":
        gold["w01"] = gold["w02"]
    elif bad == "same_shop":
        gold["w01"] = native35.references(tasks[0]["goal"])
    elif bad == "many":
        gold["w01"] += gold["w02"]
    elif bad == "empty":
        del gold["w01"]
    else:
        tasks[0]["goal"] += gold["w01"][0]
    with pytest.raises(ValueError):
        n._pairs(tasks, gold)


def fixtures(tmp_path: Path, monkeypatch):
    data = rows()
    first, answers, _ = w._sample(data)
    tasks, gold = n.sample(data, first, answers)
    path = tmp_path / "extra"
    path.mkdir()
    monkeypatch.setattr(w, "load", lambda root: (first, answers))
    for name, value in [("tasks.json", tasks), ("gold.json", gold)]:
        blob = w._encode(value)
        monkeypatch.setitem(n.FILES, name, w._digest(blob))
        (path / name).write_bytes(blob)
    return path, tasks, gold


@pytest.mark.parametrize("file", ["tasks.json", "gold.json"])
def test_frozen_inputs(tmp_path, monkeypatch, file):
    path, tasks, gold = fixtures(tmp_path, monkeypatch)
    assert n.load(path) == (tasks, gold)
    (path / file).write_bytes(b"[]")
    with pytest.raises(ValueError, match="unrecognized"):
        n.load(path)


def test_session_binds_case_and_original_catalogue(tmp_path, monkeypatch):
    path, tasks, gold = fixtures(tmp_path, monkeypatch)
    products = w._products(rows())

    def read(root):
        assert root == path.parent / "wdc"
        return products

    monkeypatch.setattr(w, "_catalogue", read)
    session = n.Session(path, tasks[0], gold["w05"])
    assert session.storefront.catalogue == products
    assert session.goal == tasks[0]["goal"]
    assert session.trace == []
    assert n.Session._route is w.Session._route
    assert n.Session.submit is w.Session.submit
    with pytest.raises(ValueError, match="unbound"):
        n.Session(path, tasks[0], gold["w06"])
    with pytest.raises(ValueError, match="unbound"):
        n.Session(path, dict(tasks[0], goal="different"), gold["w05"])
    del products[gold["w08"][0]]
    with pytest.raises(ValueError, match="missing WDC"):
        n.Session(path, tasks[0], gold["w05"])


def test_corrupt_source_refused(tmp_path):
    src = tmp_path / "bad.zip"
    src.write_bytes(b"")
    with pytest.raises(ValueError, match="unexpected WDC archive"):
        n.build(src, tmp_path / "extra")
    assert not (tmp_path / "extra").exists()
