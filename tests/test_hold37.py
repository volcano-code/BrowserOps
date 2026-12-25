"""Blind extension split and immutable archive tests with invented query groups."""

import hashlib
import json
from copy import deepcopy

import pytest

from evals.miniwob import esci37 as base
from evals.miniwob import hold37 as hold


def pools(n=220):
    return [("train", i) for i in range(300)] + [("test", i + 900) for i in range(n)]


def test_exact_suffix_ignores_reordering_and_duplicate_query_rows():
    rows = pools()
    main = base.reserve(rows)
    previous = deepcopy(main)
    ext = hold.reserve(rows[::-1] + rows[::7], main)
    assert previous == main
    assert ext["excluded"] == main["ids"]
    assert (ext["first_position"], ext["last_position"]) == (33, 160)
    ordered = sorted(
        (str(i) for split, i in rows if split == "test"),
        key=lambda uid: hashlib.sha256(("BrowserOps-R37-query:" + uid).encode()).digest(),
    )
    assert main["ids"]["test"] == ordered[:32]
    assert ext["ids"] == {"test": ordered[32:160]}
    assert not set(ext["ids"]["test"]) & set(main["ids"]["train"] + main["ids"]["test"])


@pytest.mark.parametrize("split", ["train", "test"])
def test_mismatched_previous_reservation_fails(split):
    rows = pools()
    main = base.reserve(rows)
    main["ids"][split].reverse()
    with pytest.raises(ValueError, match="primary"):
        hold.reserve(rows, main)


def test_no_replacement_or_wraparound_if_not_enough_queries():
    rows = pools(159)
    with pytest.raises(ValueError, match="incomplete"):
        hold.reserve(rows, base.reserve(rows))


def test_check_main_integrity_before_loading_queries(tmp_path, monkeypatch):
    files = {"reservation.json": b"{}", "train.jsonl": b"train", "test.jsonl": b"test"}
    manifest = dict(sha256={k: base.frozen(tmp_path / k, v) for k, v in files.items()})
    digest = base.frozen(tmp_path / "manifest.json", base.encode(manifest))
    monkeypatch.setattr(hold, "PRIMARY", digest)
    assert hold.primary(tmp_path) == {}
    (tmp_path / "test.jsonl").write_bytes(b"changed")
    with pytest.raises(ValueError, match="primary data"):
        hold.primary(tmp_path)
    (tmp_path / "manifest.json").write_bytes(b"changed")
    with pytest.raises(ValueError, match="manifest"):
        hold.primary(tmp_path)


def fake(uid, text):
    return dict(id=uid, query=text, items=[dict(id="A")])


@pytest.mark.parametrize("uid,text", [("7", "pencil"), ("8", "  Blue\t  pen")])
def test_overlap_rejected_even_when_text_or_id_changes(uid, text):
    with pytest.raises(ValueError, match="overlaps"):
        hold.overlap([fake(uid, text)], [fake("7", "blue pen")])


def test_complete_panel_and_rebuild(tmp_path):
    main = tmp_path / "primary"
    main.mkdir()
    rows = pools(160)
    allocation = base.reserve(rows)
    extension = hold.reserve(rows, allocation)
    for split, ids in allocation["ids"].items():
        base.frozen(main / f"{split}.jsonl", b"".join(base.encode(fake(i, i)) for i in ids))
    base.frozen(tmp_path / "reservation.json", base.encode(extension))
    cases = [fake(i, i) for i in extension["ids"]["test"]]
    panel = (cases, {r["id"]: {"A": "I"} for r in cases})
    summary = hold.save(tmp_path, extension, panel, main, "mock")
    assert summary == hold.save(tmp_path, extension, panel, main, "mock")
    assert summary["shared_product_ids"] == {"train": 1, "test": 1}
    assert summary["shared_query_ids"] == summary["shared_normalized_queries"] == 0
    for name, digest in summary["sha256"].items():
        assert base.digest(tmp_path / name) == digest
    payload = [json.loads(line) for line in (tmp_path / "test.jsonl").read_bytes().splitlines()]
    assert payload == cases
    with pytest.raises(ValueError, match="selection"):
        hold.save(tmp_path, extension, (cases[::-1], panel[1]), main, "mock")
    (main / "test.jsonl").write_bytes(b"")
    with pytest.raises(ValueError, match="excluded"):
        hold.save(tmp_path, extension, panel, main, "mock")
