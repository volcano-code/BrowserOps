"""Exercise the full shopping loop on invented products and native model schemas."""

from __future__ import annotations

import json

import jsonschema
import pytest

from evals.miniwob import panels36, run36

SOURCE = "http://localhost:18081/product/board-700"
GOAL = f"Find all compatible processors for this board {SOURCE}"


class Store:
    used = 0
    has_next = False

    def __init__(self, empty=False):
        self.empty = empty
        self.queries: list[tuple[int, str]] = []
        self.reads = []
        self.visited = set()

    def reference(self, url):
        self.used += 1
        self.reads.append(url)
        return dict(title="Motherboard AM5", description="", url=url, price="99")

    def search(self, shop, term):
        self.used += 3
        self.queries.append((shop, term))
        self.items = [
            dict(
                title=f"Processor AM{socket}",
                url=f"store{shop}-{socket}",
                price="90",
                description="",
            )
            for socket in [4, 5]
        ]
        self.opened = False
        return [] if self.empty else self.items

    def inspect(self, shop, index):
        self.used += 1 + int(self.opened)
        self.opened = True
        item = self.items[index]
        assert item["url"] not in self.visited
        self.visited.add(item["url"])
        return item

    def submit(self, urls):
        assert self.visited.issuperset(urls) and len(urls) == len(set(urls))
        self.used += 3
        return urls


def reply(req, stage, at, feedback):
    state = json.loads(req.messages[1]["content"])
    assert not ({"answers", "success", "seed", "host", "grader", "score"} & state.keys())
    schema = req.response_schema
    fields = schema["properties"]
    if stage == "plan":
        result = dict(
            first="1",
            relation="compatible",
            category="CPU",
            anchor="AM5",
            query="CPU 3000MHz",
            alternative="processor",
            mode="all",
            group_by="",
            criteria="AM5",
        )
    elif stage == "inspect":
        result = dict(open=["1", "2"], next_site=state["remaining"][0])
    elif stage == "review":
        result = {k: True if spec["type"] == "boolean" else "+" for k, spec in fields.items()}
    else:
        assert stage == "replan"
        result = dict(move="retry", gap="try a synonym", query="processor")
    jsonschema.validate(result, schema)
    return result


@pytest.mark.parametrize("arm", panels36.ARMS)
@pytest.mark.parametrize("empty", [True, False])
def test_across_stores(arm, empty):
    log = {}
    tools = Store(empty)
    result = run36.research(GOAL, arm, tools, reply, log)
    assert len(tools.queries) <= 7 and {k for k, _ in tools.queries} == {1, 2, 3, 4}
    assert len(tools.queries) == len(set(tools.queries))
    assert tools.used <= 60 and tools.reads == [SOURCE]
    if empty:
        assert not result
    else:
        assert result == [f"store{s}-5" for s in range(1, 5)]
    if arm in ("coupled36", panels36.OLD):
        assert "3000MHz" in tools.queries[0][1]
    else:
        assert "3000MHz" not in tools.queries[0][1]
    if arm != panels36.OLD:
        assert all(f["executed"] == (f["allow"] or arm == "no_gate36") for f in log["forecasts"])


def test_allocations():
    main = panels36.registry()
    bridge = panels36.allocation(True)
    assert len(main) == 95 and len(bridge) == 14 and all(t in main for t in bridge)
    assert len({c["task"] for *_, c in bridge}) == 7
    assert all(c["task"] not in panels36.previous() for *_, c in bridge)
    assert panels36.engine(True) == "local" and panels36.engine() == "local14"


def test_unregistered():
    with pytest.raises(ValueError):
        run36.research(GOAL, "bad", Store(), reply, {})
