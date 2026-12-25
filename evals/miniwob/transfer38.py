"""Run the same two 32B controllers on WDC product identities, on four offline origins."""

from __future__ import annotations

import argparse
from pathlib import Path

from browserops_agent import gateway
from evals.miniwob import local38, rank37, replay38, run, run29, run38, wdc38
from evals.miniwob import panels38 as p

ARMS = (p.OLD, p.NEW)


def assets():
    return run29.hashes("wdc38.py", "transfer38.py")


def lock():
    return {"manifest.json": wdc38.PANEL_SHA}


def batch(directory, client, arm=None):
    root = directory / "wdc"
    tasks, gold = wdc38.load(root)
    chromium = run.preflight()
    engine = client.check()
    for case in tasks:
        uid = case["id"]
        answers = gold[uid]
        for name in ARMS:
            if arm and name != arm:
                continue
            folder = directory / "transfer" / uid / name
            header = dict(
                study="R38",
                id=uid,
                arm=name,
                engine=engine,
                files=run38.sources(),
                chromium=chromium,
                assets=assets(),
                embed=rank37.DIGEST,
                panel=lock(),
                actions=p.ACTIONS,
                calls=p.CALLS,
                parent="",
            )
            if not folder.exists():
                run38.execute(folder, header, client, wdc38.Session(root, case, answers), [])
            if run38.read(folder)[0] != header:
                raise ValueError("different WDC experiment")
            if not (folder / "replay.json").exists():
                replay38.execute(
                    folder,
                    case,
                    answers,
                    assets(),
                    lock(),
                    chromium,
                    lambda c, g: wdc38.Session(root, c, g),
                )
            replay38.confirmed(folder, case, answers, assets(), lock())


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("directory", type=Path)
    cli.add_argument("--arm", choices=ARMS)
    args = cli.parse_args()
    with gateway.without_model_api_key():
        client = local38.Local()
        try:
            batch(args.directory, client, args.arm)
        finally:
            client.client.close()


if __name__ == "__main__":
    main()
