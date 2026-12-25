"""Frozen matched shopping study. The policy sees a goal and a browser, never the grader."""

from __future__ import annotations

import argparse
import json
import shutil
import tempfile
from contextlib import ExitStack
from pathlib import Path
from urllib.parse import urlsplit

from browserops_agent import execution, gateway, trace
from evals.miniwob import (
    agency42,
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
    run42,
    wdc38,
)
from evals.miniwob import (
    panels38 as p,
)

LOCK = {
    "panel": {
        "tasks.json": "b089bc379e8fe30db8cdfc9a5b64572753624a0c52c2fb186121dcfdde2556da",
        "gold.json": "479c48732c18a253563368924396c3ff813700e088a6fda9cfc8a4163b0408c1",
    }
}
CATALOG = "b258b86195d0f56285bf86b6f967470871b02aede2dfe0ec2ef2d6215a7292c1"

OLD, NEW = run42.NEW, "task43"
FIXED, STRICT, BALANCED = "fixed43", "no_rescue43", "no_preference43"
ARMS = (OLD, NEW, FIXED, STRICT, BALANCED)
check = replay38.check


def reserve(root):
    for path in (root, Path(tempfile.gettempdir())):
        if shutil.disk_usage(path).free < 2 * 1024**3:
            raise OSError("Less than 2 GiB free on " + str(path) + ". Free space and resume.")


def arms_for(c):
    return ARMS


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
            len(refs) == 1
            and len(answers) >= 1
            and set(refs + answers) <= catalogue.keys()
            and all(urlsplit(refs[0]).netloc != urlsplit(a).netloc for a in answers),
            "invalid cross-store assignment",
        )
        self.storefront = wdc38.Storefront(catalogue)
        self._grader = run42.SetGrader(answers)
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


session = Offline


def policy(arm):
    check(arm in ARMS, "unknown arm")
    if arm == OLD:
        return agency42.research
    from evals.miniwob import agency43

    return agency43.research


def sources(arm):
    files = {**run42.sources(OLD), **run29.hashes("run43.py")}
    if arm != OLD:
        from browserops_agent import strategy43

        files.update(run29.hashes("agency43.py"))
        files["strategy43.py"] = p.sha(Path(strategy43.__file__))
        files["model43.json"] = p.sha(strategy43.WEIGHTS)
    return files


def header(group, c, arm, engine, chrome, parent):
    return dict(
        run39.header(c["id"], arm, engine, chrome, parent),
        study="R43",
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
    if arm == OLD:
        return "", []
    origin = OLD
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
    reserve(root)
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
