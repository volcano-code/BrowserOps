"""Synthetic visible search results used only for protocol and budget tests."""

import hashlib
import json
from copy import deepcopy

import pytest

from evals.miniwob import native32, replay30, search32, wmreplay32, wmrun32


class Market:
    def __init__(self):
        self.trace: list[dict] = [dict(action="start", url=native32.FRONTEND + "/")]
        self.results = []
        self.submitted = []

    def search(self, shop, term):
        link = native32.SHOPS[shop]
        self.results = (
            []
            if term == "narrow"
            else [
                dict(url=f"{link}/product/{i}", title="Paper roll", price=price)
                for i, price in enumerate(["12.00", "7.40"])
            ]
        )
        self.trace.extend(
            [
                dict(action="open_shop"),
                dict(action="fill_search"),
                dict(action="search", query=term, shop=shop, url=link + "/", items=self.results),
            ]
        )
        return self.results

    def inspect(self, shop, index):
        item = self.results[index]
        if self.trace[-1]["action"] == "inspect":
            self.trace.append(dict(action="return_results"))
        self.trace.append(
            dict(action="inspect", index=index, shop=shop, item=item, url=item["url"])
        )
        return item

    def submit(self, urls):
        self.submitted = urls
        text = "###".join(urls) or "Done"
        self.trace.extend(
            [
                dict(action="open_answer"),
                dict(action="fill_answer", text=text),
                dict(action="submit"),
            ]
        )
        return dict(success=bool(urls), submitted=text)


def exercise(arm, term="narrow") -> dict:
    steps = []
    market = Market()
    browser = wmrun32.Browser(market)

    def ask(stage, task, data, fields):
        req = search32.request(arm, stage, task, data, fields)
        choices = {k: v[0] if v else term for k, v in fields.items()}
        if "alternative" in fields:
            choices["alternative"] = "paper"
        if stage == "inspect" and data["results"]:
            choices["inspect"] = "1"
            if "also" in fields:
                choices["also"] = "2"
        if stage == "answer":
            choices["mode"] = "cheapest"
        steps.append(
            dict(
                stage=stage,
                data=data,
                fields=fields,
                reply=json.dumps(choices),
                request_sha256=replay30.sha([req.messages, req.response_schema]),
            )
        )
        return choices

    goal = "Find the cheapest paper roll"
    host = search32.research(goal, arm, browser, ask)
    return dict(
        steps=steps,
        goal=goal,
        host=host,
        operations=browser.ops,
        trace=market.trace,
        outcome="success" if host["success"] else "rejected",
    )


@pytest.mark.parametrize("arm", search32.panels32.SHOPS)
@pytest.mark.parametrize("query", ["narrow", "paper"])
def test_bounded_evidence(arm, query):
    row = exercise(arm, query)
    wmreplay32.verify(row, arm)
    actions = [op["op"] for op in row["operations"]]
    extra = 1 if (arm, query) == ("hybrid32", "narrow") else 0
    assert actions.count("search") == 4 + extra
    if extra:
        queries = [op["args"][1] for op in row["operations"] if op["op"] == "search"]
        assert queries == ["narrow", "paper", "paper", "paper", "paper"]
    assert len(row["trace"]) - 1 <= 26
    if query == "narrow":
        assert row["host"]["success"] == bool(extra)
    elif arm != "research31":
        assert len(row["host"]["submitted"].split("###")) == 3
        assert all(url.endswith("/1") for url in row["host"]["submitted"].split("###"))


@pytest.mark.parametrize("key", ["query", "title", "prompt", "extra", "answer"])
def test_changes_detected(key):
    row = deepcopy(exercise("hybrid32", "paper"))
    if key == "query":
        row["operations"][0]["args"][1] = "other"
    elif key == "title":
        row["trace"][3]["items"][0]["title"] = "different"
    elif key == "prompt":
        row["steps"][1]["request_sha256"] = "0" * 64
    elif key == "extra":
        row["operations"].append(row["operations"][0])
    else:
        row["host"]["submitted"] = "wrong"
    with pytest.raises(ValueError):
        wmreplay32.verify(row, "hybrid32")


def test_replay_requires_independent_matching_images(tmp_path):
    data = b"example"
    digest = hashlib.sha256(data).hexdigest()
    live = {"trace": [{"image": digest}]}
    path = tmp_path / "replay-images" / (digest + ".png")
    path.parent.mkdir()
    with pytest.raises(ValueError, match="missing or changed replay frame"):
        wmreplay32.verify_images(tmp_path, live)
    path.write_bytes(data)
    wmreplay32.verify_images(tmp_path, live)
    path.write_bytes(data + b"!")
    with pytest.raises(ValueError, match="missing or changed replay frame"):
        wmreplay32.verify_images(tmp_path, live)
    with pytest.raises(ValueError, match="invalid replay image"):
        wmreplay32.verify_images(tmp_path, {"trace": [{"image": "Z" * 64}]})
