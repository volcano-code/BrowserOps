"""Isolate the last eligibility veto on the original and next WDC test panels.

All decisions up to the post-price shortlist come from one real run. The treatment
never sees labels or any rejected offers. An independent browser checks the prefix
and submits the already-approved shortlist to the local form without a late veto.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from browserops_agent import gateway, trace
from evals.miniwob import (
    audit38,
    local38,
    next38,
    rank37,
    replay34,
    replay38,
    run,
    run29,
    run38,
    transfer38,
    wdc38,
)
from evals.miniwob import panels38 as p

check = replay38.check


def assets():
    return run29.hashes("wdc38.py", "next38.py", "veto38.py")


def proposal(row):
    checked = row["verification"]
    ids = checked["provisional"]
    details = [f["item"] for f in row["trace"] if f["action"] == "inspect"]
    offers = {f"r{i}": item["url"] for i, item in enumerate(details, 1)}
    check(
        set(ids) == set(checked["final"]) and len(ids) == len(set(ids)), "invalid provisional set"
    )
    check(
        all(k in offers and checked["challenge"].get(k) == "eligible" for k in ids),
        "unapproved item",
    )
    check(
        checked["selected"] == [k for k in ids if checked["final"][k] == "submit"],
        "changed final vote",
    )
    check(
        row["operations"][-1]["op"] == "submit"
        and row["operations"][-1]["args"] == [[offers[k] for k in checked["selected"]]],
        "unbound final answer",
    )
    return [offers[k] for k in ids]


def execute(session, row):
    # Neither answers nor any host score enter this intervention.
    urls = proposal(row)
    end = row["operations"][-1]["start"]
    with session as live:
        for op in row["operations"][:-1]:
            getattr(live, op["op"])(*op["args"])
            check(
                live.trace[op["start"] :] == row["trace"][op["start"] : op["end"]],
                "different observation",
            )
        check(len(live.trace) == end, "different prefix length")
        live.submit(urls)
        return dict(trace=live.trace, host=live.audit())


def verify(row, ablation, answers):
    before = replay34.coverage(row, answers)
    after = replay34.coverage(ablation, answers)
    urls = proposal(row)
    start = row["operations"][-1]["start"]
    frames = ablation["trace"]
    check(
        frames[:start] == row["trace"][:start]
        and len(frames) == len(row["trace"]) <= p.ACTIONS + 1,
        "different prefix or budget",
    )
    check(
        [f["action"] for f in frames[start:]] == ["open_answer", "fill_answer", "submit"],
        "missing form submission",
    )
    check(
        frames[-2]["text"] == ablation["host"]["submitted"] == ("###".join(urls) or "Done"),
        "different answer",
    )
    return dict(
        before=before,
        after=after,
        proposed=urls,
        actions=len(frames) - 1,
        final=row["verification"]["final"],
        no_veto_calls=sum(d["stage"] != "submit" for d in row["decisions"]),
    )


def panel(directory, secondary):
    if secondary:
        path = directory / "extra"
        cases, labels = next38.load(path)
        return (
            directory / "continuation",
            path,
            cases,
            labels,
            next38.Session,
            assets(),
            p.manifest(path),
        )
    path = directory / "wdc"
    cases, labels = wdc38.load(path)
    return (
        directory / "transfer",
        path,
        cases,
        labels,
        wdc38.Session,
        transfer38.assets(),
        transfer38.lock(),
    )


def batch(directory, secondary, client=None):
    base, path, cases, gold, session, files, lock = panel(directory, secondary)
    chromium = run.preflight()
    for case in cases:
        uid = case["id"]
        answers = gold[uid]
        folder = base / uid / p.NEW

        def factory(c, g):
            return session(path, c, g)

        if secondary and client is not None:
            head = dict(
                study="R38",
                id=uid,
                arm=p.NEW,
                engine=client.check(),
                files=run38.sources(),
                chromium=chromium,
                assets=files,
                embed=rank37.DIGEST,
                panel=lock,
                actions=p.ACTIONS,
                calls=p.CALLS,
                parent="",
            )
            if not folder.exists():
                run38.execute(folder, head, client, factory(case, answers), [])
            check(run38.read(folder)[0] == head, "unexpected continuation")
            if not (folder / "replay.json").exists():
                replay38.execute(folder, case, answers, files, lock, chromium, factory)
        h, row, digest, stats = replay38.confirmed(folder, case, answers, files, lock)
        check(h["chromium"] == chromium and stats["replay"], "unverified original")
        out = folder / "no-veto.json"
        if not out.exists():
            data = execute(factory(case, answers), row)
            verify(row, data, answers)
            trace.write_json(out, dict(parent=digest, observed=data))
        print(uid, "paired", flush=True)


def audit(directory):
    result = {}
    runtime = None
    seen = set()
    for secondary in (False, True):
        base, _, cases, gold, _, files, lock = panel(directory, secondary)
        rows = []
        for case in cases:
            uid = case["id"]
            folder = base / uid / p.NEW
            h, row, digest, stats = replay38.confirmed(folder, case, gold[uid], files, lock)
            runtime = runtime or (h["engine"], h["chromium"])
            check(runtime == (h["engine"], h["chromium"]) and stats["replay"], "different runtime")
            check(not seen.intersection(gold[uid]), "repeated target")
            seen.update(gold[uid])
            data = json.loads((folder / "no-veto.json").read_bytes())
            check(digest == data["parent"], "wrong original")
            rows.append(
                dict(
                    id=uid,
                    **verify(row, data["observed"], gold[uid]),
                    journal=digest,
                    real_calls=len(row["decisions"]),
                    outcome=row["outcome"],
                )
            )

        def votes(phase, data=rows):
            return [dict(id=r["id"], strict=r[phase]["strict"]) for r in data]

        result["new" if secondary else "first"] = dict(
            rows=rows, paired=audit38.compare(votes("after"), votes("before"))
        )
    return result


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("directory", type=Path)
    cli.add_argument("action", choices=("first", "new", "audit"))
    args = cli.parse_args()
    with gateway.without_model_api_key():
        if args.action == "audit":
            data = audit(args.directory)
            path = args.directory / "veto.json"
            if not path.exists():
                trace.write_json(path, data)
            check(json.loads(path.read_bytes()) == data, "veto audit changed")
            print({k: v["paired"] for k, v in data.items()})
        elif args.action == "new":
            client = local38.Local()
            try:
                batch(args.directory, True, client)
            finally:
                client.client.close()
        else:
            batch(args.directory, False)


if __name__ == "__main__":
    main()
