import pytest

from browserops_agent import product_evidence as ev
from evals.miniwob import agency39, value39


@pytest.mark.parametrize(
    ("query", "want"),
    [
        ("Find the same product. Return matching links.", "same"),
        ("Buy an identical model at a different shop", "same"),
        ("Replacement drive from same brand", "substitute"),
        ("Find an alternative with the same model size", "substitute"),
        ("A cable compatible with the same product", "compatible"),
    ],
)
def test_relation(query, want):
    assert ev.relation_for(query, "compatible", True) == want
    assert ev.relation_for(query, "same", False) == "direct"


@pytest.mark.parametrize(
    ("candidate", "ok"),
    [
        ("Qx-555A", True),
        ("adapter qx 555a V2", True),
        ("QX555A2", False),
        ("QX555", False),
        ("AAQX555A", False),
        ("Qx-555-AB", False),
        ("ＱＸ５５５Ａ", True),
    ],
)
def test_variant_boundary(candidate, ok):
    assert ev.literal(candidate, "QX555A") == ok


def test_compatible():
    task = "Need Ryzen 7 7700 processor compatible with my board socket. Accept cooler bundles."
    spec = ev.parse(task, "direct", ["Board AM5"])
    assert spec.socket == ("am5",)
    assert spec.codes == ("ryzen 7 7700",)
    for title in (
        "Ryzen 7 7700X CPU AM5",
        "Ryzen 7 7700 CPU",
        "Ryzen 7 7700 CPU AM4",
        "Desktop PC Ryzen 7 7700 CPU AM5",
        "CPU cooler for Ryzen 7 7700 AM5",
    ):
        assert not ev.inspect_title(spec, title)["admissible"]
    item = {"title": "Ryzen 7 7700 CPU w/ Sample Cooler AM5", "price": "99", "url": "https://a"}
    result = agency39.assess(
        task, spec, [dict(title="Board AM5", price="70", url="https://b")], item
    )
    assert not result["conflicts"] and not result["required_missing"]


@pytest.mark.parametrize(
    ("size", "expected"),
    [
        ("2TB", 2048),
        ("1 TB", 1024),
        ("1.5 TB", 1536),
        ("512 GB", 512),
    ],
)
def test_capacity_ratio(size, expected):
    for rel, qty in (("twice", 2 * expected), ("half", expected // 2)):
        spec = ev.parse(
            f"Replacement SSD of the same brand with {rel} the capacity",
            "same",
            [f"Acme {size} SSD"],
        )
        assert spec.capacity_gb == qty and spec.manufacturer == "acme"
        assert ev.inspect_title(spec, f"Acme {qty}GB SSD")["admissible"]
        assert not ev.inspect_title(spec, f"Other {qty}GB SSD")["admissible"]
        assert not ev.inspect_title(spec, f"Acme {size} SSD")["admissible"]


def test_ambiguous_capacity():
    spec = ev.parse("replacement drive with twice the capacity", "direct", ["Demo 1TB or 2TB SSD"])
    assert spec.unresolved and not ev.inspect_title(spec, "Demo SSD 4TB")["admissible"]


def test_identity_and_excluded_seller():
    spec = ev.parse(
        "same product from other shops. Return matching links", "compatible", ["Delta XY444 1TB"]
    )
    ref = dict(title="Delta XY444 1TB", url="https://a/item")
    for url, size, ok in [
        ("https://a/other", 1, False),
        ("https://b/offer", 2, False),
        ("https://b/offer", 1, True),
    ]:
        check = agency39.check_card(spec, [ref], dict(title=f"Delta XY444 {size}TB", url=url))
        assert check["admissible"] == ok


def test_cooler_role():
    spec = ev.parse("CPU cooler for a server", "direct", [])
    assert ev.inspect_title(spec, "ACME CPU Cooler")["admissible"]
    assert not ev.inspect_title(spec, "AMD Ryzen processor")["admissible"]


@pytest.mark.parametrize(
    ("move", "term", "remaining", "admissible"),
    [
        ("retry", "Alpha", 6, False),
        ("retry", "Beta", 4, False),
        ("retry", "Beta", 5, True),
        ("next_page", "Beta", 8, False),
        ("next_page", "Alpha", 4, True),
        ("next_page", "Alpha", 3, False),
    ],
)
def test_gate(move, term, remaining, admissible):
    history = [dict(term="Alpha", cards=4, shop="1")]
    p = value39.forecast(
        history, "1", term, move, True, remaining, covered=False, precise=True, anchored=False
    )
    assert p["admissible"] == admissible and not p["allow"]
