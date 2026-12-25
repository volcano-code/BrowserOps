"""Frozen matched shopping study. The policy sees a goal and a browser, never the grader."""

from __future__ import annotations

import argparse
import json
from contextlib import ExitStack
from pathlib import Path
from urllib.parse import urlsplit

from browserops_agent import execution, gateway, trace
from evals.miniwob import (
    local38,
    native35,
    rank37,
    replay34,
    replay37,
    replay38,
    run,
    run29,
    run38,
    run39,
    run40,
    wdc38,
)
from evals.miniwob import (
    panels38 as p,
)

LOCK = {
    "panel": {
        "tasks.json": "83c88de6d978ccd23a6efa0eb7f0eb237e592bdeb3ff3e24b0c9a84c8997c599",
        "gold.json": "f3dfafa42d661840279b7eb6780ae16917b1878a4cf78ab9837a014dce1a57f0",
    },
    "regression": {
        "tasks.json": "957deb15330b1d8c561cb8b6aa742dcad44fd7ab3918d468f16a8127b07d3c29",
        "gold.json": "f439fbcf4ad21f58a27fef0e5114a51823c9aec2e60c9daca583dd4971f77ffc",
    },
}
CATALOG = "46ce9ee6a39797a36c2434b29b18742533f73273f396e5ed0391c27978d2c8c7"
OLD = run40.COVER
PRIOR = run40.NEW
NEW = "adaptive41"
FIXED = "fixed41"
PLAIN = "plain41"
ARMS = (OLD, PRIOR, NEW, FIXED, PLAIN)
check = replay38.check


def assignments(root):
    seen = set()
    for group, lock in LOCK.items():
        path = root / group
        check(p.manifest(path) == lock, "changed panel")
        gold = json.loads((path / "gold.json").read_bytes())
        for c in json.loads((path / "tasks.json").read_bytes()):
            answers = gold[c["id"]]
            urls = answers + native35.references(c["goal"])
            check(
                answers
                and len(set(urls)) == len(urls)
                and all(map(p.valid, urls))
                and not seen.intersection(urls),
                "overlap",
            )
            seen.update(urls)
            yield group, c, answers


class Offline(wdc38.Session):
    def __init__(self, root, case, answers):
        path = root / "panel/catalog.json"
        check(p.sha(path) == CATALOG, "catalogue changed")
        catalogue = json.loads(path.read_bytes())
        self.goal = case["goal"]
        refs = native35.references(self.goal)
        check(
            len(refs) == len(answers) == 1
            and set(refs + answers) <= catalogue.keys()
            and urlsplit(refs[0]).netloc != urlsplit(answers[0]).netloc,
            "invalid cross-store assignment",
        )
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


def session(root, c, g):
    if c["id"].startswith("q") and c["family"] == "wdc":
        return Offline(root, c, g)
    return run40.session(root, c, g)


def policy(arm):
    check(arm in ARMS, "unknown strategy")
    if arm in (OLD, PRIOR):
        return run40.policy(arm)
    from evals.miniwob import agency41

    return agency41.research


def sources(arm):
    files = {**run40.sources(OLD), **run29.hashes("run41.py")}
    if arm not in (OLD, PRIOR):
        from browserops_agent import part_numbers, routing41

        files.update(run29.hashes("agency41.py"))
        for mod in (routing41, part_numbers):
            if not mod.__file__:
                raise RuntimeError("source unavailable")
            path = Path(mod.__file__)
            files[path.name] = p.sha(path)
    return files


def header(group, c, arm, engine, chrome, parent):
    return dict(
        run39.header(c["id"], arm, engine, chrome, parent),
        study="R41",
        catalog=CATALOG,
        files=sources(arm),
        group=group,
        panel=LOCK[group],
    )


def verify(row, arm, parent):
    tape = replay37.Tape(row, arm)
    turns = replay38.Decisions(row["decisions"], parent)
    log = {}
    with rank37.capture(row["vectors"], replay=True):
        policy(arm)(row["goal"], arm, tape, turns, log)
    check(
        tape.position == len(row["trace"]) <= p.ACTIONS + 1
        and tape.executed == len(row["operations"]),
        "actions",
    )
    check(turns.used == len(row["decisions"]) <= p.CALLS and turns.used > 0, "decisions")
    check(
        row["verification"] == log
        and row["host"]["done"]
        and row["trace"][-1]["action"] == "submit",
        "incomplete",
    )


def inputs(folder, group, c, arm, engine, chrome):
    if arm in (OLD, NEW):
        return "", []
    origin = OLD if arm == PRIOR else NEW
    h, row, digest = run38.read(folder.parent / origin)
    check(
        h == header(group, c, origin, engine, chrome, "") and row["goal"] == c["goal"],
        "wrong parent",
    )
    return digest, row["decisions"]


def confirmed(folder, group, c, g):
    arm = folder.name
    h, row, key = run38.read(folder)
    replay38.engine_check(h["engine"])
    parent, turns = inputs(folder, group, c, arm, h["engine"], h["chromium"])
    check(
        h == header(group, c, arm, h["engine"], h["chromium"], parent) and row["goal"] == c["goal"],
        "wrong assignment",
    )
    verify(row, arm, turns)
    stats = replay34.coverage(row, g)
    repeat = json.loads((folder / "replay.json").read_bytes())
    result = replay38.compare(row, repeat["live"])
    check(
        repeat["journal"] == key
        and repeat["result"] == result
        and all(result[k] for k in ("goal", "trace", "verdict"))
        and not result["halt"],
        "browser mismatch",
    )
    return h, row, key, stats


def trial(root, group, c, g, arm, engine, chrome, client):
    folder = root / "runs" / c["id"] / arm
    parent, turns = inputs(folder, group, c, arm, engine, chrome)
    head = header(group, c, arm, engine, chrome, parent)
    db = folder.with_suffix(".sqlite")
    if not folder.exists():
        with execution.checkpoint(db, head) as journal:
            row = execution.episode(
                session=session(root, c, g),
                policy=policy(arm),
                arm=arm,
                model=client,
                browser_factory=native35.Browser,
                capture=rank37.capture,
                parent=turns,
                journal=journal,
                signature=local38.signature,
                replay=replay38.Decisions,
            )
            check(client.check() == engine and head["files"] == sources(arm), "runtime drift")
            verify(row, arm, turns)
            run39.seal(folder, head, row)
    bound, row, key = run38.read(folder)
    check(bound == head and row["goal"] == c["goal"], "wrong case")
    proof = folder / "replay.json"
    if not proof.exists():
        live = replay38.repeat(session(root, c, g), row)
        trace.write_json(proof, dict(journal=key, live=live, result=replay38.compare(row, live)))
    confirmed(folder, group, c, g)
    db.unlink(missing_ok=True)
    print(c["id"], arm, "verified", flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    parser.add_argument("--mode", choices=("baseline", "treatment", "all"), default="all")
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--shard", type=int, default=0)
    args = parser.parse_args()
    if not 0 <= args.shard < args.workers <= 28:
        parser.error("invalid shard")
    arms = {"baseline": ARMS[:2], "treatment": ARMS[2:], "all": ARMS}[args.mode]
    with gateway.without_model_api_key():
        client = local38.Local()
        try:
            engine = client.check()
            chrome = run.preflight()
            for i, (group, c, g) in enumerate(assignments(args.directory)):
                if i % args.workers == args.shard:
                    for arm in arms if group == "panel" else [a for a in arms if a in (OLD, NEW)]:
                        trial(args.directory, group, c, g, arm, engine, chrome, client)
        finally:
            client.client.close()


if __name__ == "__main__":
    main()
