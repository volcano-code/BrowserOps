"""Check 32B responses and reconstruct all policy decisions before a new Chromium execution."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

import jsonschema

from browserops_agent import trace
from evals.miniwob import (
    agency38,
    catalog31,
    local38,
    native32,
    rank37,
    replay33,
    replay34,
    replay37,
    run,
    run38,
    wmreplay32,
)
from evals.miniwob import panels38 as p

check = replay33.check


def inspect_turn(req, turn, parent):
    stamp = local38.signature(req)
    check(
        turn["input_sha"] == stamp and turn["served"] == p.MODEL and turn["cost_micro"] == 0,
        "changed model input or response source",
    )
    hit = parent.get((turn["stage"], stamp))
    n, m = turn["input_tokens"], turn["output_tokens"]
    check(type(n) is int and type(m) is int, "invalid usage")
    check(turn["shared"] is (hit is not None), "unbound reuse")
    if hit:
        check(
            n == m == 0
            and turn["reply"] == hit["reply"]
            and not turn.get("error")
            and not any(k in turn for k in ("ns", "raw", "stop")),
            "unbound parent decision",
        )
        return
    check(
        n > 0 and 0 < m <= req.max_output_tokens and n + m <= p.CONTEXT and turn["ns"] > 0,
        "invalid model counters",
    )
    try:
        value = json.loads(turn["raw"])
        jsonschema.Draft202012Validator(req.response_schema).validate(value)
    except (ValueError, jsonschema.ValidationError):
        check(bool(turn.get("error")), "malformed response counted as valid")
        return
    if turn["stop"] != "stop":
        check(bool(turn.get("error")), "truncation counted as valid")
    else:
        check(not turn.get("error") and turn["reply"] == value, "modified model answer")


class Decisions(replay33.Decisions):
    def __init__(self, rows, parent):
        super().__init__(rows)
        self.parent = local38.cached(parent)

    def __call__(self, req, stage, at, feedback):
        before = self.used
        try:
            return super().__call__(req, stage, at, feedback)
        finally:
            for t in self.rows[before : self.used]:
                inspect_turn(req, t, self.parent)


def verify(row, arm, parent):
    frames = row["trace"]
    check(
        1 <= len(frames) <= p.ACTIONS + 1
        and frames[0] == dict(action="start", url=native32.FRONTEND + "/"),
        "bad reset or budget",
    )
    tape = replay37.Tape(row, arm)
    decisions = Decisions(row["decisions"], parent)
    log = {}
    with rank37.capture(row["vectors"], replay=True):
        try:
            agency38.research(row["goal"], arm, tape, decisions, log)
        except wmreplay32.RecordedFailure:
            check(row["outcome"].startswith(("browser_", "invalid_")), "incorrect failure")
        except ValueError as exc:
            check(row["outcome"] == "invalid_" + str(exc)[:100], "different error")
        else:
            check(
                frames[-1]["action"] == "submit"
                and row["host"]["done"]
                and row["outcome"] == ("success" if row["host"]["success"] else "rejected"),
                "bad verdict",
            )
    check(
        tape.executed == len(row["operations"]) and tape.position == len(frames), "unbound action"
    )
    check(decisions.used == len(row["decisions"]) <= p.CALLS, "unbound model call")
    check(log == row["verification"], "verification changed")


def engine_check(engine):
    opts = engine["options"]
    check(
        engine
        == dict(model=p.MODEL, digest=p.DIGEST, context=p.CONTEXT, thinking=False, options=opts),
        "different model",
    )
    check(
        opts["num_ctx"] == p.CONTEXT
        and opts["num_predict"] == 900
        and opts["num_batch"] == 128
        and opts["seed"] == 38
        and opts["temperature"] == 0
        and opts["num_thread"] > 0,
        "unexpected decoding settings",
    )


def audit(folder, case, gold, assets, lock):
    h, row, digest = run38.read(folder)
    arm = folder.name
    parent = []
    origin = ""
    if arm not in (p.OLD, p.NEW):
        ph, base, origin = run38.read(folder.parent / p.NEW)
        check(
            ph["arm"] == p.NEW
            and ph["id"] == case["id"]
            and ph["engine"] == h["engine"]
            and base["goal"] == case["goal"],
            "wrong reference run",
        )
        parent = base["decisions"]
    check(
        arm in p.ARMS
        and h["arm"] == arm
        and case["id"] == h["id"]
        and case["goal"] == row["goal"]
        and h["parent"] == origin
        and h["assets"] == assets
        and h["panel"] == lock
        and h["study"] == "R38"
        and h["actions"] == p.ACTIONS
        and h["calls"] == p.CALLS
        and h["embed"] == rank37.DIGEST
        and h["files"] == run38.sources(),
        "assignment mismatch",
    )
    engine_check(h["engine"])
    verify(row, arm, parent)
    coverage = replay34.coverage(row, gold)
    extras = replay34.extra_metrics(row["trace"], set(gold))
    check(extras.pop("extra") == coverage["replans"] <= 3 and not extras["repeat"], "probe limit")
    return h, row, digest, dict(**coverage, **extras)


def compare(row, live):
    return dict(
        goal=live["goal"] == row["goal"],
        trace=live["trace"] == row["trace"],
        verdict=live["host"] == row["host"],
        halt=live["halt"],
    )


def repeat(session, row):
    halt = ""
    with session:
        for op in row["operations"]:
            try:
                getattr(session, op["op"])(*op["args"])
            except Exception as exc:
                halt = type(exc).__name__
                break
            if session.trace[op["start"] :] != row["trace"][op["start"] : op.get("end")]:
                halt = "observation_changed"
                break
        return dict(goal=session.goal, trace=session.trace, host=session.audit(), halt=halt)


def execute(folder, case, gold, assets, lock, chromium, factory):
    h, row, digest, _ = audit(folder, case, gold, assets, lock)
    check(chromium == h["chromium"], "different Chromium version")
    path = folder / "replay.json"
    check(not path.exists(), "replay already exists")
    live = repeat(factory(case, gold), row)
    result = compare(row, live)
    trace.write_json(path, dict(journal=digest, live=live, result=result))
    print(case["id"], folder.name, result, flush=True)


def confirmed(folder, case, gold, assets, lock):
    h, row, digest, metrics = audit(folder, case, gold, assets, lock)
    data = json.loads((folder / "replay.json").read_bytes())
    check(
        data["journal"] == digest and data["result"] == compare(row, data["live"]), "changed repeat"
    )
    result = data["result"]
    matched = all(result[k] for k in ("goal", "trace", "verdict")) and not result["halt"]
    return h, row, digest, dict(**metrics, replay=matched)


def mall(directory, shard=0, workers=1, partial=False):
    by_id, gold = p.load(directory / "panel", p.LOCK)
    root = Path(os.environ["BROWSEROPS_WEBMALL_ROOT"])
    chromium = run.preflight()

    def factory(case, answers):
        return run38.Session(root, case, answers)

    for i, (key, case) in enumerate(by_id.items()):
        if i % workers != shard:
            continue
        for arm in p.ARMS:
            folder = directory / "mall" / key / arm
            if (folder / "replay.json").exists():
                continue
            if partial and not folder.exists():
                continue
            execute(folder, case, gold[key], catalog31.MANIFEST, p.LOCK, chromium, factory)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("directory", type=Path)
    cli.add_argument("--partial", action="store_true")
    args = cli.parse_args()
    mall(args.directory, partial=args.partial)
