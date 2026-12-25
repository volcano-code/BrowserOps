"""Run one unlabelled English shopping request against the four local WebMall shops.

The receipt proves what was inspected and submitted locally, not that the shopping task
was solved. This entry point does not read a test panel or load a reference answer.
"""

from __future__ import annotations

import argparse
import json
import os
import re
from contextlib import ExitStack
from pathlib import Path

from browserops_agent import gateway, trace
from evals.miniwob import (
    agency38,
    catalog31,
    intent38,
    local38,
    native32,
    native35,
    native37,
    rank37,
    run,
    run38,
)
from evals.miniwob import panels38 as p


def user_request(text):
    question = " ".join(text.split())
    if not 1 <= len(question) <= 1200 or re.search(r"</?task\b", question, re.I):
        raise ValueError("supply one plain request (1 to 1200 characters)")
    links = re.findall(r"https?://[^\s<>\"']+", question, re.I)
    if len(links) > 2 or any(not p.valid(s.rstrip(".,;!)]").rstrip("/")) for s in links):
        raise ValueError("up to two local WebMall product references only")
    if len(native35.references(question)) != len(links):
        raise ValueError("unexpected reference format or duplicate")
    return question


class Receipt:
    """Only read the user-visible local form. No accuracy signal is available."""

    @staticmethod
    def step(page):
        result = ""
        if page.url == native32.FRONTEND + "/":
            result = (page.locator("#submittedResult").text_content() or "").strip()
        return dict(done=bool(result), submitted=result)


class Session(native37.Session):
    def __init__(self, root, question):
        self.goal = user_request(question)
        self._grader = Receipt()
        self._form = catalog31.frontend(root).encode()
        self._evidence = None
        self._stack = ExitStack()
        self._results = {}
        self._metrics = {}
        self.trace = []
        self._searched = []
        self._visited = []
        self._next = {}
        self._queries = {}
        self._pages = set()

    def submit(self, urls):
        opened = {v["item"]["url"] for v in self.trace if v["action"] == "inspect"}
        if (
            len(set(urls)) != len(urls)
            or not set(urls) <= opened
            or set(self._searched) != set(native32.SHOPS.values())
        ):
            raise ValueError("requires four searches and verified details")
        return super().submit(urls)

    def audit(self):
        return dict(**self._metrics, shops=len(set(self._searched)))


def receipt(row):
    host = row["host"]
    if not host["done"] or host["shops"] != 4 or row["trace"][-1]["action"] != "submit":
        raise ValueError("missing local submission")
    seen = {v["item"]["url"]: v["item"] for v in row["trace"] if v["action"] == "inspect"}
    selected = [] if host["submitted"] == "Done" else host["submitted"].split("###")
    if len(selected) != len(set(selected)) or not set(selected) <= seen.keys():
        raise ValueError("unverified offer")
    return dict(
        status="ungraded" if selected else "abstained",
        model=p.MODEL,
        actions=len(row["trace"]) - 1,
        requests=len(row["decisions"]),
        shops=host["shops"],
        searches=[
            dict(shop=f["shop"], query=f["query"], results=len(f["items"]))
            for f in row["trace"]
            if f["action"] in ("search", "next_page")
        ],
        offers=[{k: seen[u][k] for k in ("title", "price", "url")} for u in selected],
    )


def prepare(question, clarify_intent=False):
    original = user_request(question)
    if not clarify_intent:
        return original, original
    return original, user_request(intent38.canonicalize(original))


def answer(root, question, output, client, *, clarify_intent=False):
    original, question = prepare(question, clarify_intent)
    info = client.check()
    header: dict = dict(
        question=question,
        engine=info,
        files=run38.sources(),
        chromium=run.preflight(),
        mode="local_ungraded",
        arm=p.NEW,
    )
    if clarify_intent:
        header.update(original=original, clarify_intent=True)
    output.mkdir(parents=True, exist_ok=False)
    journal = trace.RunJournal(output)
    journal.append("run_started", header)
    log: dict = {}
    vectors: dict = {}
    client.reset([])
    with Session(root, question) as shop, rank37.capture(vectors):
        tools = native35.Browser(shop)
        agency38.research(question, p.NEW, tools, client, log)
        row = dict(
            trace=shop.trace,
            host=shop.audit(),
            operations=tools.ops,
            verification=log,
            vectors=vectors,
            decisions=client.decisions,
        )
    if info != client.check():
        raise ValueError("model changed during request")
    result = receipt(row)
    journal.append("episode", row)
    journal.append("run_finished", dict(episodes=1))
    if receipt(run38.read(output)[1]) != result:
        raise ValueError("receipt differs")
    trace.write_json(output / "receipt.json", result)
    return result


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("question")
    cli.add_argument("output", type=Path, help="New output directory")
    cli.add_argument(
        "--clarify-intent",
        action="store_true",
        help="Disambiguate matching URLs in same-product requests",
    )
    args = cli.parse_args()
    root = Path(os.environ["BROWSEROPS_WEBMALL_ROOT"])
    with gateway.without_model_api_key():
        client = local38.Local()
        try:
            result = answer(
                root, args.question, args.output, client, clarify_intent=args.clarify_intent
            )
            print(json.dumps(result, indent=2, ensure_ascii=False))
        finally:
            client.client.close()


if __name__ == "__main__":
    main()
