"""Host-only counterexamples plus a reproducible check on the pinned four shops."""

import os
from dataclasses import replace
from pathlib import Path

import pytest

from evals.miniwob import catalog31, native32, native35
from evals.miniwob import extension36 as ext


@pytest.mark.parametrize(
    ("rule", "reference", "qualifies", "disqualifies"),
    [
        (
            1,
            "case requires SFX/SFX-L",
            "800W SFX-L Platinum PSU",
            [
                "790 W SFX PSU Platinum",
                "900 W ATX Platinum PSU",
                "SFX PSU cable kit, 900 W platinum",
            ],
        ),
        (
            2,
            "M.2 NVMe SSD",
            "M.2 NVMe/SATA Type-C enclosure",
            ["M.2 SATA enclosure USB-C", "M.2 NVMe USB-C adapter", "SATA NVMe enclosure USB-C"],
        ),
        (
            3,
            "DDR5 SO-DIMM",
            "16GB DDR5 SODIMM 3200 MT/s",
            [
                "DDR4 16GB 3200MHz SODIMM",
                "DDR5 DIMM 16GB 3200 MHz",
                "2×16GB DDR5 SODIMM 3200MHz",
                "DDR5 SO-DIMM 16GB x 2 3200 MHz",
            ],
        ),
        (
            4,
            "X External 5 TB USB 3.1",
            "Y 5TB USB3.1 External HDD",
            [
                "X, External HDD 5TB USB3.1",
                "Y portable 5TB HDD USB3.1",
                "Y external HDD 5TB USB3.0",
                "Y external HDD 15TB USB3.1",
            ],
        ),
        (
            5,
            "Nova A1 Wireless Gaming Mouse",
            "Nova B2 Wireless Gaming Mouse",
            [
                "Used Nova B2 Wireless Gaming Mouse",
                "Nova A1 Wireless Gaming Mouse",
                "Other Wireless Gaming Mouse",
            ],
        ),
        (
            6,
            "Wave HDMI Male DisplayPort Female",
            "Arc Black HDMI Male to Female DisplayPort Cable",
            [
                "Wave HDMI Male DisplayPort Female Cable Black",
                "Arc DisplayPort Male HDMI Female Cable Black",
                "Arc HDMI Male Mini DisplayPort Female Black Cable",
            ],
        ),
    ],
)
def test_titles(rule, reference, qualifies, disqualifies):
    matcher = ext._RULES[rule - 1].matches
    assert matcher(ext._title(reference), ext._title(qualifies))
    assert not any(matcher(ext._title(reference), ext._title(t)) for t in disqualifies)


def test_all_price_ties_but_no_unpriced_or_reference_items():
    rule = replace(ext._RULES[0], matches=lambda *_: True, ceiling=60)
    source = dict(name="reference", price="1.50", url="original")
    products = [source] + [
        dict(name="item", price=p, url=str(i))
        for i, p in enumerate(["60.00", "59.99", "", "50.7", "50.70"])
    ]
    assert ext._answers(rule, source, products) == ["3", "4"]
    assert ext._answers(replace(rule, cheapest=False), source, reversed(products)) == [
        "1",
        "3",
        "4",
    ]
    with pytest.raises(ValueError, match="unanswerable"):
        ext._answers(rule, source, [source])


def test_reject_ambiguous_reference(monkeypatch):
    example = dict(name="Fractal Design Ridge (Black) Case Requires SFX/SFX-L", price="10", url="a")
    monkeypatch.setattr(catalog31, "load", lambda _: {"2": [example, dict(example, url="b")]})
    with pytest.raises(ValueError, match="one reference item"):
        ext.cases(Path("."))


@pytest.mark.skipif(
    not os.getenv("BROWSEROPS_WEBMALL_ROOT"), reason="requires the pinned catalogue"
)
def test_live_catalogue_without_browser(monkeypatch):
    root = Path(os.environ["BROWSEROPS_WEBMALL_ROOT"])
    rows = catalog31.load(root)
    products = {r["url"] for items in rows.values() for r in items}
    data = ext.cases(root)
    assert list(data) == [f"Extension36_Task{i}" for i in range(1, 7)]
    sources = set()
    for task in data.values():
        goal = task["goal"]
        links = native35.references(native32.local(goal))
        assert len(links) == 1 and "###" in goal
        assert all(
            url in products and not url.endswith("/") and url not in goal for url in task["answers"]
        )
        assert task["answers"] == sorted(set(task["answers"])) and task["answers"]
        sources.add(links[0])
    assert len(sources) == 6
    assert {
        shop
        for shop, base in native32.SHOPS.items()
        if any(link.startswith(base + "/") for link in sources)
    } == {1, 2, 3, 4}
    monkeypatch.setattr(catalog31, "load", lambda _: {k: v[::-1] for k, v in rows.items()})
    assert ext.cases(root) == data
