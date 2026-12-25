"""Synthetic facts and scripted replies, independent of the new evaluation cases."""

import json

import pytest

from evals.miniwob import relations38 as r


def item(title, price="55", store="1", key="one", description=""):
    return dict(
        title=title,
        price=price,
        description=description,
        store=store,
        url=f"http://shop{store}.test/product/{key}",
    )


@pytest.mark.parametrize(
    ("task", "title", "why"),
    [
        ("An adapter for my 27 inch white monitor", "Black 2m HDMI cable", "verify host fit"),
        ("Find a charger for my black tablet", "White tablet charger", "verify host fit"),
        (
            "A monitor with resolution higher than 1920x1080",
            "1920 × 1080 monitor",
            "strict resolution bound",
        ),
        ("An HDMI adapter for the display under €40", "HDMI cable", "price_bound"),
        (
            "USB-C to HDMI adapter for my laptop",
            "HDMI to USB-C adapter",
            "wrong connector direction",
        ),
        ("Find 2 m cables for my monitor", "HDMI 4 m cable", "length restriction"),
        (
            "An adapter for my 27 inch monitor",
            "27 inch monitor",
            "requested cable, observed monitor",
        ),
        ("A cooler for my AM5 motherboard", "AM4 CPU cooler", "socket ['am4'] vs ['am5']"),
    ],
)
def test_role_scoping(task, title, why):
    assert (
        why
        in r.assess(task, "direct", [], item(title))[
            "missing" if why.startswith("verify") else "conflicts"
        ]
    )


@pytest.mark.parametrize(
    ("reference", "offer", "reason"),
    [
        ("40", "39.99", None),
        ("40", "40.00", "not cheaper than reference"),
        ("40", "90", "not cheaper than reference"),
        ("40", "NaN", "unverified relative price"),
        ("40", "-1", "unverified relative price"),
        ("", "30", "unverified relative price"),
        ("0", "0", "not cheaper than reference"),
        ("40", "Infinity", "unverified relative price"),
    ],
)
def test_reference_price(reference, offer, reason):
    task = "Same product cheaper than the linked offer"
    result = r.assess(task, "same", [item("Widget", reference)], item("Widget", offer, "2"))
    if reason:
        assert reason in result["conflicts"]
    else:
        assert "cheaper than reference" in result["support"] and not result["conflicts"]


def test_reject_substitute_with_same_title_different_shop():
    source = item("Brand M device")
    other = item("Brand M   Device", store="2")
    assert (
        "same model as reference"
        in r.assess("Alternative", "substitute", [source], other)["conflicts"]
    )
    assert "identical title" in r.assess("The same item", "same", [source], other)["support"]


def test_compare_seller_origins():
    goal = "Find it in another shop"
    source = item("Brand X")
    check = r.assess(goal, "same", [source], item("Brand X", key="other"))
    assert "same seller as reference" in check["conflicts"]
    assert not r.assess(goal, "same", [source], item("Brand X", store="2"))["conflicts"]


def test_conflicting_reference_socket():
    source = item("AM5 motherboard")
    other = item("AM4 CPU cooler", store="2")
    check = r.assess("Find a compatible cooler for this board", "compatible", [source], other)
    assert "socket mismatch" in check["conflicts"]


class Fake:
    used = 37

    def __init__(self, decisions):
        self.decisions = decisions
        self.calls = []
        self.submissions = []

    def submit(self, urls):
        self.submissions.append(urls)
        return urls

    def __call__(self, req, stage, at, feedback):
        self.calls.append(stage)
        assert at == self.used and not feedback and req.max_output_tokens <= 500
        raw = req.messages[1]["content"]
        assert "http://" not in raw
        data = json.loads(raw)
        keys = list(data["finalists" if stage == "submit" else "offers"])
        assert set(keys) == set(req.response_schema["required"])
        assert len(raw) < 11000
        if stage in self.decisions:
            return self.decisions[stage]
        default = {"submit": "submit", "review": "1 TB", "challenge": "eligible"}
        return dict.fromkeys(keys, default[stage])


def run(offers, task="Find the cheapest widget", mode="lowest", **decisions):
    checks = {k: r.assess(task, "direct", [], v) for k, v in offers.items()}
    log = dict(plan=dict(mode=mode), checks=checks)
    driver = Fake(decisions)
    urls = r.verify(task, "direct", [], offers, log, driver, driver)
    assert driver.submissions == [urls]
    assert [offers[k]["url"] for k in log["selected"]] == urls
    assert len(driver.calls) <= 5
    assert set(log["selected"]).isdisjoint(log["rejected"])
    assert set(log["selected"]) | set(log["rejected"]) == offers.keys()
    json.dumps(log)
    return log, driver.calls


def test_single_vote_per_identical_product_preserves_cheapest_ties():
    offers = dict(
        a=item("Widget", "41"), b=item("Widget", "40", "2"), c=item("Widget", "40.00", "3")
    )
    log, calls = run(offers, challenge={"a": "eligible"}, submit={"b": "submit"})
    assert calls == ["challenge", "submit"]
    assert log["equivalent"] == {"a": ["a", "b", "c"]}
    assert log["selected"] == ["b", "c"]
    assert log["final"] == dict(b="submit", c="submit")


@pytest.mark.parametrize(
    "change",
    [
        {"description": "Different connection"},
        {"title": "Widget-pro"},
        {"title": "Widget Pro"},
        {"title": "Widget 2"},
    ],
)
def test_distinct_evidence_prevents_vote_propagation(change):
    offers = dict(a=item("Widget", "100"), b={**item("Widget", "40", "2"), **change})
    log, _ = run(offers, challenge={"a": "eligible", "b": "wrong_role"})
    assert log["selected"] == ["a"]


def test_no_veto_inversion_or_unreviewed_fallback():
    offers = dict(a=item("Widget", "40"), b=item("Brand Widget", "50", "2"))
    log, _ = run(offers, submit={"a": "spec_conflict"})
    assert log["provisional"] == ["a"]
    assert log["selected"] == []
    assert log["rejected"] == {"a": "final spec_conflict", "b": "higher price"}


def test_zero_candidates():
    assert run({})[1] == []
    assert run(dict(a=item("2 TB SSD")), task="Find a 1 TB SSD")[1] == []
    log, calls = run(dict(a=item("Tablet")), challenge={"a": "unsupported"})
    assert log["selected"] == [] and calls == ["challenge"]


@pytest.mark.parametrize("stage", ["challenge", "submit", "review"])
def test_unobserved_id_rejected(stage):
    with pytest.raises(ValueError, match="unbound"):
        run(
            dict(a=item("1 TB Widget")),
            "Cheapest SSD per capacity",
            mode="lowest_per_group",
            **{stage: {"unknown": "eligible"}},
        )


def test_grouped_budget_at_maximum():
    offers = {f"p{i}": item(f"Brand X{i} SSD {i + 1} TB", key=str(i)) for i in range(16)}
    log, calls = run(offers, "Find the cheapest SSD per capacity", mode="lowest_per_group")
    assert calls == ["challenge"] * 3 + ["review", "submit"]
    assert len(log["selected"]) == 16


def test_offer_bound():
    with pytest.raises(ValueError, match="too many"):
        run({str(i): item(f"X{i}") for i in range(17)})


def test_per_store_uses_observed_location():
    offers = dict(
        a=item("Widget", "40"),
        b=item("Widget", "10", key="two"),
        c=item("Widget", "50", "2"),
        d=item("Widget", "20", "9"),
    )
    log, calls = run(offers, "Find the cheapest widget per store", mode="lowest_per_group")
    assert log["selected"] == ["b", "c"] and "review" not in calls
    assert log["rejected"]["d"] == "unobserved store"
    assert log["groups"] == dict(a="shop:1", b="shop:1", c="shop:2")


def test_casefold_preserves_rate_distinctions():
    offers = dict(
        a=item("Widget 30 MB/s", "40"),
        b=item("widget 30 Mb/s", "10", "2"),
        c=item("WIDGET 30 MB/s", "30", "3"),
    )
    log, _ = run(offers, challenge={"a": "eligible", "b": "spec_conflict"})
    assert log["selected"] == ["c"]
    assert log["equivalent"] == {"a": ["a", "c"], "b": ["b"]}


def test_price_bound_checked_independently():
    offers = dict(a=item("Widget", "20"), b=item("Widget", "30", "2"))
    log, _ = run(offers, "All offers under €30", mode="all")
    assert log["selected"] == ["a"]
    assert set(log["challenge"]) == {"a"}


@pytest.mark.parametrize("value", ["yes", "", 1, True, None])
def test_no_invented_judgment(value):
    with pytest.raises(ValueError, match="unbound"):
        run(dict(a=item("Widget")), challenge={"a": value})


def test_mismatched_observation():
    with pytest.raises(ValueError, match="mismatch"):
        r.verify("Widget", "direct", [], dict(a=item("Widget")), dict(checks={}), None, None)
