"""Run the independently authored layout challenge on local 14B only."""

from __future__ import annotations

import argparse
import importlib
from pathlib import Path

from browserops_agent import gateway, trace
from evals.miniwob import inference33, run, run29, run33, uirun33
from evals.miniwob import panels33 as p


def benchmark():
    return importlib.import_module("evals.miniwob.layout33")


def sources():
    return {
        **run33.sources(True),
        **run29.hashes("layout33.py", "layoutstudy33.py", "cross30.py", "todo29.py"),
    }


def execute(root, arm):
    workload = benchmark()
    client = inference33.Inference("local14")
    try:
        info = client.check()
        chromium = run.preflight()
        for i, case in enumerate(workload.CASES, 1):
            folder = run33.folder_for(root, "local14", "layout", arm, i)
            if folder.exists():
                raise FileExistsError(folder)
            head = dict(
                study="R33",
                case=case,
                engine="local14",
                panel="layout",
                arm=arm,
                **info,
                chromium=chromium,
                files=sources(),
                assets="layout33",
                actions=uirun33.LIMIT,
                calls=p.CALL_LIMIT,
            )
            journal = trace.RunJournal(folder)
            journal.append("run_started", head)
            client.decisions = []
            row = workload.execute(folder, case, arm, client)
            if head["files"] != sources() or info != client.check():
                raise ValueError("environment changed")
            journal.append("episode", dict(**row, decisions=client.decisions))
            journal.append("run_finished", dict(episodes=1))
            trace.verify_journal(journal.path)
            print(
                arm,
                case["task"],
                row["outcome"],
                row["raw_reward"],
                len(client.decisions),
                flush=True,
            )
    finally:
        client.client.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--arm", choices=p.UI, required=True)
    args = parser.parse_args()
    with gateway.without_model_api_key():
        execute(args.directory, args.arm)
