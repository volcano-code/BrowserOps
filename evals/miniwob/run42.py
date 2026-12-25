"""Frozen matched shopping study. The policy sees a goal and a browser, never the grader."""

from __future__ import annotations

import argparse
import json
from contextlib import ExitStack
from pathlib import Path
from urllib.parse import urlsplit

from browserops_agent import execution, gateway, trace
from evals.miniwob import (
    intent41,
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
        "tasks.json": "a4e9bb78df28966755a8ae9d148dde6082d9e4e1eb51866292ae601890897b11",
        "gold.json": "38f2101c75463dd82c3a2921a177c9eb4bc95d9b08f536ca3e6564c10d2e5097",
    }
}
CATALOG = "7e63cde8e4d1abc719b9c77e63f61d3a20a886301370a9256d343bee526120cc"
OLD = intent41.NAME
NEW = "entity42"
SIMPLE, LEXICAL, RAW, FIXED = "no_alignment42", "no_dense42", "raw42", "fixed42"
ARMS = (OLD, NEW, SIMPLE, LEXICAL, RAW, FIXED)
check = replay38.check


def arms_for(c):
    # Alternate four-store blocks, balancing 16 single and 8 multiple-match tasks.
    return ARMS if c["family"] != "literal" and (int(c["id"][1:]) - 1) // 4 % 2 == 0 else ARMS[:2]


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


class SetGrader(wdc38._Grader):
    """Reuse the exact URL scorer with one or more distinct counterpart listings."""

    def __init__(self, answers):
        self.answers = set(answers)
        self.seen = set()
        check(bool(self.answers) and len(answers) == len(self.answers), "invalid target set")


class Offline(wdc38.Session):
    def __init__(self, root, case, answers):
        path = root / "panel/catalog.json"
        check(p.sha(path) == CATALOG, "catalogue changed")
        catalogue = json.loads(path.read_bytes())
        self.goal = case["goal"]
        refs = native35.references(self.goal)
        check(
            len(refs) == 1
            and len(answers) >= 1
            and set(refs + answers) <= catalogue.keys()
            and all(urlsplit(refs[0]).netloc != urlsplit(a).netloc for a in answers),
            "invalid cross-store assignment",
        )
        self.storefront = wdc38.Storefront(catalogue)
        self._grader = SetGrader(answers)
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
    if c["family"] != "literal":
        return Offline(root, c, g)
    return run40.session(root, c, g)


def policy(arm):
    check(arm in ARMS, "unknown arm")
    if arm == OLD:
        return intent41.research
    from evals.miniwob import agency42

    return agency42.research


def sources(arm):
    files = {**intent41.sources(), **run29.hashes("run42.py")}
    if arm != OLD:
        from browserops_agent import entity42

        if not entity42.__file__:
            raise RuntimeError("source unavailable")
        files.update(run29.hashes("agency42.py"))
        files["entity42.py"] = p.sha(Path(entity42.__file__))
        files["model42.json"] = p.sha(entity42.WEIGHTS)
    return files


def header(group, c, arm, engine, chrome, parent):
    return dict(
        run39.header(c["id"], arm, engine, chrome, parent),
        study="R42",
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
    origin = NEW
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
    parser.add_argument("--mode", choices=("baseline", "treatment", "ablate", "all"), default="all")
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--shard", type=int, default=0)
    args = parser.parse_args()
    if not 0 <= args.shard < args.workers <= 28:
        parser.error("invalid shard")
    arms = {"baseline": ARMS[:1], "treatment": ARMS[1:2], "ablate": ARMS[2:], "all": ARMS}[
        args.mode
    ]
    with gateway.without_model_api_key():
        client = local38.Local()
        try:
            engine = client.check()
            chrome = run.preflight()
            for i, (group, c, g) in enumerate(assignments(args.directory)):
                if i % args.workers == args.shard:
                    for arm in arms:
                        if arm not in arms_for(c):
                            continue
                        trial(args.directory, group, c, g, arm, engine, chrome, client)
        finally:
            client.client.close()


if __name__ == "__main__":
    main()
