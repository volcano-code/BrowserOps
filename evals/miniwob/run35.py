"""Run a local-only R35 arm, one browser context and immutable journal per case."""

from __future__ import annotations

import argparse
import os
from pathlib import Path

from playwright.sync_api import Error

from browserops_agent import gateway, trace
from evals.miniwob import catalog31, inference33, native33, run, run29, run33, run34
from evals.miniwob import panels35 as p


def sources(arm):
    extra = (
        []
        if arm == p.OLD
        else ["planning35.py", "native35.py", "attributes35.py", "routes35.py", "recovery34.py"]
    )
    return {
        **run34.sources(p.OLD),
        **run29.hashes("run35.py", "panels35.py", *extra),
    }


def research(goal, arm, browser, ask, log):
    if arm == p.OLD:
        return run34.research(goal, arm, browser, ask, log)
    if arm not in p.ARMS:
        raise ValueError("unregistered policy")
    from evals.miniwob import planning35

    return planning35.research(goal, arm, browser, ask, log)


def components(arm):
    if arm == p.OLD:
        return native33.Session, run33.Browser
    from evals.miniwob import native35

    return native35.Session, native35.Browser


def execute(folder, root, info, chromium, panel, arm, case, client):
    if folder.exists():
        raise FileExistsError(folder)
    files = sources(arm)
    journal = trace.RunJournal(folder)
    head = dict(
        study="R35",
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
    )
    journal.append("run_started", head)
    client.decisions = []
    log = {}
    fault = ""
    session_type, browser_type = components(arm)
    with session_type(root, case["task"], evidence=folder / "images") as session:
        browser = browser_type(session)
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
            outcome=fault or ("success" if host["success"] else "rejected"),
        )
    if sources(arm) != files:
        raise RuntimeError("source changed during trial")
    journal.append("episode", row)
    journal.append("run_finished", dict(episodes=1))
    trace.verify_journal(journal.path)
    print(
        panel, arm, folder.name, fault or "sealed", len(client.decisions), browser.used, flush=True
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--panel", choices=p.CASES)
    parser.add_argument("--arm", choices=p.ARMS)
    parser.add_argument("--index", type=int)
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()
    if args.index is not None and (
        not args.panel or not 1 <= args.index <= len(p.CASES[args.panel])
    ):
        parser.error("index requires a valid panel and case")
    root = Path(os.environ["BROWSEROPS_WEBMALL_ROOT"])
    registry = list(p.registry())
    available = set(catalog31.tasks(root))
    if not all(c["task"] in available for _, _, _, c in registry):
        raise ValueError("unavailable upstream tasks")
    os.environ.pop("DEEPSEEK_API_KEY", None)
    with gateway.without_model_api_key():
        client = inference33.Inference(p.ENGINE)
        try:
            chromium = run.preflight()
            info = client.check()
            for panel, arm, i, case in registry:
                if args.panel and panel != args.panel or args.arm and arm != args.arm:
                    continue
                if args.index and i != args.index:
                    continue
                folder = run33.folder_for(args.directory, p.ENGINE, panel, arm, i)
                if args.resume and folder.exists():
                    from evals.miniwob import replay35

                    head, _, _ = replay35.read(folder)
                    if (
                        head["case"] != case
                        or head["arm"] != arm
                        or head["digest"] != info["digest"]
                    ):
                        raise ValueError("different trial")
                    continue
                if info != client.check():
                    raise ValueError("changed model")
                execute(folder, root, info, chromium, panel, arm, case, client)
            if info != client.check():
                raise ValueError("changed model")
        finally:
            client.client.close()


if __name__ == "__main__":
    main()
