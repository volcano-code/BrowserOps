"""Post-hoc board-labelled tasks, excluded from primary estimates."""

import json

from browserops_agent import trace
from evals.miniwob import agency39, panel39, replay34, replay38, run, run29, run38, run39
from evals.miniwob import panels38 as p

LOCK = {
    "tasks.json": "cb224d6eeca4f724fa71f9bef91f09345580c1622cf17cabe4556b1e7ce267b6",
    "gold.json": "1f22b328571aff230276abc89b7557913461059aa46a5c6e0e6cc1a910596eb9",
}
check = panel39.check
ARMS = (p.NEW, agency39.NEW)


def assignments(root):
    path = root / "panel"
    check(p.manifest(path) == LOCK, "changed supplement")
    gold = json.loads((path / "gold.json").read_bytes())
    for case in json.loads((path / "tasks.json").read_bytes()):
        for arm in ARMS:
            yield case, gold[case["id"]], root / "runs" / case["id"] / arm


def assets():
    return {**panel39.assets(), **run29.hashes("supplement39.py")}


def header(case, arm, engine, chrome):
    check(arm in ARMS, "unknown arm")
    head = run39.header(case["id"], arm, engine, chrome, "")
    head.update(panel=LOCK, assets=assets())
    if arm == p.NEW:
        head.update(study="R38", files=run38.sources())
    return head


def validate(folder, case, gold):
    h, row, key = run38.read(folder)
    arm = folder.name
    replay38.engine_check(h["engine"])
    check(
        h == header(case, arm, h["engine"], h["chromium"]) and row["goal"] == case["goal"],
        "unbound trial",
    )
    if arm == p.NEW:
        counts = replay38.confirmed(folder, case, gold, assets(), LOCK)[3]
        check(counts["replay"], "control mismatch")
    else:
        run39.verify(row, arm, [])
        counts = replay34.coverage(row, gold)
        replay = json.loads((folder / "replay.json").read_bytes())
        result = replay38.compare(row, replay["live"])
        check(
            replay["journal"] == key
            and replay["result"] == result
            and not result["halt"]
            and all(result[k] for k in ("goal", "trace", "verdict")),
            "replay mismatch",
        )
    check(
        row["decisions"] and not any(turn["shared"] for turn in row["decisions"]),
        "shared decisions",
    )
    return dict(
        id=case["id"],
        arm=arm,
        journal=key,
        engine=h["engine"],
        chromium=h["chromium"],
        strict=counts["strict"],
        wrong=counts["wrong"],
        submitted=row["host"]["submitted"],
        calls=len(row["decisions"]),
        actions=len(row["trace"]) - 1,
    )


def audit(root):
    records = [validate(folder, c, g) for c, g, folder in assignments(root)]
    check(
        all(
            (x["engine"], x["chromium"]) == (records[0]["engine"], records[0]["chromium"])
            for x in records
        ),
        "unmatched runtime",
    )
    return records


def batch(args, client):
    root = args.directory
    engine = client.check()
    chrome = run.preflight()
    for i, (case, gold, folder) in enumerate(assignments(root)):
        if i % args.workers != args.shard:
            continue
        arm = folder.name
        head = header(case, arm, engine, chrome)
        if not folder.exists():
            session = panel39.session(root, case, gold)
            if arm == p.NEW:
                run38.execute(folder, head, client, session, [])
            else:
                row = run39.perform(session, arm, client, [])
                check(client.check() == engine, "engine changed")
                run39.seal(folder, head, row)
        bound, row, digest = run38.read(folder)
        check(bound == head and row["goal"] == case["goal"], "changed conditions")
        proof = folder / "replay.json"
        if not proof.exists():
            live = replay38.repeat(panel39.session(root, case, gold), row)
            trace.write_json(
                proof, dict(journal=digest, live=live, result=replay38.compare(row, live))
            )
        print(case["id"], arm, validate(folder, case, gold)["strict"], flush=True)


if __name__ == "__main__":
    panel39.launch(batch)
