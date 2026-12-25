"""Run one independent case per sealed journal. Keep the grader out of model inputs."""

from __future__ import annotations

import argparse
import os
from pathlib import Path

from playwright.sync_api import Error

from browserops_agent import gateway, trace
from evals.miniwob import (
    catalog31,
    inference33,
    native33,
    planning33,
    run,
    run29,
    uirun33,
)
from evals.miniwob import panels33 as p


def sources(ui):
    files = ["inference33", "panels33", "run33"]
    if ui:
        files += ["uirun33", "surface33", "surface32", "anchors32", "hybrid32", "supp32"]
    else:
        files += ["planning33", "search32", "research31", "catalog31", "native32", "native33"]
    return run29.hashes(*(f + ".py" for f in files))


class Browser:
    def __init__(self, session):
        self.session = session
        self.ops: list[dict] = []
        self.has_next = False

    @property
    def used(self):
        return len(self.session.trace) - 1

    def perform(self, op, *args):
        maximum = {"search": 3, "inspect": 2, "next_page": 2, "submit": 3}
        if self.used + maximum[op] > p.ACTION_LIMIT:
            raise ValueError("insufficient action budget")
        row = dict(op=op, args=list(args), start=len(self.session.trace))
        self.ops.append(row)
        result = getattr(self.session, op)(*args)
        row["end"] = len(self.session.trace)
        if op in ("search", "next_page"):
            self.has_next = self.session.trace[-1]["has_next"]
        return result

    def search(self, shop, term):
        return self.perform("search", shop, term)

    def next_page(self, shop):
        return self.perform("next_page", shop)

    def inspect(self, shop, i):
        return self.perform("inspect", shop, i)

    def submit(self, urls):
        return self.perform("submit", urls)


def webmall(folder, root, case, arm, ask):
    with native33.Session(root, case["task"], evidence=folder / "images") as session:
        browser = Browser(session)
        fault = ""
        try:
            planning33.research(session.goal, arm, browser, ask)
        except Error as exc:
            fault = "browser_" + type(exc).__name__
        except ValueError as exc:
            fault = "invalid_" + str(exc)[:100]
        host = session.audit()
        return dict(
            **case,
            goal=session.goal,
            trace=session.trace,
            operations=browser.ops,
            host=host,
            outcome=fault or ("success" if host["success"] else "rejected"),
        )


def folder_for(root, engine, panel, arm, index):
    return root / engine / panel / arm / str(index)


def run_one(folder, root, info, chromium, engine, panel, arm, case, client):
    ui = panel == "repair"
    head = dict(
        study="R33",
        case=case,
        engine=engine,
        panel=panel,
        arm=arm,
        **info,
        chromium=chromium,
        files=sources(ui),
        assets=run.HTML if ui else catalog31.MANIFEST,
        actions=uirun33.LIMIT if ui else p.ACTION_LIMIT,
        calls=p.CALL_LIMIT,
    )
    if folder.exists():
        raise FileExistsError(folder)
    journal = trace.RunJournal(folder)
    journal.append("run_started", head)
    client.decisions = []
    row: dict = (uirun33.execute if ui else webmall)(folder, root, case, arm, client)
    if sources(ui) != head["files"]:
        raise RuntimeError("changed source")
    journal.append("episode", dict(**row, decisions=client.decisions))
    journal.append("run_finished", dict(episodes=1))
    trace.verify_journal(journal.path)
    print(
        engine,
        panel,
        arm,
        case["task"],
        case["seed"],
        row["outcome"],
        row["host"]["score"] if not ui else row["raw_reward"],
        len(client.decisions),
        len(row["frames"] if ui else row["trace"]) - 1,
        flush=True,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--engine", choices=("local", "local14", "cloud"), required=True)
    parser.add_argument("--panel", choices=p.CASES, required=True)
    parser.add_argument("--arm", required=True)
    parser.add_argument("--index", type=int)
    parser.add_argument("--root", type=Path)
    parser.add_argument("--flash-cap-fen", type=int)
    parser.add_argument("--key-file", type=Path)
    args = parser.parse_args()
    if args.arm not in p.arms(args.panel):
        parser.error("unregistered policy")
    cases = p.cases(args.panel)
    if args.index is not None and not 1 <= args.index <= len(cases):
        parser.error("unknown index")
    if args.panel == "repair":
        if not args.root:
            parser.error("MiniWoB++ checkout missing")
        root = args.root
        run.html_url(root)
    else:
        root = Path(os.environ["BROWSEROPS_WEBMALL_ROOT"])
        catalog31.frontend(root)
        registered = catalog31.tasks(root)
        if not all(c["task"] in registered for c in cases):
            raise ValueError("missing upstream task")
    key = os.environ.pop("DEEPSEEK_API_KEY", "") if args.engine == "cloud" else ""
    ledger = None
    if args.engine == "cloud":
        if not args.flash_cap_fen:
            parser.error("cloud requires explicit spending cap")
        if args.key_file:
            key = inference33.key_from_file(args.key_file)
        ledger = inference33.Ledger(
            args.directory / "cloud-usage.jsonl", args.flash_cap_fen * 10_000
        )
    elif args.key_file or args.flash_cap_fen:
        parser.error("local inference accepts no cloud options")
    with gateway.without_model_api_key():
        client = inference33.Inference(args.engine, key=key, ledger=ledger)
        try:
            info = client.check()
            chromium = run.preflight()
            for i, case in enumerate(cases, 1):
                if args.index is not None and i != args.index:
                    continue
                folder = folder_for(args.directory, args.engine, args.panel, args.arm, i)
                run_one(
                    folder, root, info, chromium, args.engine, args.panel, args.arm, case, client
                )
            if info != client.check():
                raise ValueError("model settings changed")
        finally:
            client.client.close()


if __name__ == "__main__":
    main()
