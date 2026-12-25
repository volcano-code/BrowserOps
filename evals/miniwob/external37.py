"""Run or independently replay the ESCI browser transfer experiment. No label reader."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path

import httpx
from playwright.sync_api import sync_playwright

from browserops_agent import trace
from evals.miniwob import panels37 as p
from evals.miniwob import rank37, run, run29, shop37

ENGINES = {
    "qwen": (p.MODEL, p.DIGEST, "BROWSEROPS_QWEN_PORT", 8192),
    "r1": (p.LARGE, p.R1, "BROWSEROPS_R1_PORT", 2048),
}


def sources():
    return run29.hashes(
        "external37.py",
        "shop37.py",
        "rank37.py",
        "yield37.py",
        "gate34.py",
        "panels37.py",
        "run.py",
    )


def cases(data):
    raw = (data / "test.jsonl").read_bytes()
    if hashlib.sha256(raw).hexdigest() != p.TEST:
        raise ValueError("unregistered external panel")
    result = [json.loads(line) for line in raw.splitlines()]
    if len(result) != 32 or len({c["id"] for c in result}) != 32:
        raise ValueError("bad panel")
    return result


def registry(data, engine):
    if engine not in ENGINES:
        raise ValueError("unknown engine")
    panel = cases(data)
    if engine == "r1":
        panel = panel[: p.LARGE_CASES]
    return [(i, arm, case) for i, case in enumerate(panel, 1) for arm in p.EXTERNAL]


def path(dest, engine, i, arm):
    return dest / "external" / engine / arm / str(i)


def header(case, arm, engine, chromium):
    name, digest, _, ctx = ENGINES[engine]
    return dict(
        study="R37-ESCI",
        test=p.TEST,
        id=case["id"],
        files=sources(),
        arm=arm,
        engine=engine,
        model=name,
        digest=digest,
        context=ctx,
        embed=rank37.DIGEST,
        thinking=False,
        temperature=0,
        limit=16,
        chromium=chromium,
    )


def check(client, engine):
    name, digest, _, _ = ENGINES[engine]
    models = client.get("/api/tags").raise_for_status().json()["models"]
    if {m["name"]: m["digest"] for m in models}.get(name) != digest:
        raise ValueError("unexpected local model")


def ask(client, req, engine) -> dict:
    name, _, _, ctx = ENGINES[engine]
    options = dict(temperature=0, num_ctx=ctx, num_predict=16)
    if engine == "r1":
        options["num_thread"] = int(os.getenv("BROWSEROPS_R1_THREADS", "8"))
        if "BROWSEROPS_R1_GPU" in os.environ:
            options["num_gpu"] = int(os.environ["BROWSEROPS_R1_GPU"])
    payload = dict(**req, model=name, stream=False, think=False, options=options)
    response = client.post("/api/chat", json=payload).raise_for_status().json()
    if response["model"] != name or not response["done"] or response["message"].get("thinking"):
        raise ValueError("unexpected inference")
    return dict(
        content=response["message"]["content"],
        stop=response["done_reason"],
        model=name,
        input=response.get("prompt_eval_count", 0),
        output=response["eval_count"],
        duration_ns=response["total_duration"],
        options=options,
    )


def execute(case, arm, engine, page, client=None, record=None):
    replay = record is not None
    vectors = record["vectors"] if replay else {}
    store = shop37.Store(case, page)
    replies = []

    def choose(req):
        response: dict = record["response"] if record is not None else ask(client, req, engine)
        name, _, _, ctx = ENGINES[engine]
        opts = response["options"]
        if (
            response["model"] != name
            or not 0 <= response["input"] < ctx
            or not 0 < response["output"] <= 16
            or opts["num_ctx"] != ctx
            or opts["temperature"] != 0
            or opts["num_predict"] != 16
        ):
            raise ValueError("unbound response")
        replies.append(response)
        return response["content"] if response["stop"] == "stop" else ""

    with rank37.capture(vectors, replay=replay):
        report = shop37.decide(case["query"], arm, store.read, store.show, choose)
    pick = store.submit(report["selected"])
    if len(replies) != 1:
        raise ValueError("expected one model decision")
    row = dict(
        id=case["id"],
        arm=arm,
        engine=engine,
        pick=pick,
        steps=store.steps,
        visible=[c["id"] for c in store.seen],
        ranked=[store.seen[j]["id"] for j in report["order"]],
        forecasts=report.pop("forecasts"),
        report=report,
        response=replies[0],
        vectors=vectors,
    )
    if replay and row != record:
        raise ValueError("decision or browser replay mismatch")
    return row


def read(folder, case, arm, engine):
    events = trace.verify_journal(folder / "events.jsonl")
    if [r["event"] for r in events] != ["run_started", "episode", "run_finished"]:
        raise ValueError("incomplete trial")
    h, row, end = (e["payload"] for e in events)
    if not isinstance(h, dict) or not isinstance(row, dict) or end != {"episodes": 1}:
        raise ValueError("invalid trial")
    if h != header(case, arm, engine, h["chromium"]):
        raise ValueError("unregistered trial")
    execute(case, arm, engine, None, record=row)
    return h, row, events[-1]["sha256"]


def trial(browser, folder, case, arm, engine, client, repeat, resume):
    if repeat or folder.exists() and resume:
        h, row, digest = read(folder, case, arm, engine)
        if h["chromium"] != browser.version:
            raise ValueError("changed browser")
        if not repeat:
            return
        proof = folder / "repeat.json"
        if proof.exists() and resume:
            if json.loads(proof.read_text()) != dict(journal=digest, match=True):
                raise ValueError("unbound replay")
            return
    elif folder.exists():
        raise FileExistsError(folder)
    with browser.new_context(offline=True) as context:
        page = context.new_page()
        if repeat:
            execute(case, arm, engine, page, record=row)
            with proof.open("x") as f:
                json.dump(dict(journal=digest, match=True), f)
        else:
            check(client, engine)
            start = header(case, arm, engine, browser.version)
            row = execute(case, arm, engine, page, client)
            check(client, engine)
            if header(case, arm, engine, browser.version) != start:
                raise RuntimeError("changed implementation")
            journal = trace.RunJournal(folder)
            journal.append("run_started", start)
            journal.append("episode", row)
            journal.append("run_finished", dict(episodes=1))
            read(folder, case, arm, engine)
    print(engine, arm, folder.name, "replayed" if repeat else "sealed", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data", type=Path)
    parser.add_argument("dest", type=Path)
    parser.add_argument("engine", choices=ENGINES)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--repeat", action="store_true")
    parser.add_argument("--arm", choices=p.EXTERNAL)
    args = parser.parse_args()
    engine = args.engine
    url = rank37.endpoint(ENGINES[engine][2], 11434)
    with (
        sync_playwright() as pw,
        httpx.Client(base_url=url, timeout=600, trust_env=False) as client,
    ):
        browser = pw.chromium.launch(executable_path=run.chromium().get("executable_path"))
        try:
            for i, arm, case in registry(args.data, engine):
                if args.arm and args.arm != arm:
                    continue
                trial(
                    browser,
                    path(args.dest, engine, i, arm),
                    case,
                    arm,
                    engine,
                    client,
                    args.repeat,
                    args.resume,
                )
        finally:
            browser.close()


if __name__ == "__main__":
    main()
