"""Dataset host test cases use synthetic data. No network or model is needed."""

import hashlib
import json
from pathlib import Path

import pytest

from evals.miniwob import esci37 as esci


def pools():
    return [("train", i) for i in range(300)] + [("test", i) for i in range(301, 400)]


def test_reservation_depends_only_on_query_ids():
    rows = pools()
    locked = esci.reserve(rows)
    assert locked == esci.reserve(rows[::-1] + rows[::2])
    assert locked["pools"] == {"train": 300, "test": 99}
    for split, n in (("train", 256), ("test", 32)):
        ids = [str(uid) for group, uid in rows if group == split]
        ids.sort(key=lambda uid: hashlib.sha256(b"BrowserOps-R37-query:" + uid.encode()).digest())
        assert locked["ids"][split] == ids[:n]


@pytest.mark.parametrize(
    "rows", [[], pools() + [("test", 15)], [("test", -1)], [("dev", 0)], [("train", None)]]
)
def test_fail_on_overlap_incomplete_or_invalid_pool(rows):
    with pytest.raises(ValueError):
        esci.reserve(rows)


ROWS = [
    (4, "pens", "a", "Red pen", "  ", "ink\nrefill", " Pen  Inc ", "E"),
    (4, "pens", "b", "Blue\tpen", "0" * 600, "ink", None, "S"),
    (7, "pads", "c", "Pad", None, None, None, "I"),
    (7, "pads", "a", "Red pen", "  ", "ink\nrefill", " Pen  Inc ", "C"),
]


def test_all_candidates_preserved_in_blind_order_with_separate_judgements():
    inputs, truth = esci.render(["7", "4"], ROWS)
    assert [row["id"] for row in inputs] == ["7", "4"]
    assert truth == {"7": {"c": "I", "a": "C"}, "4": {"a": "E", "b": "S"}}
    assert inputs == esci.render(["7", "4"], [r[:-1] + ("I",) for r in ROWS[::-1]])[0]
    for row in inputs:
        assert set(row) == {"id", "query", "items"}
        query_id = row["id"]
        expected = sorted(
            truth[query_id], key=lambda pid, q=query_id: esci.key(f"BrowserOps-R37-item:{q}:{pid}")
        )
        assert [x["id"] for x in row["items"]] == expected
    details = {x["id"]: x for x in inputs[1]["items"]}
    assert details["a"] == dict(id="a", title="Red pen", description="ink refill", brand="Pen Inc")
    assert details["b"] == dict(id="b", title="Blue pen", description="0" * 500, brand="")


@pytest.mark.parametrize(
    "rows",
    [
        ROWS + ROWS[:1],
        ROWS[:2],
        [ROWS[0][:-1] + ("?",)] + ROWS[1:],
        [(9,) + ROWS[0][1:]] + ROWS[1:],
        [(4, "unknown") + ROWS[0][2:]] + ROWS[1:],
        [ROWS[0][:3] + (None,) + ROWS[0][4:]] + ROWS[1:],
    ],
)
def test_preserve_full_groups_or_reject(rows):
    with pytest.raises(ValueError):
        esci.render(["7", "4"], rows)


def test_identical_rebuild_and_tamper_detection(tmp_path: Path):
    esci.frozen(tmp_path / "reservation.json", esci.encode(dict(ids=["4", "7"])))
    panels = {"test": esci.render(["4"], ROWS[:2]), "train": esci.render(["7"], ROWS[2:])}
    manifest = esci.save(tmp_path, panels, "test")
    assert esci.save(tmp_path, panels, "test") == manifest
    assert manifest["shared_product_ids"] == 1
    assert manifest["shared_normalized_queries"] == 0
    assert json.loads((tmp_path / "test.jsonl").read_bytes()) == panels["test"][0][0]
    assert json.loads((tmp_path / "test-labels.json").read_bytes()) == panels["test"][1]
    for name, sha in manifest["sha256"].items():
        assert hashlib.sha256((tmp_path / name).read_bytes()).hexdigest() == sha
    dest = tmp_path / "test.jsonl"
    dest.write_bytes(b"tampered")
    with pytest.raises(ValueError, match="conflicting"):
        esci.save(tmp_path, panels, "test")
    assert dest.read_bytes() == b"tampered"


def test_source_validation_precedes_parsing(tmp_path: Path):
    with pytest.raises(FileNotFoundError):
        esci.source(tmp_path, "examples", download=False)
    (tmp_path / "shopping_queries_dataset_examples.parquet").write_bytes(b"not parquet")
    with pytest.raises(ValueError, match="digest mismatch"):
        esci.source(tmp_path, "examples", download=False)
