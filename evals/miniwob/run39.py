"""R39 full strategy and paired no-gate intervention. Replay against a fresh browser."""

from __future__ import annotations

import json
from pathlib import Path

from playwright.sync_api import Error

from browserops_agent import product_evidence, trace
from evals.miniwob import (
    agency39,
    native35,
    panel39,
    rank37,
    replay34,
    replay37,
    replay38,
    run,
    run29,
    run38,
    wmreplay32,
)
from evals.miniwob import panels38 as p

check = replay38.check


def sources():
    return {
        **run38.sources(),
        **run29.hashes("agency39.py", "value39.py", "run39.py"),
        "product_evidence.py": p.sha(Path(product_evidence.__file__)),
    }


def header(uid, arm, engine, chrome, parent):
    return dict(
        study="R39",
        id=uid,
        arm=arm,
        engine=engine,
        files=sources(),
        chromium=chrome,
        assets=panel39.assets(),
        embed=rank37.DIGEST,
        panel=panel39.LOCK,
        actions=p.ACTIONS,
        calls=p.CALLS,
        parent=parent,
    )


def perform(session, arm, client, parent):
    client.reset(parent)
    log: dict = {}
    vectors: dict = {}
    fault = ""
    with session, rank37.capture(vectors):
        browser = native35.Browser(session)
        try:
            agency39.research(session.goal, arm, browser, client, log)
        except Error as exc:
            fault = "browser_" + type(exc).__name__
        except ValueError as exc:
            fault = "invalid_" + str(exc)[:100]
        host = session.audit()
        return dict(
            goal=session.goal,
            trace=session.trace,
            operations=browser.ops,
            host=host,
            verification=log,
            vectors=vectors,
            decisions=client.decisions,
            outcome=fault or ("success" if host.get("success") else "rejected"),
        )


def seal(folder, head, row):
    temporary = folder.with_name(folder.name + ".partial")
    if folder.exists() or temporary.exists():
        raise FileExistsError(folder)
    journal = trace.RunJournal(temporary)
    journal.append("run_started", head)
    journal.append("episode", row)
    journal.append("run_finished", dict(episodes=1))
    run38.read(temporary)
    temporary.rename(folder)


def verify(row, arm, parent):
    tape = replay37.Tape(row, arm)
    decisions = replay38.Decisions(row["decisions"], parent)
    log = {}
    with rank37.capture(row["vectors"], replay=True):
        try:
            agency39.research(row["goal"], arm, tape, decisions, log)
        except wmreplay32.RecordedFailure:
            check(row["outcome"].startswith(("invalid_", "browser_")), "unreported failure")
        except ValueError as exc:
            check(row["outcome"] == "invalid_" + str(exc)[:100], "different fault")
        else:
            check(
                row["outcome"] == ("success" if row["host"]["success"] else "rejected")
                and row["host"]["done"]
                and row["trace"][-1]["action"] == "submit",
                "different verdict",
            )
    check(
        tape.position == len(row["trace"]) <= p.ACTIONS + 1
        and tape.executed == len(row["operations"]),
        "action mismatch",
    )
    check(decisions.used == len(row["decisions"]) <= p.CALLS, "unbound decisions")
    check(row["verification"] == log, "decision trace mismatch")


def parent_of(folder, uid, engine, chrome):
    if folder.name == agency39.NEW:
        return "", []
    check(folder.name == agency39.FREE, "unknown treatment")
    h, row, origin = run38.read(folder.parent / agency39.NEW)
    check(h == header(uid, agency39.NEW, engine, chrome, ""), "wrong primary")
    return origin, row["decisions"]


def confirmed(folder, case, answers):
    h, row, key = run38.read(folder)
    replay38.engine_check(h["engine"])
    digest, turns = parent_of(folder, case["id"], h["engine"], h["chromium"])
    check(
        h == header(case["id"], folder.name, h["engine"], h["chromium"], digest)
        and row["goal"] == case["goal"],
        "mismatched case",
    )
    verify(row, folder.name, turns)
    metrics = replay34.coverage(row, answers)
    extra = replay34.extra_metrics(row["trace"], set(answers))
    check(extra.pop("extra") == metrics["replans"] <= 3 and not extra["repeat"], "invalid retry")
    repeat = json.loads((folder / "replay.json").read_bytes())
    result = replay38.compare(row, repeat["live"])
    check(repeat["journal"] == key and repeat["result"] == result, "changed replay")
    ok = all(result[k] for k in ("goal", "trace", "verdict")) and not result["halt"]
    return h, row, key, dict(**metrics, **extra, replay=ok)


def batch(args, client):
    root = args.directory
    engine = client.check()
    chrome = run.preflight()
    for case, answers in panel39.jobs(root, args.shard, args.workers):
        uid = case["id"]
        for arm in agency39.ARMS:
            folder = root / "runs" / uid / arm
            origin, turns = parent_of(folder, uid, engine, chrome)
            h = header(uid, arm, engine, chrome, origin)
            if not folder.exists():
                row = perform(panel39.session(root, case, answers), arm, client, turns)
                check(engine == client.check() and h["files"] == sources(), "runtime changed")
                seal(folder, h, row)
                print(uid, arm, "sealed", len(row["trace"]) - 1, len(row["decisions"]), flush=True)
            bound, row, digest = run38.read(folder)
            check(bound == h and case["goal"] == row["goal"], "different assignment")
            proof = folder / "replay.json"
            if not proof.exists():
                verify(row, arm, turns)
                live = replay38.repeat(panel39.session(root, case, answers), row)
                trace.write_json(
                    proof, dict(journal=digest, live=live, result=replay38.compare(row, live))
                )
            metrics = confirmed(folder, case, answers)[3]
            check(metrics["replay"], "browser replay mismatch")
            print(uid, arm, "verified", flush=True)


if __name__ == "__main__":
    panel39.launch(batch)
