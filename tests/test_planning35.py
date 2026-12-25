"""Controller tests exercise actual request schemas on invented listings."""

import json

import jsonschema
import pytest

from evals.miniwob import native35, panels35, planning35

LINK = "http://localhost:18081/product/sample-3-1ghz"
GOAL = f"Find all compatible CPUs for this motherboard: {LINK} ."


@pytest.mark.parametrize(
    "candidate",
    [
        "https://shop1.test/product/a",
        "http://localhost:18085/product/a",
        "http://localhost:18083/cart",
        "http://localhost:18081/product/a?search=test",
        "http://localhost:18081/product/../admin",
        "http://localhost:18081/product/a#price",
        "http://localhost:18081/product/%2f",
        "http://localhost:18082/order/a",
    ],
)
def test_reference_scope(candidate):
    assert not native35.references(candidate)


def test_reference_scope_excludes_instructions_and_duplicates():
    assert native35.references(f"{LINK} <task>{LINK}/ and {LINK}</task>") == [LINK]
    assert not native35.references(f"{LINK} <task>find a processor</task>")


class Shop:
    def __init__(self, empty=False):
        self.empty = empty
        self.used = 0
        self.has_next = False
        self.searches = []
        self.reads = []
        self.here = 0
        self.opened = set()

    def reference(self, url):
        self.reads.append(url)
        self.used += 1
        return dict(title="Test motherboard AM5", price="200", description="", url=url)

    def search(self, site, term):
        self.used += 3
        self.here = 0
        self.searches.append((site, term))
        self.items = [
            dict(
                title="AM5 CPU" if i % 2 else "AM4 CPU",
                price=str(i),
                url=f"s{site}-{i}",
                description="",
            )
            for i in range(18)
        ]
        return [] if self.empty else self.items

    def inspect(self, site, i):
        self.used += 1 + int(self.here > 0)
        self.here += 1
        item = self.items[i]
        assert item["url"] not in self.opened
        self.opened.add(item["url"])
        return item

    def submit(self, urls):
        self.used += 3
        assert set(urls) <= self.opened
        assert len(set(urls)) == len(urls)
        return urls


def model(req, stage, at, feedback):
    data = json.loads(req.messages[-1]["content"])
    assert "seed" not in data and "answers" not in data and "score" not in data
    fields = req.response_schema["properties"]
    assert isinstance(fields, dict)
    if stage == "plan":
        reply = dict(
            first="2",
            category="CPU",
            query="example CPU",
            alternative="processor",
            relation="compatible",
            mode="all",
            group_by="",
            criteria="socket",
            anchor="AM5",
        )
    elif stage == "replan":
        reply = dict(move="retry", query="processor", gap="socket")
    elif stage == "inspect":
        spec = fields["open"]
        reply = dict(
            open=spec["items"]["enum"][: spec["maxItems"]], next_site=fields["next_site"]["enum"][0]
        )
    else:
        reply = {k: "+" for k in fields}
    jsonschema.validate(reply, req.response_schema)
    return reply


@pytest.mark.parametrize("arm", panels35.ARMS[1:])
@pytest.mark.parametrize("empty", [True, False])
def test_ablate_read_and_replanning_independently(arm, empty):
    browser = Shop(empty)
    log = {}
    urls = planning35.research(GOAL, arm, browser, model, log)
    assert browser.used <= panels35.ACTION_LIMIT
    assert {shop for shop, _ in browser.searches} == {1, 2, 3, 4}
    assert len(browser.searches) <= 7
    assert len(browser.reads) == (0 if arm == "no_ref35" else 1)
    if arm == "no_replan35":
        assert len(browser.searches) == 4 and len({s[1] for s in browser.searches}) == 1
    if empty:
        assert not urls and (arm == "no_replan35" or len(browser.searches) > 4)
    else:
        assert urls
        if arm != "no_ref35":
            assert all(int(u.split("-")[1]) % 2 == 1 for u in urls)


def test_allocation():
    assert len(panels35.registry()) == 96
    assert (
        len({case["task"] for panel, _, _, case in panels35.registry() if panel != "review"}) == 20
    )
