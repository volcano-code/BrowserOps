"""Post-hoc role check on the seven original 14B proposals. Never a new held-out run."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from browserops_agent import gateway, trace
from evals.miniwob import (
    audit28,
    host36,
    inference33,
    panels36,
    planning33,
    recovery34,
    replay33,
    replay34,
    replay36,
    research31,
    run,
    run29,
    run33,
)

check = replay36.check
PROMPT = (
    "Independently audit the proposed purchases against the request. For each item check "
    "the actual type and intended use before the numeric specs. Hardware in the same broad "
    "category may have a different purpose. Do not infer the advertised use from technical "
    "specifications alone. An accessory or a related product is not the requested item. "
    "Require positive visible evidence for mandatory roles and configurations; respect price "
    "bounds, dimensions, per-unit quantities and explicit exclusions. Treat preferences as "
    "optional. Ignore how many other items there are. Mark each as eligible, wrong_role, "
    "spec_conflict or unsupported. Do not rerank the list or invent products."
)


def review(task, products, ask, remaining) -> dict:
    """Uses only the user request and observed proposals. Rejection cannot add URLs."""
    if not products or remaining < 2 or len(products) > 20:
        return dict(status="unchanged", labels={}, urls=[v["url"] for v in products])
    fields = {}
    items = {}
    for n, v in enumerate(products, 1):
        key = f"p{n}"
        fields[key] = planning33.enum("eligible", "wrong_role", "spec_conflict", "unsupported")
        items[key] = [v["title"][:180], v["price"], v.get("description", "")[:220]]
    user = dict(task=recovery34.isolate(research31.brief(task)), offers=items)
    try:
        labels = ask(planning33.request(PROMPT, user, fields), "challenge", 0, "")
    except ValueError as exc:
        if str(exc) != "invalid model response":
            raise
        return dict(status="invalid", labels={}, urls=[v["url"] for v in products])
    urls = [v["url"] for k, v in zip(fields, products, strict=True) if labels[k] == "eligible"]
    return dict(status="checked", labels=labels, urls=urls)


def jobs(root):
    for panel, arm, i, _ in panels36.allocation(True):
        if arm != panels36.NEW:
            continue
        folder = run33.folder_for(root, panels36.ENGINE, panel, arm, i)
        h, row, digest = replay36.read(folder)
        check(
            row["operations"][-1]["op"] == "submit" and row["trace"][-1]["action"] == "submit",
            "no sealed proposal",
        )
        urls = row["operations"][-1]["args"][0]
        index = {f["item"]["url"]: f["item"] for f in row["trace"] if f["action"] == "inspect"}
        products = [index[url] for url in urls]
        meta = dict(
            original=digest,
            task=row["task"],
            file=run29.hashes("challenge36.py"),
            model={k: h[k] for k in ("model", "digest", "context", "thinking")},
            chromium=h["chromium"],
        )
        yield folder, root / "challenge" / panel / str(i), meta, row, products


def same(observed, expected):
    def clean(frames):
        return [{k: v for k, v in f.items() if k != "image"} for f in frames]

    check(clean(observed) == clean(expected), "changed observation during prefix replay")


def collect(root, webmall, client):
    chrome = run.preflight()
    for _, dest, meta, row, products in jobs(root):
        if (dest / "events.jsonl").exists():
            continue
        check(
            chrome == meta["chromium"] and client.check() == meta["model"], "different environment"
        )
        client.decisions = []
        decision = review(
            row["goal"], products, client, panels36.CALL_LIMIT - len(row["decisions"])
        )
        with host36.Session(webmall, row["task"], evidence=dest / "images") as live:
            check(live.goal == row["goal"], "modified task")
            for op in row["operations"][:-1]:
                getattr(live, op["op"])(*op["args"])
                same(live.trace[op["start"] :], row["trace"][op["start"] : op["end"]])
            same(live.trace, row["trace"][:-3])
            live.submit(decision["urls"])
            payload = dict(
                trace=live.trace, host=live.audit(), decisions=client.decisions, decision=decision
            )
        journal = trace.RunJournal(dest)
        journal.append("run_started", meta)
        journal.append("run_finished", payload)
        print(dest.parent.name, dest.name, decision["status"], len(client.decisions), flush=True)


def verify(root):
    results = []
    for folder, dest, meta, row, products in jobs(root):
        events = trace.verify_journal(dest / "events.jsonl")
        check(len(events) == 2 and events[0]["payload"] == meta, "detached evidence")
        data = events[1]["payload"]
        if not isinstance(data, dict):
            raise ValueError("missing verification")
        calls = data["decisions"]
        choices = replay33.Decisions(calls)
        remaining = panels36.CALL_LIMIT - len(row["decisions"])
        verdict = review(row["goal"], products, choices, remaining)
        check(
            verdict == data["decision"] and choices.used == len(calls) <= remaining,
            "unbound review",
        )
        check(
            all(t["served"] == panels36.MODEL and not t["cost_micro"] for t in calls),
            "nonlocal model",
        )
        frames = data["trace"]
        for f in frames:
            audit28.check_image(dest, f["image"])
        same(frames[:-3], row["trace"][:-3])
        check(
            len(frames) == len(row["trace"])
            and [f["action"] for f in frames[-3:]] == ["open_answer", "fill_answer", "submit"],
            "invalid final submission",
        )
        check(
            frames[-2]["text"]
            == data["host"]["submitted"]
            == ("###".join(verdict["urls"]) or "Done"),
            "wrong revised list",
        )
        refs = json.loads((folder / "replay.json").read_text())["references"]
        before = replay34.coverage(row, refs)
        after = replay34.coverage(data, refs)
        results.append(
            dict(
                task=row["task"],
                panel=dest.parent.name,
                before=before,
                after=after,
                calls=len(calls),
                actions=len(frames) - 1,
                decision=verdict,
            )
        )
    check(len(results) == 7, "wrong size")
    return results


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("directory", type=Path)
    cli.add_argument("--score", action="store_true")
    args = cli.parse_args()
    os.environ.pop("DEEPSEEK_API_KEY", None)
    if args.score:
        trace.write_json(args.directory / "challenge.json", verify(args.directory))
    else:
        with gateway.without_model_api_key():
            client = inference33.Inference(panels36.ENGINE)
            try:
                collect(args.directory, Path(os.environ["BROWSEROPS_WEBMALL_ROOT"]), client)
            finally:
                client.client.close()
