"""Separate real-model relation review of frozen candidates. Never submit to the benchmark."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from browserops_agent import gateway, trace
from evals.miniwob import inference33, panels35, replay33, replay35, roles35, run29, run33

check = replay35.check


def cases(root):
    for panel, arm, i, _ in panels35.registry():
        if arm != panels35.NEW:
            continue
        folder = run33.folder_for(root, panels35.ENGINE, panel, arm, i)
        h, r, digest = replay35.read(folder)
        sources = [f["item"] for f in r["trace"] if f["action"] == "reference"]
        if not sources:
            continue
        items = [f["item"] for f in r["trace"] if f["action"] == "inspect"]
        offers = {f"r{j}": item for j, item in enumerate(items, 1)}
        meta = dict(
            original=digest,
            task=r["task"],
            files=run29.hashes("adjudicate35.py", "roles35.py", "budget35.py"),
            model={k: h[k] for k in ("model", "digest", "context", "thinking")},
        )
        args = (r["goal"], sources, offers, r["verification"]["relation"])
        yield folder, root / "relation-check" / panel / str(i), meta, args


def collect(root, client):
    identity = client.check()
    for _, dest, meta, args in cases(root):
        if (dest / "events.jsonl").exists():
            continue
        check(identity == meta["model"], "changed local model")
        client.decisions = []
        result = roles35.review(*args, client)
        journal = trace.RunJournal(dest)
        journal.append("run_started", meta)
        journal.append("run_finished", dict(decisions=client.decisions, result=result))
        print(dest.parent.name, dest.name, result["state"], len(client.decisions), flush=True)
    check(identity == client.check(), "changed model")


def verify(root):
    records = []
    for folder, dest, meta, args in cases(root):
        events = trace.verify_journal(dest / "events.jsonl")
        check(len(events) == 2 and events[0]["payload"] == meta, "detached relation review")
        payload = events[1]["payload"]
        if not isinstance(payload, dict):
            raise ValueError("missing relation result")
        turns = payload["decisions"]
        tape = replay33.Decisions(turns)
        result = roles35.review(*args, tape)
        check(tape.used == len(turns) and result == payload["result"], "modified review")
        check(
            all(d["cost_micro"] == 0 and d["served"] == panels35.MODEL for d in turns),
            "wrong model",
        )
        refs = set(json.loads((folder / "replay.json").read_text())["references"])
        selected = set(result["selected"])
        records.append(
            dict(
                task=meta["task"],
                panel=dest.parent.name,
                **result,
                correct=len(selected & refs),
                wrong=len(selected - refs),
                calls=len(turns),
                input_tokens=sum(t["input_tokens"] for t in turns),
                output_tokens=sum(t["output_tokens"] for t in turns),
            )
        )
    return records


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("directory", type=Path)
    cli.add_argument("--score", action="store_true")
    args = cli.parse_args()
    os.environ.pop("DEEPSEEK_API_KEY", None)
    if args.score:
        trace.write_json(args.directory / "relation-check.json", verify(args.directory))
    else:
        with gateway.without_model_api_key():
            client = inference33.Inference(panels35.ENGINE)
            try:
                collect(args.directory, client)
            finally:
                client.client.close()
