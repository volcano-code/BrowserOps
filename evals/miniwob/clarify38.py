"""Third disjoint WDC draw. Compare unchanged R38 and intent normalization with fresh calls."""

from __future__ import annotations

import argparse
import json
from contextlib import ExitStack
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

from browserops_agent import gateway, trace
from evals.miniwob import (
    audit38,
    intent38,
    local38,
    next38,
    rank37,
    replay38,
    run,
    run29,
    run38,
    veto38,
)
from evals.miniwob import panels38 as p
from evals.miniwob import wdc38 as w

check = replay38.check
LOCK = {
    "tasks.json": "44fb55238b8e0ede9540bb3ff18334a8cb71e466f77862e236a81e6f22db90bc",
    "gold.json": "6720ed58cf82526d192fdc6da8a5cadf721dc9a55aa42495dbb5f52624fe983f",
}
MODES = ("original", "normalized")


def assets():
    return {**veto38.assets(), **run29.hashes("intent38.py", "clarify38.py")}


def used(directory):
    first = next38._pairs(*w.load(directory / "wdc"))
    second = next38._pairs(*next38.load(directory / "extra"))
    check(len(first | second) == 16, "overlapping entities")
    return first | second


def build(directory, source):
    raw = source.read_bytes()
    check(w._digest(raw) == w.ZIP_SHA, "different WDC archive")
    with ZipFile(BytesIO(raw)) as archive:
        rows = w._rows(archive, w.SPLIT)
    check(w._products(rows) == w._catalogue(directory / "wdc"), "different catalogue")
    earlier = used(directory)
    remaining = [r for r in rows if w._url(r["id"]) not in earlier]
    tasks, keys, n = w._sample(remaining)
    check(len(remaining) == 984 and n == 366, "different draw")
    cases = [dict(row, id=f"w{i:02}") for i, row in enumerate(tasks, 9)]
    labels = {new["id"]: keys[old["id"]] for new, old in zip(cases, tasks, strict=True)}
    path = directory / "third"
    path.mkdir(exist_ok=True)
    for name, data in (("tasks.json", cases), ("gold.json", labels)):
        blob = w._encode(data)
        check(w._digest(blob) == LOCK[name], "third draw changed")
        file = path / name
        if not file.exists():
            file.write_bytes(blob)
        check(file.read_bytes() == blob, "changed data")


def load(directory, mode):
    check(mode in MODES, "unknown intent treatment")
    path = directory / "third"
    check(p.manifest(path) == LOCK, "third panel mismatch")
    cases = json.loads((path / "tasks.json").read_bytes())
    labels = json.loads((path / "gold.json").read_bytes())
    targets = next38._pairs(cases, labels)
    check(not targets & used(directory), "repeated product")
    check(targets <= w._catalogue(directory / "wdc").keys(), "unknown product")
    if mode == "normalized":
        cases = [dict(row, goal=intent38.canonicalize(row["goal"])) for row in cases]
        check(next38._pairs(cases, labels) == targets, "changed reference")
    return cases, labels


class Session(w.Session):
    def __init__(self, directory, mode, case, answers):
        cases, labels = load(directory, mode)
        check(case in cases and answers == labels[case["id"]], "misassigned case")
        self.goal = case["goal"]
        self.storefront = w.Storefront(w._catalogue(directory / "wdc"))
        self._grader = w._Grader(answers)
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


def batch(directory, mode, client):
    cases, labels = load(directory, mode)
    chromium = run.preflight()
    runtime = client.check()

    def factory(c, g):
        return Session(directory, mode, c, g)

    for case in cases:
        uid = case["id"]
        answers = labels[uid]
        folder = directory / "intent" / mode / uid / p.NEW
        head = dict(
            study="R38",
            id=uid,
            arm=p.NEW,
            engine=runtime,
            files=run38.sources(),
            chromium=chromium,
            assets=assets(),
            embed=rank37.DIGEST,
            panel=LOCK,
            actions=p.ACTIONS,
            calls=p.CALLS,
            parent="",
        )
        if not folder.exists():
            run38.execute(folder, head, client, factory(case, answers), [])
        check(run38.read(folder)[0] == head, "different intent study")
        if not (folder / "replay.json").exists():
            replay38.execute(folder, case, answers, assets(), LOCK, chromium, factory)
        _, row, digest, metrics = replay38.confirmed(folder, case, answers, assets(), LOCK)
        check(metrics["replay"], "different browser replay")
        if mode == "normalized" and not (folder / "no-veto.json").exists():
            data = veto38.execute(factory(case, answers), row)
            veto38.verify(row, data, answers)
            trace.write_json(folder / "no-veto.json", dict(parent=digest, observed=data))


def audit(directory):
    rows = {}
    late = []
    for mode in MODES:
        rows[mode] = []
        cases, labels = load(directory, mode)
        for case in cases:
            uid = case["id"]
            folder = directory / "intent" / mode / uid / p.NEW
            result = audit38.record(folder, case, labels[uid], assets(), LOCK)
            check(result["replay"] and not result["shared"], "unverified treatment")
            rows[mode].append(result)
            if mode == "normalized":
                _, row, digest = run38.read(folder)
                data = json.loads((folder / "no-veto.json").read_bytes())
                check(data["parent"] == digest, "different parent")
                late.append(dict(id=uid, **veto38.verify(row, data["observed"], labels[uid])))
    reference = rows["original"][0]
    check(
        len(list((directory / "intent").rglob("events.jsonl"))) == 8
        and all(
            r["engine"] == reference["engine"] and r["chromium"] == reference["chromium"]
            for batch in rows.values()
            for r in batch
        ),
        "different runtime",
    )
    return dict(
        rows=rows,
        totals={k: audit38.aggregate(v) for k, v in rows.items()},
        paired=audit38.compare(rows["normalized"], rows["original"]),
        late=late,
    )


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("directory", type=Path)
    cli.add_argument("action", choices=(*MODES, "audit", "build"))
    cli.add_argument("--source", type=Path)
    args = cli.parse_args()
    with gateway.without_model_api_key():
        if args.action == "build":
            build(args.directory, args.source)
        elif args.action == "audit":
            data = audit(args.directory)
            output = args.directory / "intent.json"
            if not output.exists():
                trace.write_json(output, data)
            check(json.loads(output.read_bytes()) == data, "different intent comparison")
            print(data["paired"])
        else:
            client = local38.Local()
            try:
                batch(args.directory, args.action, client)
            finally:
                client.client.close()


if __name__ == "__main__":
    main()
