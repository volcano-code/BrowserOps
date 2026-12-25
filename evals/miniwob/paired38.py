"""Post-hoc R37 controls for the second WDC draw, separate from the original comparison."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from browserops_agent import gateway, trace
from evals.miniwob import audit38, local38, rank37, replay38, run, run29, run38, veto38
from evals.miniwob import panels38 as p

check = replay38.check


def assets():
    return {**veto38.assets(), **run29.hashes("paired38.py")}


def batch(directory, client):
    base, path, cases, gold, session, _, lock = veto38.panel(directory, True)
    chromium = run.preflight()
    runtime = client.check()
    for case in cases:
        uid = case["id"]
        answers = gold[uid]
        folder = base / uid / p.OLD
        header = dict(
            study="R38",
            id=uid,
            arm=p.OLD,
            engine=runtime,
            files=run38.sources(),
            chromium=chromium,
            assets=assets(),
            embed=rank37.DIGEST,
            panel=lock,
            actions=p.ACTIONS,
            calls=p.CALLS,
            parent="",
        )

        def factory(c, g):
            return session(path, c, g)

        if not folder.exists():
            run38.execute(folder, header, client, factory(case, answers), [])
        check(run38.read(folder)[0] == header, "different supplementary control")
        if not (folder / "replay.json").exists():
            replay38.execute(folder, case, answers, assets(), lock, chromium, factory)
        replay38.confirmed(folder, case, answers, assets(), lock)


def audit(directory) -> dict:
    base, _, cases, gold, _, files, lock = veto38.panel(directory, True)
    trials = []
    for case in cases:
        for name, source in ((p.OLD, assets()), (p.NEW, files)):
            uid = case["id"]
            row = audit38.record(base / uid / name, case, gold[uid], source, lock)
            check(row["id"] == uid and row["arm"] == name and row["replay"], "unpaired replay")
            trials.append(row)
    check(
        len(trials) == len(list(base.rglob("events.jsonl"))) == 8
        and all(
            r["engine"] == trials[0]["engine"] and r["chromium"] == trials[0]["chromium"]
            for r in trials
        ),
        "unmatched continuation",
    )
    return dict(rows=trials, results=audit38.group(trials, (p.OLD, p.NEW)))


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("directory", type=Path)
    cli.add_argument("action", choices=("control", "audit"))
    args = cli.parse_args()
    with gateway.without_model_api_key():
        if args.action == "control":
            client = local38.Local()
            try:
                batch(args.directory, client)
            finally:
                client.client.close()
        else:
            result = audit(args.directory)
            path = args.directory / "paired.json"
            if not path.exists():
                trace.write_json(path, result)
            check(json.loads(path.read_bytes()) == result, "changed WDC continuation")
            print(result["results"]["paired"])


if __name__ == "__main__":
    main()
