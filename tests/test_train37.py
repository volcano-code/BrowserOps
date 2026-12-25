"""Synthetic training fixtures; no downloaded benchmark data or inference needed."""

import json
import math
import sys
from copy import deepcopy

import pytest

from evals.miniwob import train37 as t
from evals.miniwob import yield37 as y


def listing(*urls, term="marker", page=False, shop=1, has_next=True):
    return dict(
        action="next_page" if page else "search",
        items=[dict(url=u) for u in urls],
        query=term,
        shop=shop,
        has_next=has_next,
    )


def test_labels_only_credit_novel_correct_urls_on_the_next_page():
    frames = [
        listing("A"),
        listing("A", "B", page=True),
        dict(action="inspect", item=dict(url="A")),
        listing("D", shop=2),
        listing("C", "D", term="pen"),
    ]
    samples = list(t.probes(frames, {"A", "C", "D"}, "task"))
    assert [s["gain"] for s in samples] == [0, 1]
    assert [s["at"] for s in samples] == [1, 4]
    assert [s["move"] for s in samples] == ["next_page", "retry"]
    assert samples[-1]["before"] == "marker"


def test_label_changes_do_not_change_features():
    a = [listing("A"), listing("B", page=True)]
    b = [listing("A"), listing("C", "D", page=True)]
    s1, s2 = (next(t.probes(f, {"B"}, "task")) for f in (a, b))
    assert s1["features"] == s2["features"]
    assert s1["gain"] == 1 and s2["gain"] == 0


@pytest.mark.parametrize(
    "frames",
    [
        [listing(page=True)],
        [listing(has_next=False), listing(page=True)],
        [listing(), listing(page=True, term="pencil")],
    ],
)
def test_unobserved_page_turn_rejected(frames):
    with pytest.raises(ValueError, match="continuation"):
        list(t.probes(frames, set(), "task"))


def test_require_registered_source_manifests(tmp_path):
    folder = tmp_path / next(iter(t.SOURCES))
    folder.mkdir()
    (folder / "SHA256SUMS").write_text("unexpected")
    with pytest.raises(ValueError, match="manifest"):
        t.historical(tmp_path)


def test_verify_data_against_pinned_manifest(tmp_path):
    (tmp_path / "sample").write_text("{}")
    with pytest.raises(ValueError, match="checksum"):
        t._verified(tmp_path, "sample", {"sample": "x"})


def sample(task, gain, **fields) -> dict:
    return dict(task=task, gain=gain, features={**dict.fromkeys(y.MALL_FIELDS, 0.0), **fields})


def test_known_intercept_only_fit():
    data = [sample("a", 1)] + [sample("b", 0)] * 3
    model = t.fit(data)
    assert model["threshold"] == 0.25
    assert model["intercept"] == pytest.approx(-math.log(3))
    assert set(model["weights"].values()) == {0}


def test_regularized_solution_finite_and_stationary_on_separable_data():
    data = [sample("a", 1, page=1)] * 16 + [sample("b", 0)] * 16
    model = t.fit(data)
    slope = model["weights"]["page"]
    score = y.predict(model, data[0]["features"])
    assert 0 < slope < 10 and 0.5 < score < 1
    assert 16 * (score - 1) + slope * t.RIDGE == pytest.approx(0, abs=1e-8)


@pytest.mark.parametrize(
    "data",
    [[], [sample("a", 1)], [sample("a", 2)], [sample("a", 0, leak=1)], [sample("a", 0, page=-1)]],
)
def test_bad_training_rows(data):
    with pytest.raises(ValueError):
        t.fit(data)


def test_crossfit_excludes_whole_task_and_recomputes_prior():
    data = [
        sample("a", 1),
        sample("a", 1),
        sample("b", 0),
        sample("b", 1),
        sample("c", 0),
    ]
    scores = t.crossfit(data, "webmall")
    assert len(scores) == len(data)
    assert len({r["fold"] for r in scores}) == 3
    for task in {"a", "b", "c"}:
        rows = [r for r in scores if r["task"] == task]
        assert len({r["fold"] for r in rows}) == 1
        train = [r for r in data if r["task"] != task]
        rate = sum(r["gain"] for r in train) / len(train)
        assert rows[0]["prior"] == rows[0]["prediction"] == pytest.approx(rate)


def data_esci(n=6):
    rows = []
    labels = {}
    for i in range(n):
        task = str(i)
        items = [dict(id=str(j), title="pen" if i % 2 else "book") for j in range(17)]
        rows.append(dict(id=task, query="pen", items=items))
        labels[task] = {p["id"]: "E" if p["id"] == str(8 if i % 2 else 16) else "I" for p in items}
    return rows, labels


def test_esci_pagination_never_uses_unseen_titles():
    rows, labels = data_esci(1)
    original = t.esci_samples(rows, labels)
    rows[0]["items"][8]["title"] = "pen"
    labels["0"]["8"] = "E"
    revised = t.esci_samples(rows, labels)
    assert [r["at"] for r in original] == [2, 3]
    assert [r["gain"] for r in original] == [0, 1]
    assert [r["gain"] for r in revised] == [1, 1]
    assert original[0]["features"] == revised[0]["features"]
    assert original[1]["features"] != revised[1]["features"]


@pytest.mark.parametrize("change", ["bad_label", "duplicate_item", "query", "product"])
def test_esci_rejects_invalid_grouping(change):
    rows, labels = data_esci(1)
    if change == "bad_label":
        labels["0"]["1"] = "X"
    elif change == "duplicate_item":
        rows[0]["items"].append(rows[0]["items"][0])
    elif change == "query":
        rows.append(deepcopy(rows[0]))
    else:
        labels["0"].pop("2")
    with pytest.raises(ValueError):
        t.esci_samples(rows, labels)


def test_tuning_cannot_credit_unreachable_pages():
    scores = [
        dict(task="a", at=2, gain=0, prediction=0.2),
        dict(task="a", at=3, gain=1, prediction=0.9),
        dict(task="b", at=2, gain=0, prediction=0.1),
    ]
    assert t.tune(scores[::-1]) == dict(pages=2, useful=1, threshold=0.2, target=0.95)


def test_cli_only_reads_training_files_and_produces_reusable_model(tmp_path, monkeypatch):
    rows, labels = data_esci()
    (tmp_path / "train.jsonl").write_text("\n".join(json.dumps(r) for r in rows))
    (tmp_path / "train-labels.json").write_text(json.dumps(labels))
    monkeypatch.setattr(sys, "argv", ["train37", "esci", str(tmp_path), str(tmp_path)])
    t.main()
    model = json.loads((tmp_path / "esci.json").read_text())
    info = json.loads((tmp_path / "esci-audit.json").read_text())
    assert info["summary"]["n"] == 12 and info["summary"]["folds"] == 5
    assert info["summary"]["tuning"]["useful"] == 6
    assert model == t.fit_esci(rows, labels)
    with pytest.raises(FileExistsError):
        t.main()
