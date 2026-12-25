"""Run the original R36 policy and the R37 WebMall factorial contrasts locally."""

from __future__ import annotations

import argparse
import os
from pathlib import Path

import httpx
from playwright.sync_api import Error

from browserops_agent import gateway, trace
from evals.miniwob import (
    catalog31,
    focus36,
    focus37,
    inference33,
    native35,
    native37,
    rank37,
    run,
    run29,
    run33,
    run36,
)
from evals.miniwob import panels37 as p


def sources():
    return {
        **run36.sources(p.OLD),
        **run29.hashes(
            "run37.py",
            "panels37.py",
            "focus37.py",
            "native37.py",
            "rank37.py",
            "yield37.py",
            "challenge36.py",
        ),
    }


def local():
    client = inference33.Inference(p.ENGINE)
    client.client.close()
    client.client = httpx.Client(
        base_url=rank37.endpoint("BROWSEROPS_QWEN_PORT", 11434), timeout=300, trust_env=False
    )
    return client


def research(goal, arm, browser, ask, log):
    return (focus36 if arm == p.OLD else focus37).research(goal, arm, browser, ask, log)


def execute(folder, root, info, chromium, panel, arm, case, client):
    if folder.exists():
        raise FileExistsError(folder)
    files = sources()
    journal = trace.RunJournal(folder)
    head = dict(
        study="R37",
        case=case,
        engine=p.ENGINE,
        panel=panel,
        arm=arm,
        **info,
        chromium=chromium,
        files=files,
        assets=catalog31.MANIFEST,
        actions=p.ACTION_LIMIT,
        calls=p.CALL_LIMIT,
        embed=rank37.DIGEST,
    )
    journal.append("run_started", head)
    client.decisions = []
    log: dict = {}
    evidence: dict = {}
    fault = ""
    with native37.Session(root, case["task"], evidence=folder / "images") as session:
        browser = native35.Browser(session)
        with rank37.capture(evidence):
            try:
                research(session.goal, arm, browser, client, log)
            except Error as exc:
                fault = "browser_" + type(exc).__name__
            except ValueError as exc:
                fault = "invalid_" + str(exc)[:100]
        host = session.audit()
        row = dict(
            **case,
            goal=session.goal,
            trace=session.trace,
            operations=browser.ops,
            host=host,
            verification=log,
            decisions=client.decisions,
            vectors=evidence,
            outcome=fault or ("success" if host["success"] else "rejected"),
        )
    if sources() != files or info != client.check():
        raise RuntimeError("source or model changed during trial")
    journal.append("episode", row)
    journal.append("run_finished", dict(episodes=1))
    trace.verify_journal(journal.path)
    print(
        panel, arm, folder.name, fault or "sealed", len(client.decisions), browser.used, flush=True
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--arm", choices=p.ARMS)
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()
    root = Path(os.environ["BROWSEROPS_WEBMALL_ROOT"])
    with gateway.without_model_api_key():
        client = local()
        try:
            chromium = run.preflight()
            info = client.check()
            if info["digest"] != p.DIGEST:
                raise ValueError("unexpected Qwen weights")
            for panel, arm, i, case in p.registry():
                if args.arm and args.arm != arm:
                    continue
                folder = run33.folder_for(args.directory, p.ENGINE, panel, arm, i)
                if args.resume and folder.exists():
                    from evals.miniwob import replay37

                    h, _, _ = replay37.read(folder)
                    if h["case"] != case or h["arm"] != arm:
                        raise ValueError("bad resume")
                    continue
                execute(folder, root, info, chromium, panel, arm, case, client)
        finally:
            client.client.close()


if __name__ == "__main__":
    main()
