from pathlib import Path

import pytest

from evals.miniwob import audit39, quality39, supplement39


@pytest.mark.parametrize(
    "title,expected",
    [
        ("Akasa Mini ITX Case for LGA1700", False),
        ("AM5 Motherboard Cooler", False),
        ("AMD B550, AM4, ATX, 4 DDR4", True),
        ("DDR5 Motherboard AM5", True),
        ("AM5 ATX", False),
        ("ATX motherboard enclosure", False),
    ],
)
def test_reference_role(title, expected):
    assert quality39.board_title(title) is expected


def test_changed_training_input(tmp_path: Path):
    path = tmp_path / "train.json"
    path.write_text("{}")
    with pytest.raises(ValueError, match="unregistered"):
        audit39.training(path)


def test_supplement_separate():
    assert quality39.panel39.LOCK != supplement39.LOCK
    assert set(supplement39.ARMS) < set(audit39.ARMS)


def test_no_probes():
    assert not audit39.evaluate([], {})["brier"]
