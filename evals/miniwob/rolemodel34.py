"""Supplemental local product-role judgment on blinded titles, independent of live runs."""

from __future__ import annotations

import argparse
import json
import os
import random
from pathlib import Path

from browserops_agent import gateway, trace
from evals.miniwob import (
    inference33,
    planning33,
    replay33,
    research31,
    role34,
    run29,
    run33,
)
from evals.miniwob import panels34 as p

INSTRUCTION = (
    "Judge what is actually being sold, not just keyword overlap. For each title mark true "
    "only if the requested type of item is itself included in the offer. An accessory FOR a "
    "device does not contain the device. A device supplied with accessories is still the "
    "device. When a standalone accessory is requested, reject a device listing merely "
    "mentioning that accessory. Distinguish an included item from a compatibility claim. "
    "Evaluate every offer independently. There is no required number of matches."
)


def request(task, titles):
    return planning33.request(
        INSTRUCTION,
        dict(task=task, titles=titles),
        {key: dict(type="boolean") for key in titles},
    )


def blinded(offers, seed):
    order = list(offers)
    random.Random(34000 + seed).shuffle(order)
    return {f"c{i}": url for i, url in enumerate(order, 1)}


def compare(kept, proposed, valid):
    kept, proposed, valid = set(kept), set(proposed), set(valid)
    if not kept <= proposed:
        raise ValueError("new offer invented")
    return dict(
        kept_good=len(kept & valid),
        kept_bad=len(kept - valid),
        dropped_bad=len((proposed - kept) - valid),
        dropped_good=len((proposed - kept) & valid),
        exact=kept == valid,
    )


def synthetic():
    records = json.loads(Path(__file__).with_name("role_holdout34.json").read_text())
    for i, rec in enumerate(records, 1):
        titles = {str(j): v["title"] for j, v in enumerate(rec["items"])}
        yield i, rec["task"], titles


def proposed(root):
    for idx, (panel, arm, i, _) in enumerate(
        (entry for entry in p.registry() if entry[1] == p.NEW), 1
    ):
        folder = run33.folder_for(root, p.ENGINE, panel, arm, i)
        events = trace.verify_journal(folder / "events.jsonl")
        row = events[1]["payload"]
        if not isinstance(row, dict):
            raise ValueError("bad episode")
        titles = {
            f["item"]["url"]: f["item"]["title"] for f in row["trace"] if f["action"] == "inspect"
        }
        text = row["host"]["submitted"]
        if text and text != "Done":
            yield (
                idx,
                research31.brief(row["goal"]),
                {url: titles[url] for url in text.split("###")},
            )


def sources():
    return run29.hashes(
        "rolemodel34.py", "role34.py", "role_holdout34.json", "inference33.py", "planning33.py"
    )


def jobs(root, suite):
    if suite not in ("synthetic", "proposals"):
        raise ValueError("unknown role study")
    records = synthetic() if suite == "synthetic" else proposed(root)
    for idx, task, offers in records:
        keys = blinded(offers, idx)
        titles = {k: offers[url] for k, url in keys.items()}
        yield idx, task, offers, keys, request(task, titles)


def score(root, suite):
    truth = json.loads(Path(__file__).with_name("role_holdout34.json").read_text())
    paths = [
        run33.folder_for(root, p.ENGINE, panel, arm, i)
        for panel, arm, i, _ in p.registry()
        if arm == p.NEW
    ]
    rows = []
    for idx, task, offers, keys, req in jobs(root, suite):
        path = root / ("roles-" + suite) / str(idx)
        data = json.loads((path / "response.json").read_text())
        if data["sources"] != sources() or data["model"]["model"] != p.MODEL or data["idx"] != idx:
            raise ValueError("changed role study")
        tape = replay33.Decisions(data["decisions"])
        try:
            result = tape(req, "role", 0, "")
        except ValueError as exc:
            if str(exc) != "invalid model response":
                raise
            result = None
        if (
            data["response"] != result
            or tape.used != len(data["decisions"])
            or any(d["served"] != p.MODEL or d["cost_micro"] != 0 for d in data["decisions"])
        ):
            raise ValueError("unbound role response")
        # Explicitly preserve the original set if the optional service is unavailable.
        kept = [url for k, url in keys.items() if result is None or result[k]]
        filtered, _ = role34.screen(
            task, [dict(title=t, url=url) for url, t in offers.items()], list(offers)
        )
        if suite == "synthetic":
            valid = {str(j) for j, v in enumerate(truth[idx - 1]["items"]) if v["keep"]}
        else:
            valid = set(json.loads((paths[idx - 1] / "replay.json").read_text())["references"])
        rows.append(
            dict(
                idx=idx,
                goal=task,
                model=data["model"],
                calls=tape.used,
                invalid=result is None,
                original=compare(offers, offers, valid),
                rule=compare(filtered, offers, valid),
                judge=compare(kept, offers, valid),
            )
        )
    return rows


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root", type=Path)
    cli.add_argument("suite", choices=("synthetic", "proposals"))
    cli.add_argument("--score", action="store_true")
    args = cli.parse_args()
    os.environ.pop("DEEPSEEK_API_KEY", None)
    if args.score:
        rows = score(args.root, args.suite)
        path = args.root / ("role-" + args.suite + ".json")
        if path.exists():
            raise FileExistsError(path)
        trace.write_json(path, rows)
        for key in ("original", "rule", "judge"):
            print(
                args.suite, key, len(rows), {k: sum(r[key][k] for r in rows) for k in rows[0][key]}
            )
        return
    with gateway.without_model_api_key():
        client = inference33.Inference(p.ENGINE)
        try:
            model = client.check()
            files = sources()
            for idx, _, _, _, req in jobs(args.root, args.suite):
                directory = args.root / ("roles-" + args.suite) / str(idx)
                if directory.exists():
                    raise FileExistsError(directory)
                client.decisions = []
                try:
                    result = client(req, "role", 0, "")
                except ValueError as exc:
                    if str(exc) != "invalid model response":
                        raise
                    result = None
                if files != sources() or model != client.check():
                    raise ValueError("role study changed")
                directory.mkdir(parents=True, exist_ok=False)
                trace.write_json(
                    directory / "response.json",
                    dict(
                        idx=idx,
                        model=model,
                        sources=files,
                        decisions=client.decisions,
                        response=result,
                    ),
                )
                print(args.suite, idx, len(client.decisions), flush=True)
        finally:
            client.client.close()


if __name__ == "__main__":
    main()
