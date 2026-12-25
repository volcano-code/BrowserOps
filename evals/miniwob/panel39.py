"""Pinned R39 panel. Use the R38 protocol unchanged for the two historical controls."""

from __future__ import annotations

import argparse
import json
import os
from contextlib import ExitStack
from pathlib import Path

from browserops_agent import gateway
from evals.miniwob import (
    catalog31,
    local38,
    native35,
    rank37,
    replay38,
    run,
    run29,
    run38,
    wdc38,
)
from evals.miniwob import panels38 as p

LOCK = {
    "tasks.json": "bb4bc99216019ede7d017377596bb2128c31f18704de29a5f82cbf66e03732be",
    "gold.json": "7474b0c09880bc435e5cb52d3a91e9ca8aee3d73f4d2d4cc002654a4e37da02b",
}
CONTROLS = (p.NEW, p.SIMPLE)
check = replay38.check


def load(root):
    path = root / "panel"
    check(p.manifest(path) == LOCK, "changed holdout")
    cases = json.loads((path / "tasks.json").read_bytes())
    gold = json.loads((path / "gold.json").read_bytes())
    check([c["id"] for c in cases] == [f"c{i:02}" for i in range(1, 21)], "wrong task order")
    check(set(gold) == {c["id"] for c in cases}, "labels")
    used = set()
    for c in cases:
        answers = gold[c["id"]]
        links = answers + native35.references(c["goal"])
        check(
            answers
            and len(set(links)) == len(links)
            and not used.intersection(links)
            and all(map(p.valid, links)),
            "invalid or repeated target",
        )
        used.update(links)
    return cases, gold


def assets():
    return {**catalog31.MANIFEST, **run29.hashes("wdc38.py", "panel39.py")}


class Offline(wdc38.Session):
    def __init__(self, directory, case, answers):
        cases, labels = load(directory)
        check(
            case in cases and case["family"] == "wdc" and answers == labels[case["id"]],
            "wrong assignment",
        )
        catalogue = wdc38._catalogue(directory / "wdc")
        refs = native35.references(case["goal"])
        check(
            len(refs) == len(answers) == 1 and set(refs + answers) <= catalogue.keys(),
            "missing pair",
        )
        self.goal = case["goal"]
        self.storefront = wdc38.Storefront(catalogue)
        self._grader = wdc38._Grader(answers)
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


def session(root, case, answers):
    if case["family"] == "wdc":
        return Offline(root, case, answers)
    return run38.Session(Path(os.environ["BROWSEROPS_WEBMALL_ROOT"]), case, answers)


def jobs(root, shard, workers):
    cases, gold = load(root)
    for i, c in enumerate(cases):
        if i % workers == shard:
            yield c, gold[c["id"]]


def control(args, client):
    root = args.directory
    engine = client.check()
    chrome = run.preflight()

    def factory(c, g):
        return session(root, c, g)

    for c, answers in jobs(root, args.shard, args.workers):
        uid = c["id"]
        origin = ""
        parent = []
        for arm in CONTROLS:
            folder = root / "runs" / uid / arm
            head = dict(
                study="R38",
                id=uid,
                arm=arm,
                engine=engine,
                files=run38.sources(),
                chromium=chrome,
                assets=assets(),
                embed=rank37.DIGEST,
                panel=LOCK,
                actions=p.ACTIONS,
                calls=p.CALLS,
                parent=origin,
            )
            if not folder.exists():
                run38.execute(folder, head, client, factory(c, answers), parent)
            check(run38.read(folder)[0] == head, "unmatched control")
            if not (folder / "replay.json").exists():
                replay38.execute(folder, c, answers, assets(), LOCK, chrome, factory)
            _, row, origin, metrics = replay38.confirmed(folder, c, answers, assets(), LOCK)
            check(metrics["replay"], "control replay mismatch")
            parent = row["decisions"]


def launch(fn):
    cli = argparse.ArgumentParser(description=fn.__doc__)
    cli.add_argument("directory", type=Path)
    cli.add_argument("--shard", type=int, default=0)
    cli.add_argument("--workers", type=int, default=1)
    args = cli.parse_args()
    if not 0 <= args.shard < args.workers <= 20:
        cli.error("bad shard")
    with gateway.without_model_api_key():
        client = local38.Local()
        try:
            fn(args, client)
        finally:
            client.client.close()


if __name__ == "__main__":
    launch(control)
