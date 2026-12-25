"""Diagnose post-freeze accessory filtering without changing any measured outcome."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from browserops_agent import trace
from evals.miniwob import panels34 as p
from evals.miniwob import role34


def challenge(records):
    summary: dict = dict(
        goals=len(records),
        items=0,
        passed=0,
        kept_good=0,
        dropped_good=0,
        kept_bad=0,
        dropped_bad=0,
        errors=[],
    )
    for task in records:
        offers = [dict(title=x["title"], url=str(i)) for i, x in enumerate(task["items"])]
        selected, _ = role34.screen(task["task"], offers, [x["url"] for x in offers])
        errors = []
        for item, offer in zip(task["items"], offers, strict=True):
            kept = offer["url"] in selected
            if type(item["keep"]) is not bool:
                raise ValueError("expected boolean")
            key = ("kept_" if kept else "dropped_") + ("good" if item["keep"] else "bad")
            summary[key] += 1
            summary["items"] += 1
            if kept != item["keep"]:
                errors.append(item)
        if errors:
            summary["errors"].append(dict(task=task["task"], items=errors))
        else:
            summary["passed"] += 1
    return summary


def shadow(root):
    # No proposal is changed on disk. The primary study does not import this module.
    samples = []
    for r in json.loads((root / "audit.json").read_text())["rows"]:
        if r["arm"] != p.NEW or r["trace"][-1]["action"] != "submit":
            continue
        path = root / r["directory"]
        episode = json.loads((path / "events.jsonl").read_text().splitlines()[1])["payload"]
        offers = [x["item"] for x in episode["trace"] if x["action"] == "inspect"]
        proposal = episode["host"]["submitted"]
        urls = [] if proposal in ("", "Done") else proposal.split("###")
        kept, evidence = role34.screen(episode["goal"], offers, urls)
        answers = set(json.loads((path / "replay.json").read_text())["references"])
        removed = set(urls) - set(kept)
        samples.append(
            dict(
                panel=r["panel"],
                task=r["task"],
                removed_correct=len(removed & answers),
                removed_wrong=len(removed - answers),
                before=r["success"],
                after=set(kept) == answers and r["shops"] == 4 and r["visited"] == len(answers),
                evidence=evidence,
            )
        )
    return samples


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("directory", type=Path, nargs="?")
    cli.add_argument("--output", type=Path)
    args = cli.parse_args()
    records = json.loads(Path(__file__).with_name("role_holdout34.json").read_text())
    data: dict = dict(synthetic=challenge(records))
    if args.directory:
        data["diagnostic"] = shadow(args.directory)
    if args.output:
        if args.output.exists():
            raise FileExistsError(args.output)
        trace.write_json(args.output, data)
    print({k: v for k, v in data["synthetic"].items() if k != "errors"})


if __name__ == "__main__":
    main()
