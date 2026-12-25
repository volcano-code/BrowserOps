"""Fabricated offers. No dependency on a catalog, a task ID or a live model."""

import json

import pytest

from evals.miniwob.constraints34 import compatible, resolve


def choose(task, rows, labels=None, mode="all", group_by=""):
    offers = {
        f"r{i}": dict(title=r[0], price=r[1], url=f"u{i}", description=r[2] if len(r) > 2 else "")
        for i, r in enumerate(rows, 1)
    }
    decision = (
        {k: "+" for k in offers} if labels is None else dict(zip(offers, labels, strict=True))
    )
    decision["mode"] = mode
    urls, proof = resolve(task, offers, {"group_by": group_by}, decision)
    json.dumps(proof, allow_nan=False)
    assert [offers[k]["url"] for k in proof["selected"]] == urls
    assert set(proof["selected"]).isdisjoint(proof["rejected"])
    assert set(proof["selected"]) | set(proof["rejected"]) == set(offers)
    return urls, proof


@pytest.mark.parametrize(
    "wanted,good,bad",
    [
        ("Cable length exactly 1.5 metres", "Cable 150 cm", "Cable 150 mm"),
        ("Panel 12 inches", "Panel 12″", "Panel 12cm"),
        ("2 x 4GB DDR5", "DDR5 RAM 4GBx2", "DDR5 RAM 4x2 GB"),
        ("DDR4 8GB", "DDR4 2 x 4GB", "DDR5 8GB"),
        ("Red or blue strap", "Strap BLUE", "Strap purple"),
        ("Non-wireless switch", "Switch non-wireless", "Switch wireless"),
        ("Find all P25 or P43", "P 43", "P250"),
        ("Z-445 phone", "Z445", "Z-446"),
        ("1 TB drive", "1000 GB drive", "500 GB drive, 1 GB/s"),
        ("sensor at least 50 Megapixels", "60 MP", "48 MP"),
        ("under 70 watts", "65W", "70W"),
        ("ports at most 12 ports", "8-port switch", "16-port switch"),
        ("frequency above 1GHz and below 2 GHz", "1500MHz", "0.5GHz or 2.5GHz"),
    ],
)
def test_conflicts_and_equivalents(wanted, good, bad):
    assert compatible(wanted, good)
    assert not compatible(wanted, bad)
    assert choose(wanted, [(good, "9"), (bad, "1")])[0] == ["u1"]


def test_missing_specs_are_tolerated_for_inspection_but_not_for_submission():
    task = "Select the cheapest K17 with a 96 megapixel sensor."
    assert compatible(task, "K17")
    urls, proof = choose(
        task,
        [
            ("K17", "1", "network 96 Mbps"),
            ("K17", "4", "main camera 96 MP"),
            ("K17", "3", "camera 64 MP"),
            ("Case", "2", "96 MP camera"),
        ],
    )
    assert urls == ["u2"]
    assert proof["rejected"] == {
        "r1": "missing:camera",
        "r3": "conflict:camera",
        "r4": "missing:model",
    }


def test_details_do_not_override_inconsistent_product_variants():
    urls, _ = choose(
        "Cheapest K17 with 16GB",
        [
            ("K17 8GB", "1", "Compare with K17 16GB"),
            ("K19 16GB", "2", "Compare with K17 16GB"),
            ("K17 16GB", "3"),
        ],
    )
    assert urls == ["u3"]


def test_require_both_capacities_unless_alternatives():
    rows = [("8GB RAM", "2"), ("8GB RAM", "3", "256GB disk"), ("256GB", "4")]
    assert choose("8GB RAM and 256GB disk", rows)[0] == ["u2"]
    assert choose("8GB or 256GB disk", rows)[0] == ["u1", "u2", "u3"]


def test_recompute_groups_from_evidence_and_retain_only_true_ties():
    rows = [
        ("Amber Drive Q32 2TB", "2.00"),
        ("Amber Drive Q32 1000 GB", "3.5"),
        ("Amber Drive Q32 1TB", "3.50"),
        ("Amber Drive Q32 2TB", "1.99"),
        ("No capacity on Amber Drive Q32", "0.1", "Transfer 5GB/s"),
        ("Other Q32 1TB", "1.00"),
        ("Amber Drive Q32 4TB", "6"),
    ]
    urls, proof = choose(
        "Find the cheapest offer for each storage size of the Amber Drive Q32.",
        rows,
        ["+", "1", "-", "2", "3TB", "-", "-"],
        mode="lowest",
    )
    assert urls == ["u2", "u3", "u4", "u7"]
    assert proof["restored"] == ["r3", "r7"]
    assert proof["groups"]["r2"] == proof["groups"]["r3"]
    assert proof["rejected"] == {"r1": "higher_price", "r5": "no_group_evidence", "r6": "review"}


def test_no_invented_or_ambiguous_groups():
    urls, proof = choose(
        "Lowest price per capacity",
        [("Flash", "1"), ("128GB + 32GB", "1"), ("Drive", "9", "512GB")],
        ["1TB", "32GB", "+"],
    )
    assert urls == ["u3"]
    assert list(proof["rejected"].values()) == ["no_group_evidence"] * 2


def test_model_labels_require_literal_evidence():
    urls, _ = choose(
        "Cheapest bid for each pattern",
        [
            ("Pattern dots", "2"),
            ("Pattern dots", "1"),
            ("Pattern stripes", "1"),
            ("Pattern stars", "1"),
        ],
        ["dots", "dots", "strip", "+"],
    )
    assert urls == ["u2"]


def test_colors_and_decimal_ties():
    urls, _ = choose(
        "Cheapest per colour", [("Gray", "5"), ("grey", "2"), ("Black", "1"), ("Black", "1.000")]
    )
    assert urls == ["u2", "u3", "u4"]


def test_duplicate_titles_do_not_discard_distinct_stores_or_override_bad_specs():
    urls, proof = choose(
        "Find all offers for a 45W supply",
        [("Power", "1", "45W"), ("Power", "2", "45 watts"), ("Power", "3", "65W")],
        ["+", "-", "-"],
        mode="lowest",
    )
    assert urls == ["u1", "u2"] and proof["restored"] == ["r2"]


def test_invalid_prices_and_mode_mistake():
    rows = [("Drive", x) for x in ("-1", "0.100", "Infinity", "NaN", "N/A", "", "0.1", "0.11")]
    urls, proof = choose("Cheapest drive", rows, mode="lowest_per_group")
    assert urls == ["u2", "u7"]
    assert proof["mode"] == "lowest"


def test_only_opened_urls_and_no_duplicate_or_unknown_references():
    urls, proof = resolve(
        "All offers",
        {
            "r1": {"title": "A", "url": "a"},
            "r2": {"title": "A", "url": "a"},
            "r3": {"title": "A", "url": "b"},
            "r4": {},
        },
        {},
        {"r1": "+", "r2": "+", "r4": "+", "r5": "fabricated"},
    )
    assert urls == ["a"]
    assert proof["rejected"] == {"r2": "duplicate_url", "r3": "review", "r4": "no_detail"}


def test_all_offers_with_bounds_require_a_verified_price():
    rows = [("Cable", "10.01"), ("Cable", "11"), ("Cable", "10"), ("Cable", "9"), ("Cable", "")]
    urls, proof = choose("All offers at least €10 and below 11 euros", rows)
    assert urls == ["u1", "u3"]
    assert proof["rejected"] == {"r2": "price_bound", "r4": "price_bound", "r5": "invalid_price"}


def test_equivalent_model_codes_and_supersets():
    rows = [("X 58", "2"), ("X581", "1"), ("X58", "2.00")]
    urls, _ = choose("Cheapest X58", rows)
    assert urls == ["u1", "u3"]


def test_negative_constraints_do_not_become_positive_requirements():
    rows = [
        ("K 35 gray 8GB", "2"),
        ("K36 gold 8GB", "1"),
        ("K36 blue 16 GB", "2"),
        ("K36 gray 8GB", "3"),
    ]
    urls, _ = choose("All offers excluding K35, without gold, except 16GB", rows)
    assert urls == ["u4"]
