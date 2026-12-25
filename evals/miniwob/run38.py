"""Local, fixed-budget, matched WebMall trials. Never supply the planner with test metadata."""

from __future__ import annotations

import argparse
import os
from contextlib import ExitStack
from pathlib import Path

from playwright.sync_api import Error

from browserops_agent import gateway, trace
from evals.miniwob import (
    agency38,
    catalog31,
    local38,
    native32,
    native35,
    native37,
    rank37,
    run,
    run29,
    run37,
)
from evals.miniwob import panels38 as p


class Session(native37.Session):
    """Bind a held-out task to the original read-only stores and the original grader."""

    def __init__(self, root, case, answers):
        self.goal = case["goal"]
        self._grader = native32.Grader(root, answers)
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


def sources():
    return {
        **run37.sources(),
        **run29.hashes(
            "panels38.py",
            "local38.py",
            "agency38.py",
            "evidence38.py",
            "relations38.py",
            "value38.py",
            "adjudicate37.py",
            "fit38.py",
            "run38.py",
        ),
    }


def read(folder):
    items = trace.verify_journal(folder / "events.jsonl")
    if [r["event"] for r in items] != ["run_started", "episode", "run_finished"] or items[-1][
        "payload"
    ] != {"episodes": 1}:
        raise ValueError("unfinished episode")
    h, row, key = items[0]["payload"], items[1]["payload"], items[-1]["sha256"]
    if not isinstance(h, dict) or not isinstance(row, dict) or not isinstance(key, str):
        raise ValueError("bad episode")
    return h, row, key


def execute(folder, header, client, session, parent):
    if folder.exists():
        raise FileExistsError(folder)
    client.reset(parent)
    log: dict = {}
    vectors: dict = {}
    fault = ""
    with session, rank37.capture(vectors):
        browser = native35.Browser(session)
        try:
            agency38.research(session.goal, header["arm"], browser, client, log)
        except Error as exc:
            fault = "browser_" + type(exc).__name__
        except ValueError as exc:
            fault = "invalid_" + str(exc)[:100]
        host = session.audit()
        row = dict(
            goal=session.goal,
            trace=session.trace,
            operations=browser.ops,
            host=host,
            verification=log,
            vectors=vectors,
            decisions=client.decisions,
            outcome=fault or ("success" if host["success"] else "rejected"),
        )
    if client.check() != header["engine"] or header["files"] != sources():
        raise ValueError("model or policy changed")
    temp = folder.with_name(folder.name + ".partial")
    journal = trace.RunJournal(temp)
    journal.append("run_started", header)
    journal.append("episode", row)
    journal.append("run_finished", dict(episodes=1))
    read(temp)
    temp.rename(folder)
    print(
        header["id"],
        header["arm"],
        fault or "sealed",
        browser.used,
        sum(not turn["shared"] for turn in client.decisions),
        len(client.decisions),
        flush=True,
    )


def batch(args, client):
    root = Path(os.environ["BROWSEROPS_WEBMALL_ROOT"])
    cases, gold = p.load(args.directory / "panel", p.LOCK)
    engine = client.check()
    chromium = run.preflight()
    files = sources()
    for i, (uid, case) in enumerate(cases.items()):
        if i % args.workers != args.worker:
            continue
        for arm in p.ARMS:
            if args.arm and arm != args.arm:
                continue
            base = args.directory / "mall" / uid
            parent = []
            origin = ""
            if arm not in (p.NEW, p.OLD):
                prev, row, origin = read(base / p.NEW)
                if (prev["id"], prev["arm"], prev["files"], prev["engine"], row["goal"]) != (
                    uid,
                    p.NEW,
                    files,
                    engine,
                    case["goal"],
                ):
                    raise ValueError("invalid parent")
                parent = row["decisions"]
            header = dict(
                study="R38",
                id=uid,
                arm=arm,
                engine=engine,
                files=files,
                chromium=chromium,
                assets=catalog31.MANIFEST,
                embed=rank37.DIGEST,
                panel=p.LOCK,
                actions=p.ACTIONS,
                calls=p.CALLS,
                parent=origin,
            )
            folder = base / arm
            if args.resume and folder.exists():
                if read(folder)[0] != header:
                    raise ValueError("assignment changed")
                continue
            execute(folder, header, client, Session(root, case, gold[uid]), parent)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--arm", choices=p.ARMS)
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--worker", type=int, default=0)
    args = parser.parse_args()
    if not 0 <= args.worker < args.workers <= len(p.IDS):
        parser.error("invalid shard")
    with gateway.without_model_api_key():
        client = local38.Local()
        try:
            batch(args, client)
        finally:
            client.client.close()


if __name__ == "__main__":
    main()
