"""A fresh holdout after discovering that the leader rule suppresses eligible listings."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from evals.miniwob import audit38, audit43, repair43
from evals.miniwob import run43 as r

LOCK = {
    "tasks.json": "8e7f76e5c85fa55bbfeb841ba9872b42cf9dd4f8fc0b8bcb579744ef4bd72ddb",
    "gold.json": "73a9510a06bb35a5d83467e17665e107a35de47e9ae618f6b2937fee2d38129b",
}
ARMS = (r.OLD, r.NEW, repair43.NAME)


def cases(root):
    used = set()
    for _, c, g in r.assignments(root):
        used.update(g + r.native35.references(c["goal"]))
    path = root / "followup/panel"
    r.check(r.p.manifest(path) == LOCK and r.p.sha(path / "catalog.json") == r.CATALOG, "panel")
    key = json.loads((path / "gold.json").read_bytes())
    for case in json.loads((path / "tasks.json").read_bytes()):
        answers = key[case["id"]]
        urls = answers + r.native35.references(case["goal"])
        r.check(
            not used.intersection(urls)
            and len(set(urls)) == len(urls)
            and all(map(r.p.valid, urls)),
            "overlap",
        )
        used.update(urls)
        yield case, answers


def header(c, arm, engine, chrome, parent):
    files = {**r.sources(r.NEW), **r.run29.hashes("follow43.py", "repair43.py")}
    return dict(
        r.run39.header(c["id"], arm, engine, chrome, parent),
        study="R43.1",
        files=files,
        panel=LOCK,
        catalog=r.CATALOG,
    )


def policy(arm):
    return repair43.research if arm == repair43.NAME else r.policy(arm)


def verify(row, arm, turns):
    if arm != repair43.NAME:
        return r.verify(row, arm, turns)
    tape = r.replay37.Tape(row, arm)
    choices = r.replay38.Decisions(row["decisions"], turns)
    log = {}
    with r.rank37.capture(row["vectors"], replay=True):
        repair43.research(row["goal"], arm, tape, choices, log)
    r.check(
        log == row["verification"]
        and choices.used == len(row["decisions"])
        and tape.position == len(row["trace"])
        and tape.executed == len(row["operations"]),
        "repair replay",
    )


def trial(root, c, g, client=None, engine=None, chrome=None):
    folder = root / "followup/runs" / c["id"]
    turns = []
    vectors = {}
    parent = ""
    rows = []
    original = None
    for arm in ARMS:
        target = folder / arm
        db = target.with_suffix(".sqlite")
        if client is not None and not target.exists():
            r.reserve(root)
            head = header(c, arm, engine, chrome, parent)

            def capture(data, evidence=vectors, shared=bool(parent)):
                data.update(evidence)
                return r.rank37.capture(data, replay=shared)

            with r.execution.checkpoint(db, head) as journal:
                row = r.execution.episode(
                    session=r.session(root / "followup", c, g),
                    policy=policy(arm),
                    arm=arm,
                    model=client,
                    browser_factory=r.native35.Browser,
                    capture=capture,
                    parent=turns,
                    journal=journal,
                    signature=r.local38.signature,
                    replay=r.replay38.Decisions,
                )
                r.check(
                    client.check() == engine and head == header(c, arm, engine, chrome, parent),
                    "runtime",
                )
                verify(row, arm, turns)
                r.run39.seal(target, head, row)
        h, row, digest = r.run38.read(target)
        if engine is None:
            engine, chrome = h["engine"], h["chromium"]
        r.replay38.engine_check(engine)
        r.check(h == header(c, arm, engine, chrome, parent) and row["goal"] == c["goal"], "header")
        verify(row, arm, turns)
        proof = target / "replay.json"
        if client is not None and not proof.exists():
            live = r.replay38.repeat(r.session(root / "followup", c, g), row)
            r.trace.write_json(proof, dict(journal=digest, live=live))
        repeat = json.loads(proof.read_bytes())
        result = r.replay38.compare(row, repeat["live"])
        r.check(
            repeat["journal"] == digest
            and all(result[k] for k in ("goal", "trace", "verdict"))
            and not result["halt"],
            "browser",
        )
        stats = r.replay34.coverage(row, g)
        if arm == r.OLD:
            original = row
            parent = digest
            turns = row["decisions"]
            vectors = row["vectors"]
        r.check(
            audit43.prefix(row) == audit43.prefix(original)
            and all(t["shared"] == (arm != r.OLD) for t in row["decisions"]),
            "comparison",
        )
        rows.append(
            dict(
                id=c["id"],
                arm=arm,
                **stats,
                actual=sum(not t["shared"] for t in row["decisions"]),
                journal=digest,
            )
        )
        if client is not None:
            db.unlink(missing_ok=True)
            print(c["id"], arm, "verified", flush=True)
    return rows


def audit(root):
    rows = [x for c, g in cases(root) for x in trial(root, c, g)]
    by = {arm: [x for x in rows if x["arm"] == arm] for arm in ARMS}
    totals = {
        arm: {
            k: sum(x[k] for x in v)
            for k in ("strict", "required", "visible", "opened", "correct", "wrong", "actual")
        }
        for arm, v in by.items()
    }
    paired = {a: audit38.compare(by[repair43.NAME], by[a]) for a in ARMS[:2]}
    return r.wdc38._encode(dict(rows=rows, totals=totals, paired=paired))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    parser.add_argument("--shard", type=int, choices=[0, 1])
    args = parser.parse_args()
    if args.shard is None:
        (args.root / "followup/summary.json").write_bytes(audit(args.root))
        return
    with r.gateway.without_model_api_key():
        client = r.local38.Local()
        try:
            engine = client.check()
            chrome = r.run.preflight()
            for c, g in list(cases(args.root))[args.shard :: 2]:
                trial(args.root, c, g, client, engine, chrome)
        finally:
            client.client.close()


if __name__ == "__main__":
    main()
