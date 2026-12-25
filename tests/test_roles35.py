import json

import pytest

from evals.miniwob import roles35


def item(title, price="100"):
    return dict(title=title, url="private-" + title, price=price)


@pytest.mark.parametrize(
    ("query", "source", "title", "reason"),
    [
        (
            "Compatible processors for this board",
            "Workstation ATX",
            "Micro-ATX Workstation",
            "board",
        ),
        ("Find an HDMI cable", "PCIe card", "Graphics card with HDMI", "cable"),
        ("Find HDMI cables", "Board", "HDMI cable 2m", ""),
        ("64 GB RAM modules", "DDR5 board", "64GB kit 2×32GB DDR5", "per-module"),
        ("32 GB memory sticks", "DDR4 board", "64 GB (32 GB x 2)", ""),
        ("Alternate display of identical size", "Monitor 28″", "Monitor 24 inch", "screen"),
        ("same screen size", "Screen 32″", 'Screen 32.0"', ""),
        ("External drive for backup", "2TB SSD", "Portable 1TB storage", "capacity"),
        ("External drive for backup", "1TB HDD", "2TB internal SATA HDD", "external"),
        ("External drive for backup", "1TB HDD", "Portable 2TB drive", ""),
    ],
)
def test_relation_roles(query, source, title, reason):
    actual = roles35.blockers(query, item(source), item(title))
    if reason:
        assert any(reason in msg for msg in actual)
    else:
        assert not actual


def approve(req, *args):
    data = json.loads(req.messages[1]["content"])
    assert "private-" not in str(data)
    assert set(data) == {"task", "reference", "relation", "offers"}
    return dict.fromkeys(data["offers"], True)


def test_price_tie_bound_and_mode():
    src = item("SSD 100 GB")
    offers = {
        str(i): item(f"portable {i} SSD 200 GB", price)
        for i, price in enumerate(["150", "120", "120", "111"])
    }
    result = roles35.review("Cheapest replacement over €115", [src], offers, "substitute", approve)
    assert result["mode"] == "lowest"
    assert result["selected"] == [offers["1"]["url"], offers["2"]["url"]]
    assert result["blocked"] == {"3": ["price_bound"]}


def test_block_device_itself():
    src = item("4TB external SSD")
    result = roles35.review(
        "Compatible drive", [src], {"r": src}, "compatible", lambda *_: pytest.fail()
    )
    assert result["state"] == "empty" and result["selected"] == []


def test_group_comparison_unsupported():
    with pytest.raises(ValueError, match="price mode"):
        roles35.review("lowest priced model per color", [], {}, "substitute", approve)


def test_abstain_on_invalid_response():
    def invalid(*args):
        raise ValueError("invalid model response")

    src = item("Board AM5")
    result = roles35.review(
        "Choose compatible CPUs", [src], {"r1": item("CPU AM5")}, "compatible", invalid
    )
    assert result["state"] == "invalid" and not result["selected"]
