"""Evaluate policies only against the restored WebMall stores and answer page."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from browserops_agent import gateway, trace
from evals.miniwob import (
    catalog31,
    native32,
    replay30,
    replay31,
    research31,
    run,
    run29,
    run32,
    search32,
    strategy32,
)
from evals.miniwob import (
    panels32 as p,
)

check = replay31.check


def sources():
    return run29.hashes(
        "catalog31.py",
        "research31.py",
        "panels32.py",
        "native32.py",
        "strategy32.py",
        "wmrun32.py",
        "search32.py",
    )


class Calls:
    def __init__(self, arm, client, executor):
        self.arm, self.client, self.executor = arm, client, executor
        self.steps: list[dict] = []

    def __call__(self, stage, task, data, fields):
        req = search32.request(self.arm, stage, task, data, fields)
        step = dict(
            stage=stage,
            data=data,
            fields=fields,
            request_sha256=replay30.sha([req.messages, req.response_schema]),
        )
        self.steps.append(step)
        reply = self.executor.submit(asyncio.run, self.client.complete(req)).result()
        step.update(
            reply=reply.content,
            input_tokens=reply.usage.input_tokens,
            output_tokens=reply.usage.output_tokens,
        )
        return research31.parse(reply.content, fields)


class Browser:
    """Record only each high-level call and its corresponding browser trace span."""

    def __init__(self, session):
        self.session = session
        self.ops: list[dict] = []

    def _act(self, name, *args):
        before = len(self.session.trace)
        item = dict(op=name, args=list(args), start=before)
        self.ops.append(item)
        result = getattr(self.session, name)(*args)
        item["end"] = len(self.session.trace)
        check(item["end"] - 1 <= search32.BUDGET, "action budget exceeded")
        return result

    def search(self, shop, query):
        return self._act("search", shop, query)

    def inspect(self, shop, index):
        return self._act("inspect", shop, index)

    def submit(self, urls):
        return self._act("submit", urls)


def execute(directory, root, panel, arm):
    if directory.exists():
        raise FileExistsError(directory)
    if panel not in p.NATIVE or arm not in p.SHOPS:
        raise ValueError("unregistered variant")
    # Validate all eight upstream assets before recording any graded interaction.
    catalog31.load(root)
    catalog31.tasks(root)
    info = run.local_model(p.LARGE)
    header: dict = dict(
        **info,
        study="native32",
        panel=panel,
        strategy=arm,
        cases=p.cases(panel),
        files=sources(),
        chromium=run.preflight(),
        limit=search32.BUDGET,
        assets=catalog31.MANIFEST,
    )
    journal = trace.RunJournal(directory)
    journal.append("run_started", {**header, "protocol_sha256": replay30.sha(header)})
    client = strategy32.create_client(p.LARGE)
    with ThreadPoolExecutor(max_workers=1) as executor:
        for case in p.cases(panel):
            ask = Calls(arm, client, executor)
            session = native32.Session(root, case["task"], evidence=directory / "images")
            browser = Browser(session)
            fault = ""
            with session:
                try:
                    search32.research(session.goal, arm, browser, ask)
                except gateway.GatewayError as exc:
                    fault = "gateway_" + exc.code
                except (ValueError, TimeoutError) as exc:
                    fault = type(exc).__name__ + ": " + str(exc)[:160]
                except Exception as exc:
                    if not type(exc).__module__.startswith("playwright."):
                        raise
                    fault = "browser_" + type(exc).__name__
                host = session.audit()
                check(len(session.trace) - 1 <= search32.BUDGET, "out of budget")
                outcome = fault or ("success" if host["success"] else "rejected")
                row = dict(
                    **case,
                    goal=session.goal,
                    steps=ask.steps,
                    trace=session.trace,
                    operations=browser.ops,
                    host=host,
                    outcome=outcome,
                )
            journal.append("episode", row)
            print(case["task"], outcome, host["score"], len(row["trace"]) - 1, flush=True)
    check(info == run.local_model(p.LARGE) and sources() == header["files"], "runtime changed")
    journal.append("run_finished", dict(episodes=len(header["cases"])))
    trace.verify_journal(directory / "events.jsonl")


def read(directory):
    events = trace.verify_journal(directory / "events.jsonl")
    h = events[0]["payload"]
    if not isinstance(h, dict):
        raise ValueError("invalid study header")
    panel, arm = h["panel"], h["strategy"]
    check(panel in p.NATIVE and arm in p.SHOPS and h["study"] == "native32", "wrong cohort")
    check(
        h["protocol_sha256"]
        == replay30.sha({k: v for k, v in h.items() if k != "protocol_sha256"}),
        "header",
    )
    check(
        h["cases"] == p.cases(panel)
        and h["model"] == p.LARGE
        and h["assets"] == catalog31.MANIFEST
        and h["files"] == sources()
        and h["limit"] == search32.BUDGET,
        "wrong native protocol",
    )
    check(events[-1]["payload"] == {"episodes": len(h["cases"])}, "wrong count")
    rows = []
    for case, event in zip(h["cases"], events[1:-1], strict=True):
        row = event["payload"]
        if not isinstance(row, dict) or event["event"] != "episode":
            raise ValueError("invalid episode")
        check(all(row[k] == v for k, v in case.items()), "wrong case")
        check(0 < len(row["trace"]) <= search32.BUDGET + 1, "budget")
        for frame in row["trace"]:
            digest = frame["image"]
            check(len(digest) == 64 and digest.isalnum(), "image name")
            path = directory / "images" / (digest + ".png")
            check(hashlib.sha256(path.read_bytes()).hexdigest() == digest, "changed image")
        rows.append(row)
    return h, rows, events[-1]["sha256"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--panel", choices=p.NATIVE, required=True)
    parser.add_argument("--arm", choices=p.SHOPS, required=True)
    args = parser.parse_args()
    with gateway.without_model_api_key(), patch.object(run, "BASE", run32.address(p.LARGE)):
        execute(args.directory, Path(os.environ["BROWSEROPS_WEBMALL_ROOT"]), args.panel, args.arm)


if __name__ == "__main__":
    main()
