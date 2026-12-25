"""Fabricated products for evidence and relation tests. No benchmark dependency."""

import json

import pytest

from evals.miniwob.attributes35 import compare, extract


def item(title, description=""):
    return {
        "title": title,
        "description": description,
        "url": "http://localhost:18083/product/slot-am9-888gb-5ghz-white/",
    }


def test_extract_fields_from_visible_sources_only():
    attrs = extract(
        item("Vela XZ-772 SSD 2 TB NVMe PCIe4 M.2 2280", "Read up to 7 GB/s, write 5600 MB/s. Grey")
    )
    assert attrs["model"] == ["xz772"]
    assert attrs["capacity_gb"] == [2000]
    assert {"pcie", "nvme"} <= set(attrs["interface"])
    assert attrs["read_mbs"] == [7000] and attrs["write_mbs"] == [5600]
    assert attrs["source"]["model"] == "title"
    assert attrs["source"]["write_mbs"] == "description"
    assert attrs["color"] == ["gray"]
    assert "localhost" not in json.dumps(attrs)
    assert "socket" not in attrs
    assert not extract(item("https://test/125GB"))


@pytest.mark.parametrize(
    "text,expected",
    [
        ("Memory DDR-4 2 x 8GB", [16]),
        ("1,5TB SSD", [1500]),
        ("16GB x 2 DDR5", [32]),
        ("SSD 2 TB / 1 TB", [1000, 2000]),
        ("1 GB/s, up to 15Gbps", None),
        ("Drive 4TB SSD, 128MB cache", [4000]),
        ("SSD 1TB 6 GB/s SATA", [1000]),
    ],
)
def test_capacity(text, expected):
    assert extract(item(text)).get("capacity_gb") == expected


def test_specs_ignore_hyperlinks_and_shipping_strings():
    assert extract(item("", "Follow http://shop.test/500gb-300MB-4-5GHz")) == {}
    assert extract(item("2x16GB DDR5 5600MHz"))["clock_mhz"] == [5600]
    assert extract(item("CPU 3.6 GHz LGA 1900"))["clock_mhz"] == [3600]


@pytest.mark.parametrize(
    "unit,fmt",
    [
        ("R/W 4200/3800 MB/s", (4200, 3800)),
        ("read/write: 4.2 GB/s / 3.8 GB/s", (4200, 3800)),
        ("Sequential read 4200 MB/s • Sequential write 3800 MB/s", (4200, 3800)),
        ("4200 MB/s read, 3800 MB/s write", (4200, 3800)),
    ],
)
def test_performance(unit, fmt):
    result = extract(item(unit))
    assert result["read_mbs"] == [fmt[0]] and result["write_mbs"] == [fmt[1]]


@pytest.mark.parametrize(
    "reference,goal,offer,status",
    [
        ("Motherboard, socket LGA-1866", "compatible CPU", "CPU LGA1866", "supported"),
        ("Motherboard, socket LGA-1866", "compatible CPU", "CPU LGA 1700", "conflict"),
        ("Socket AM5 motherboard", "compatible CPU", "CPU 12-core", "unknown"),
        ("Socket AM5 motherboard", "compatible CPU", "Motherboard AM5", "conflict"),
        ("Motherboard AM5 DDR5", "compatible RAM", "2x8GB DDR4 RAM", "conflict"),
        ("Motherboard AM5 DDR5", "compatible RAM", "2x8GB DDR5 RAM", "supported"),
        ("Case, grey", "keyboard of the same colour", "Keyboard Gray", "supported"),
        ("Case, blue", "keyboard of the same colour", "Keyboard Red", "conflict"),
        ("Case, grey", "keyboard of the same colour", "Keyboard", "unknown"),
        ("Vela", "compatible keyboard", "Vela wireless keyboard", "unknown"),
        ("RAM DDR5", "compatible board", "Motherboard DDR4/DDR5", "supported"),
        ("CPU AM5", "matching motherboard", "Motherboard DDR5 AM5", "supported"),
        ("Board sWRX8", "compatible processors", "CPU sWRX8", "supported"),
        ("SSD M.2 SATA", "compatible board", "Motherboard 2 x M.2 SATA", "supported"),
    ],
)
def test_compatibility(reference, goal, offer, status):
    verdict = compare(goal, "compatible", item(reference), item(offer))
    assert verdict["status"] == status
    assert set(verdict) == {"status", "support", "missing", "conflicts"}
    if status == "conflict":
        assert verdict["conflicts"]
    if status == "supported":
        assert verdict["support"]


def test_unknown_reference_and_absent_evidence():
    assert compare("same", "same", None, item("Vela"))["status"] == "unknown"
    assert compare("same", "same", item("Vela"), item("Vela"))["status"] == "unknown"
    with pytest.raises(ValueError):
        compare("Invalid mode", "wrong", None, item("name"))


@pytest.mark.parametrize(
    "other,status",
    [
        ("SSD Y28 1TB R/W 4/3 GB/s", "supported"),
        ("SSD Y28 2TB R/W 5000/4000 MB/s", "supported"),
        ("SSD Y28 2TB R/W 5000/2000 MB/s", "conflict"),
        ("SSD Y28 2TB 5 GB/s", "unknown"),
        ("SSD Y28 500 GB R/W 5000/4000 MB/s", "conflict"),
        ("SSD X27 1TB R/W 4000/3000 MB/s", "conflict"),
    ],
)
def test_alternative_comparison(other, status):
    ref = item("SSD X27 1000GB R/W 4000/3000 MB/s")
    assert (
        compare(
            "Find alternatives of at least the same capacity and speed",
            "substitute",
            ref,
            item(other),
        )["status"]
        == status
    )


def test_same_model_code_is_not_inferred_from_url():
    ref = item("Vela Laptop, X-573, 16 GB")
    task = "same model https://shop.test/product/black-4ghz-512gb/"
    assert compare(task, "same", ref, item("Vela X573 Laptop 16GB"))["status"] == "supported"
    assert compare(task, "same", ref, item("Laptop X576 16GB"))["status"] == "conflict"
    assert compare(task, "same", ref, item("Vela Laptop 16 GB"))["status"] == "unknown"


def test_direct_limits_and_exclusions():
    goal = "Find a drive with at least 1 TB that is not colored black, white or silver."
    assert compare(goal, "direct", None, item("SSD 2TB Orange"))["status"] == "supported"
    assert compare(goal, "direct", None, item("SSD 1TB Black"))["status"] == "conflict"
    assert compare(goal, "direct", None, item("SSD 500GB Orange"))["status"] == "conflict"


def test_matching_form_factor_alone_does_not_prove_compatibility():
    result = compare(
        "a compatible SSD", "compatible", item("M.2 motherboard SATA"), item("M.2 SSD NVMe")
    )
    assert result["status"] == "unknown"
    assert "protocol" in result["missing"]


def test_direct_matching_rejects_explicit_different_model_or_class():
    assert compare("Phone CX444", "direct", None, item("Tablet CX444"))["status"] == "conflict"
    assert compare("Phone CX444", "direct", None, item("Phone CX445"))["status"] == "conflict"
    assert compare("Phone CX444", "direct", None, item("Phone CX444"))["status"] == "supported"


def test_no_negative_model_becomes_a_positive_constraint():
    result = compare("Find a laptop excluding CX555", "direct", None, item("Laptop CX557"))
    assert result["status"] == "unknown"


def test_network_bits_are_not_bytes():
    assert "read_mbs" not in extract(item("Read 400 Mbps"))
    assert extract(item("Read 400 MBps"))["read_mbs"] == [400]
