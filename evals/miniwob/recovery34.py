"""Targeted follow-up: separate reference URLs from filters and change invalid retries.

Never overwrite a primary case. Keep the same limits, model, browser and exact grader.
"""

from __future__ import annotations

import argparse
import json
import os
import re
from dataclasses import replace
from pathlib import Path

import jsonschema

from browserops_agent import gateway, trace
from evals.miniwob import (
    audit28,
    catalog31,
    inference33,
    native32,
    native33,
    planning34,
    replay33,
    replay34,
    research31,
    run,
    run29,
    run33,
    run34,
    wmreplay32,
)
from evals.miniwob import panels34 as p

check = replay34.check
CASES = (1, 7)
URL = re.compile(r"https?://[^\s<>]+", re.I)


def isolate(task):
    # URL tokens (e.g. decimal dots changed to hyphens in product slugs)
    # are context for the model. They are not explicit numeric constraints.
    return URL.sub(lambda m: "[reference]" + m[0][len(m[0].rstrip(".,;!?")) :], task)


def restore(req, task):
    data = json.loads(req.messages[1]["content"])
    check(data["task"] == isolate(task), "wrong user constraint view")
    data["task"] = task
    return replace(
        req, messages=(req.messages[0], dict(role="user", content=trace.canonical_json(data)))
    )


def retry(req):
    """Use one boolean per candidate instead of asking again for a unique ID array."""
    fields = dict(req.response_schema["properties"])
    field = fields.pop("open", None)
    names = field["items"]["enum"] if field else []
    for name in names:
        fields["visit_" + name] = dict(type="boolean")
    instruction = " The last reply failed validation. Return just the required JSON fields."
    if names:
        instruction += (
            " Set visit_ID true for each plausible candidate to inspect. Do not emit a list of IDs."
        )
    return replace(
        req,
        messages=(
            dict(role="system", content=req.messages[0]["content"] + instruction),
            req.messages[1],
        ),
        response_schema=dict(req.response_schema, properties=fields, required=list(fields)),
    )


def adapt(req, result):
    field = req.response_schema["properties"].get("open")
    if not field:
        return result
    result = result.copy()
    result["open"] = [k for k in field["items"]["enum"] if result.pop("visit_" + k)][
        : field["maxItems"]
    ]
    jsonschema.validate(result, req.response_schema)
    return result


def research(goal, browser, emit, report):
    task = research31.brief(goal)
    calls = 0

    def decide(req, stage, at, feedback):
        nonlocal calls
        original = restore(req, task)
        for i in range(2):
            if calls >= p.CALL_LIMIT:
                raise ValueError("decision limit")
            calls += 1
            sent = retry(original) if i else original
            reply = emit(sent, stage, at, feedback, i)
            if reply is not None:
                jsonschema.Draft202012Validator(sent.response_schema).validate(reply)
                return adapt(original, reply) if i else reply
        raise ValueError("invalid model response")

    return planning34.research(isolate(task), p.NEW, browser, decide, report)


def meta(req, stage, at, feedback, attempt):
    return dict(
        request=inference33.fingerprint(req),
        stage=stage,
        at=at,
        feedback=feedback,
        attempt=attempt,
        cost_micro=0,
    )


def files():
    return {**run34.sources(p.NEW), **run29.hashes("recovery34.py")}


def live(folder, root, case, client, info, chromium):
    if folder.exists():
        raise FileExistsError(folder)
    journal = trace.RunJournal(folder)
    source = files()
    journal.append(
        "run_started",
        dict(
            case=case,
            files=source,
            model=info,
            chromium=chromium,
            study="R34-recovery",
            assets=catalog31.MANIFEST,
        ),
    )
    turns = []

    def emit(req, *args):
        d: dict = meta(req, *args)
        turns.append(d)
        try:
            d["reply"] = client._one(req, d)
        except (ValueError, jsonschema.ValidationError):
            d["reply"] = None
        return d["reply"]

    report = {}
    with native33.Session(root, case["task"], evidence=folder / "images") as session:
        browser = run33.Browser(session)
        research(session.goal, browser, emit, report)
        host = session.audit()
        row = dict(
            **case,
            goal=session.goal,
            decisions=turns,
            trace=session.trace,
            operations=browser.ops,
            host=host,
            verification=report,
        )
    check(source == files() and client.check() == info, "changed environment")
    journal.append("episode", row)
    journal.append("run_finished", dict(episodes=1))
    print(
        folder.name, host["success"], host["score"], len(turns), len(row["trace"]) - 1, flush=True
    )


def read(folder, case):
    events = trace.verify_journal(folder / "events.jsonl")
    h, r = events[0]["payload"], events[1]["payload"]
    if not isinstance(h, dict) or not isinstance(r, dict):
        raise ValueError("trial format")
    check(
        len(events) == 3
        and h["case"] == case
        and h["files"] == files()
        and h["study"] == "R34-recovery"
        and h["model"]["model"] == p.MODEL
        and h["assets"] == catalog31.MANIFEST
        and r["task"] == case["task"],
        "trial changed",
    )
    for frame in r["trace"]:
        audit28.check_image(folder, frame["image"])
    turns = iter(r["decisions"])

    def emit(req, *args):
        d = next(turns)
        check(
            all(d[k] == v for k, v in meta(req, *args).items()) and d["served"] == p.MODEL,
            "invalid decision",
        )
        return d["reply"]

    tape = replay33.Tape(r, p.NEW)
    report = {}
    research(r["goal"], tape, emit, report)
    check(
        next(turns, None) is None
        and tape.executed == len(r["operations"])
        and tape.position == len(r["trace"]) <= p.ACTION_LIMIT + 1
        and report == r["verification"],
        "unbound action or evidence",
    )
    return h, r, events[-1]["sha256"]


def validate(folder, case):
    h, row, digest = read(folder, case)
    proof = json.loads((folder / "replay.json").read_text())
    replay = proof["replay"]
    check(
        proof["journal"] == digest and replay == wmreplay32.compare(row, replay["actual"]),
        "wrong recovery replay",
    )
    wmreplay32.verify_images(folder, replay["actual"])
    stats = replay34.coverage(row, proof["references"])
    return dict(
        **stats,
        model=h["model"],
        goal=row["goal"],
        score=row["host"]["score"],
        calls=len(row["decisions"]),
        actions=len(row["trace"]) - 1,
        retries=sum(d["attempt"] for d in row["decisions"]),
        confirmed=replay["verdict_match"],
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    root = Path(os.environ["BROWSEROPS_WEBMALL_ROOT"])
    os.environ.pop("DEEPSEEK_API_KEY", None)
    chromium = run.preflight()
    with gateway.without_model_api_key():
        client = inference33.Inference(p.ENGINE)
        try:
            info = client.check()
            for i in CASES:
                case = p.CASES["transfer"][i - 1]
                folder = args.destination / "recovery" / str(i)
                live(folder, root, case, client, info, chromium)
                _, row, digest = read(folder, case)
                spec = catalog31.tasks(root)[case["task"]]
                check(native32.local(spec["goal"]) == row["goal"], "goal")
                refs = [native32.local(a) for a in spec["answers"]]
                replay = replay33.repeat(root, folder, row)
                trace.write_json(
                    folder / "replay.json", dict(journal=digest, replay=replay, references=refs)
                )
                print(i, validate(folder, case)["confirmed"], flush=True)
        finally:
            client.client.close()


if __name__ == "__main__":
    main()
