"""Synthetic examples for evidence, mode precedence and selection."""

import json

import pytest

from evals.miniwob import semantics36 as policy


def product(title, price="100", url="target"):
    return dict(title=title, price=price, url=url)


@pytest.mark.parametrize(
    ("text", "mode"),
    [
        ("All offers for the largest SSD", "all"),
        ("Find the cheapest kit with 16 GB per stick", "lowest"),
        ("Find the cheapest screen for each size", "lowest_per_group"),
        ("The least expensive item per color", "lowest_per_group"),
        ("All matching offers, preferably cheap", "all"),
        ("An alternative with identical dimensions", "all"),
        ("Get the lowest-cost graphics card", "lowest"),
        ("Give offers for this device http://market/cheapest", "all"),
        ("I want 100 MB per second", "all"),
    ],
)
def test_mode(text, mode):
    assert policy.decide_mode(text, "lowest_per_group") == mode


@pytest.mark.parametrize(
    ("goal", "source", "offer", "status"),
    [
        ("Compatible CPU for my motherboard", "AM5 board DDR5", "AM5 CPU with cooler", "supported"),
        ("Compatible CPU for my motherboard", "AM5 board DDR5", "AM5 motherboard DDR5", "conflict"),
        ("Compatible CPU for my motherboard", "AM5 board DDR5", "AM4 processor DDR5", "conflict"),
        ("Compatible CPU for my motherboard", "AM5 board DDR5", "DDR5 CPU", "unknown"),
        (
            "HDMI cable to connect my display",
            "DDR6 GPU HDMI",
            "DDR6 graphics card HDMI",
            "conflict",
        ),
        ("USB-C to HDMI adapter", "Laptop USB-C", "HDMI to USB-C adapter", "conflict"),
        ("USB-C to HDMI adapter", "Laptop USB-C", "USB-C to HDMI adapter", "supported"),
        ("HDMI cable", "Monitor HDMI", "VGA cable", "unknown"),
        ("A drive for backup", "2TB SSD", "1TB SSD", "conflict"),
        ("A portable SSD for backup", "2TB SSD", "Portable 4TB SSD", "supported"),
        ("Find 32 GB RAM sticks", "Motherboard DDR5", "DDR5 RAM kit 2 x 16GB", "conflict"),
        ("Find 32 GB RAM sticks", "Motherboard DDR5", "DDR5 RAM kit 32GB x 2", "supported"),
        ("Find 32 GB RAM sticks", "Motherboard DDR5", "DDR4 RAM kit 32GB x 2", "conflict"),
        ("Find a suitable cable", "DisplayPort monitor", "HDMI cable", "unknown"),
        ("Find a compatible SSD", "M.2 SATA motherboard", "M.2 NVMe SSD", "unknown"),
    ],
)
def test_fit(goal, source, offer, status):
    check = policy.assess(goal, "compatible", [product(source, url="origin")], product(offer))
    assert check["status"] == status, check
    json.dumps(check)


@pytest.mark.parametrize(
    ("task", "title", "status"),
    [
        ("Find 16 GB RAM modules", "32 GB DDR5 (2 × 16GB)", "supported"),
        ("Find 32 GB RAM", "32 GB DDR5 (2 × 16GB)", "supported"),
        ("Find 32 GB RAM modules", "32 GB DDR5 (2 × 16GB)", "conflict"),
        ("Find a 1 TB SSD, preferably white", "Black 1TB SSD", "supported"),
        ("Find a 1 TB SSD under €100", "Black 1TB SSD", "conflict"),
        ("Find a 1 TB SSD up to €100", "Black 1TB SSD", "supported"),
        ("Find 1 TB SSD", "2 TB SSD", "conflict"),
        ("Get USB-C to HDMI converter", "HDMI to USB-C converter", "conflict"),
    ],
)
def test_direct(task, title, status):
    assert policy.assess(task, "direct", [], product(title))["status"] == status


def test_substitute_dimension():
    task = "Alternative monitor of the same size"
    ref = product('28" display', url="origin")
    assert (
        policy.assess(task, "substitute", [ref], product("24 inch monitor"))["status"] == "conflict"
    )
    assert policy.assess(task, "substitute", [ref], product("28″ monitor"))["status"] == "supported"
    assert policy.assess(task, "substitute", [ref], ref)["status"] == "conflict"


def test_multi_reference_conflict():
    refs = [product("DDR4 board", url="origin"), product("DDR5 board", url="origin2")]
    assert (
        policy.assess("RAM for this system", "compatible", refs, product("DDR5 RAM"))["status"]
        == "conflict"
    )


def run(task, items, marks=None):
    offers = {k: product(t, p, k) for k, t, p in items}
    checks = {k: policy.assess(task, "direct", [], item) for k, item in offers.items()}
    return policy.resolve(
        task, policy.decide_mode(task, "all"), offers, marks or dict.fromkeys(offers, "+"), checks
    )


def test_select_only_extreme_then_compare_tied_prices():
    data = [
        ("a", "1TB SSD", "25"),
        ("b", "4TB SSD", "60"),
        ("c", "4TB SSD", "60.0"),
        ("d", "4TB SSD", "65"),
    ]
    urls, log = run("Cheapest of the largest SSDs", data)
    assert urls == log["selected"] == ["b", "c"]
    assert set(log["rejected"]) == {"a", "d"}
    assert run("All offers for the largest SSD", data)[0] == ["b", "c", "d"]
    assert run("Cheapest SSD for each capacity", data)[0] == ["a", "b", "c"]
    json.dumps(log)


@pytest.mark.parametrize("invalid", ["NaN", "Infinity", "-1", "", None])
def test_price_validity(invalid):
    assert run("Cheapest monitor", [("a", "Monitor", invalid), ("b", "Monitor", "120")])[0] == ["b"]


def test_unavailable_nongrounded_and_conflicting_items():
    checks = {"a": dict(status="conflict"), "b": dict(status="supported")}
    offers = {k: product("Cable", url=k) for k in "abc"}
    urls, log = policy.resolve("Cable", "all", offers, dict.fromkeys("abcd", "+"), checks)
    assert urls == ["b"] and set(log["rejected"]) == {"a", "c"}


def test_model_group_requires_evidence():
    assert not run("Cheapest per brand", [("a", "plain keyboard", "13")], {"a": "Imaginary"})[0]
    assert run("Cheapest per brand", [("a", "Acme keyboard", "13")], {"a": "Acme"})[0] == ["a"]


@pytest.mark.parametrize(
    ("goal", "title", "status"),
    [
        ("A 3 m cable", "HDMI cable 300 cm", "supported"),
        ("A cable over 3 m", "HDMI cable 300 cm", "conflict"),
        ("A keyboard with at least 3200 mAh", "Battery keyboard 4000 mAh", "supported"),
        ("Monitor at least 27 inches", "25″ flat screen", "conflict"),
        ("Find cameras with at least 30 MP", "18 MP camera", "conflict"),
        ("Get at least 16 GB per module", "64 GB DDR4 2 x 32GB", "supported"),
        ("Buy a 27 inch display", "Display", "unknown"),
    ],
)
def test_scalar(goal, title, status):
    verdict = policy.assess(goal, "direct", [], product(title))
    assert verdict["status"] == status, verdict


def test_ambiguous_numbers_and_unknown_status():
    result = policy.assess("A monitor at 120 Hz", "direct", [], product("Monitor 60 Hz / 120 Hz"))
    assert result["status"] == "unknown"


def test_missing_record_cannot_authorize():
    result = policy.resolve("All", "all", {"x": product("Laptop")}, {"x": "+"}, {})
    assert result[0] == []


def test_duplicate_references():
    offers = {"a": product("Phone"), "b": product("Phone")}
    checks = {k: dict(status="supported") for k in offers}
    result = policy.resolve("All offers", "all", offers, dict.fromkeys(offers, "+"), checks)
    assert result[0] == ["target"] and result[1]["rejected"] == {"b": "duplicate URL"}


@pytest.mark.parametrize(
    ("goal", "offer", "status"),
    [
        ("SSD with 1 TB or more", "2TB SSD", "supported"),
        ("RAM 16 GB or less", "32 GB RAM", "conflict"),
        ("A monitor 24 inches or larger", "27″ monitor", "supported"),
    ],
)
def test_suffix_bound(goal, offer, status):
    assert policy.assess(goal, "direct", [], product(offer))["status"] == status
