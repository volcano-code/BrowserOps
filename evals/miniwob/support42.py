"""Paired second-stage experiment with identical pre-submission observations and model outcomes."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from browserops_agent import gateway, trace
from evals.miniwob import audit38, audit42, fusion42
from evals.miniwob import run42 as r

check = r.check


def proof(root, c, g, model, client=None):
    target = root / "support"
    folder = target / "runs" / c["id"] / r.NEW
    if client:
        engine, chrome, local = client
        r.trial(target, "support", c, g, r.NEW, engine, chrome, local)
    h, row, key, base = r.confirmed(folder, "support", c, g)
    path = folder.parent / "fusion.json"
    if client and not path.exists():
        with r.Offline(target, c, g) as site, r.rank37.capture(row["vectors"], replay=True):
            journal = {}
            browser = r.native35.Browser(site)
            decisions = r.replay38.Decisions(row["decisions"], [])
            fusion42.research(site.goal, browser, decisions, journal, model["table"])
            child = dict(
                goal=site.goal,
                trace=site.trace,
                host=site.audit(),
                operations=browser.ops,
                verification=journal,
            )
        check(decisions.used == len(row["decisions"]), "unused decision")
        live = r.replay38.repeat(r.Offline(target, c, g), child)
        trace.write_json(
            path,
            dict(
                journal=key,
                episode=child,
                live=live,
                files=r.run29.hashes("fusion42.py", "support42.py"),
            ),
        )
    saved = json.loads(path.read_bytes())
    child = saved["episode"]
    check(
        saved["journal"] == key
        and saved["files"] == r.run29.hashes("fusion42.py", "support42.py")
        and child["goal"] == c["goal"]
        and row["trace"][:-3] == child["trace"][:-3]
        and row["operations"][:-1] == child["operations"][:-1],
        "unmatched inputs",
    )
    tape = r.replay37.Tape(child, fusion42.NAME)
    decisions = r.replay38.Decisions(row["decisions"], [])
    log = {}
    with r.rank37.capture(row["vectors"], replay=True):
        fusion42.research(c["goal"], tape, decisions, log, model["table"])
    check(
        decisions.used == len(row["decisions"])
        and log == child["verification"]
        and tape.executed == len(child["operations"])
        and tape.position == len(child["trace"])
        and row["verification"]["challenge"] == log.get("model_verdicts", {}),
        "policy drift",
    )
    match = r.replay38.compare(child, saved["live"])
    check(
        all(match[k] for k in ("goal", "trace", "verdict")) and not match["halt"], "browser replay"
    )
    second = r.replay34.coverage(child, g)
    d = row["decisions"]
    result = []
    for arm, stats, episode in ((r.NEW, base, row), (fusion42.NAME, second, child)):
        original = arm == r.NEW
        result.append(
            dict(
                id=c["id"],
                arm=arm,
                family=c["family"],
                **stats,
                engine=h["engine"],
                chromium=h["chromium"],
                journal=key,
                actual=len(d) if original else 0,
                shared=0 if original else len(d),
                actions=len(episode["trace"]) - 1,
                input_tokens=sum(t["input_tokens"] for t in d) if original else 0,
                output_tokens=sum(t["output_tokens"] for t in d) if original else 0,
                invalid=sum(bool(t.get("error")) for t in d) if original else 0,
            )
        )
    if client:
        print(c["id"], "both verified", flush=True)
    return result


def main():
    cli = argparse.ArgumentParser()
    cli.add_argument("root", type=Path)
    cli.add_argument("--fit", action="store_true")
    cli.add_argument("--shard", type=int, choices=range(4))
    cli.add_argument("--verify", action="store_true")
    args = cli.parse_args()
    root = args.root
    target = root / "support"
    params = target / "fit.json"
    model = fusion42.learn(root)
    if args.fit and not params.exists():
        trace.write_json(params, model)
    check(model == json.loads(params.read_bytes()), "fit drift")
    if args.fit:
        print(model["table"])
        return
    cases = list(fusion42.cases(root))
    with fusion42.study():
        if args.shard is not None:
            with gateway.without_model_api_key():
                local = r.local38.Local()
                try:
                    live = local.check(), r.run.preflight(), local
                    for c, g in cases[args.shard :: 4]:
                        proof(root, c, g, model, live)
                finally:
                    local.client.close()
            return
        rows = [v for c, g in cases for v in proof(root, c, g, model)]
    main_run = json.loads((root / "summary.json").read_bytes())["rows"][0]
    check(
        len(rows) == 48
        and len({x["journal"] for x in rows}) == 24
        and all(
            x["engine"] == main_run["engine"] and x["chromium"] == main_run["chromium"]
            for x in rows
        ),
        "runtime drift",
    )
    summary = dict(rows=rows, paired=audit38.compare(rows[1::2], rows[::2]))
    file = target / "summary.json"
    table = target / "trials.csv"
    if args.verify or file.exists() or table.exists():
        check(
            summary == json.loads(file.read_bytes()) and table.read_bytes() == audit42.export(rows),
            "support report changed",
        )
    else:
        trace.write_json(file, summary)
        table.write_bytes(audit42.export(rows))
    print(summary["paired"])


if __name__ == "__main__":
    main()
