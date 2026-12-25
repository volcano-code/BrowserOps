import pytest

from browserops_agent import precision as p
from browserops_agent import product_evidence as ev
from evals.miniwob import agency40


@pytest.mark.parametrize(
    "lhs,rhs",
    [
        ("Watch 32mm", "Watch 4.2 cm"),
        ("Disk 1TB", "Disk 512GB"),
        ("Battery pack 48V", "UPS 48V"),
        ("Tone 11-52 acoustic", "Tone 11-51 acoustic"),
        ("A100 electric", "A100 acoustic"),
        ("Blue earphone", "Red earphone"),
        ("Wired keyboard", "Wireless keyboard"),
        ("Pro Mouse Left", "Pro Mouse Right"),
        ("Board AB890X", "Board AB890"),
        ("Speaker mini", "Speaker Max"),
        ("LED 230 Volt", "LED 120V"),
        ("New toy 4 pack", "New toy 2 pack"),
    ],
)
def test_explicit_variant_conflict_beats_model(lhs, rhs):
    assert p.verdict(p.variant(lhs, rhs), "eligible") == "conflict"


@pytest.mark.parametrize(
    "lhs,rhs",
    [
        ("Acme strings 10-43", "10-43 Acme strings"),
        ("Data House SK700D USB", "SK700D Data House adapter"),
        ("D’Art acoustic bronze 12–57", "Dart bronze acoustic set 12-57"),
        ("Widget XL", "widget XL"),
    ],
)
def test_directly_observed_identity_survives_bad_vote(lhs, rhs):
    assert p.verdict(p.variant(lhs, rhs), "spec_conflict") == "corroborated"


@pytest.mark.parametrize("lhs,rhs", [("1TB", "1024GB"), ("3.2 cm", "32mm"), ("230V", "230 volt")])
def test_normalized_measurements(lhs, rhs):
    assert p.units(lhs) == p.units(rhs)


def test_family_alone_is_not_strong_evidence():
    assert (
        p.verdict(p.variant("House Washer AX900 super white", "House Accessory"), "eligible")
        == "insufficient"
    )


def test_drive_constraints():
    task = "All titles for Acme 4 TB SSD"
    spec = p.refine(task, ev.parse(task, "direct", []))
    assert p.complete_scope(task, spec) and spec.capacity_gb == 4096
    assert ev.inspect_title(spec, "ACME X 4TB SSD")["admissible"]
    for title in ("ACME X 4TB HDD", "ACME X 3TB SSD", "NEWCO 4TB SSD"):
        assert not ev.inspect_title(spec, title)["admissible"]


@pytest.mark.parametrize(
    "task",
    ["without cables", "only from one shop", "new", "wireless", "exclude bundles", "internal"],
)
def test_do_not_override_unresolved_requirements(task):
    query = "Look for Acme 2TB SSD in titles " + task
    assert not p.complete_scope(query, p.refine(query, ev.parse(query, "direct", [])))


def test_cpu_absent_accessory_is_not_an_accessory():
    task = "Ryzen 5 7800 CPU compatible with my board by socket"
    spec = ev.parse(task, "compatible", ["AM5 Motherboard"])
    item = {"title": "Ryzen 5 7800 CPU AM5 without a heatsink"}
    assert ev.inspect_title(spec, p.product_view(spec, item)["title"])["admissible"]
    assert "without" in item["title"]
    item["title"] = "AM5 Heatsink for Ryzen 5 7800 CPU"
    assert not ev.inspect_title(spec, p.product_view(spec, item)["title"])["admissible"]


def test_keep_tied_sellers_and_remaining_action_budget():
    class Browser:
        used = 53

    spec = ev.parse("Model code RD500 in title", "direct", [])
    pool = [dict(url=str(i), title="RD500", price="10") for i in range(3)]
    log = {"ranking": [{"index": i} for i in range(3)]}
    assert agency40.expand(spec, [], pool, [pool[2]], log, Browser()) == [pool[2], pool[0]]


def test_submit_cheapest_all_ties_once():
    class Browser:
        used = 20

        def submit(self, urls):
            return urls

    def ask(req, stage, at, feedback):
        return dict.fromkeys(["x", "y", "z"], "eligible")

    task = "Lowest price for model code XR600 in title"
    offers = {
        k: dict(title="XR600", url=k, price=v)
        for k, v in zip("xyz", ["20", "10", "10"], strict=True)
    }
    checks = {
        k: dict(status="supported", support=["model"], conflicts=[], required_missing=[])
        for k in offers
    }
    log = dict(plan=dict(mode="lowest"), checks=checks)
    assert agency40.decide(task, ev.parse(task, "direct", []), [], offers, log, Browser(), ask) == [
        "y",
        "z",
    ]
