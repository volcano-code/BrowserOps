"""Identity requests and reporting modifiers should remain distinct."""

from pathlib import Path

import pytest

from evals.miniwob import ask38, clarify38, intent38, planning35


@pytest.mark.parametrize(
    "wording",
    [
        "Return matching links",
        "Give all matching product URLs",
        "List each matching result",
        "submit the matching offer",
        "Include only matching listings",
        "REPORT ANY MATCHING URL",
    ],
)
def test_identity(wording):
    text = f"Find the same item. {wording}."
    new = intent38.canonicalize(text)
    assert planning35.relation_of(text, "same", True) == "compatible"
    assert planning35.relation_of(new, "same", True) == "same"
    assert intent38.canonicalize(new) == new


@pytest.mark.parametrize(
    "text",
    [
        "Find same product. List matching batteries.",
        "Same product with matching charger. Return links.",
        "Return matching product links.",
        "Find matching accessories compatible with this item. Provide matching URLs.",
        "Return matching results for a substitute.",
        "Give matching URLs for this https://example.test/identical/reference",
        "Find the same item. Provide matching item codes.",
        "Report the same product with matching color.",
    ],
)
def test_other_usage(text):
    assert intent38.canonicalize(text) == text


def test_reference_and_interface():
    url = "http://localhost:18081/product/test-matching-id"
    raw = f"Find the identical product to {url}. Return all matching links."
    assert ask38.prepare(raw) == (raw, raw)
    assert ask38.prepare(raw, True) == (raw, raw.replace(" matching ", " qualifying "))
    with pytest.raises(ValueError):
        ask38.prepare(raw.replace("18081", "18085"), True)


def test_mixed_task_retains_compatibility():
    raw = "Find a charger compatible with the same product. Report matching results."
    assert planning35.relation_of(intent38.canonicalize(raw), "same", True) == "compatible"


@pytest.mark.parametrize("mode", ["no_controls", "normalized", "original"])
def test_wrong_assignment(tmp_path: Path, mode):
    path = tmp_path / "third"
    path.mkdir()
    for f in clarify38.LOCK:
        (path / f).write_text("[]")
    with pytest.raises(ValueError):
        clarify38.load(tmp_path, mode)
