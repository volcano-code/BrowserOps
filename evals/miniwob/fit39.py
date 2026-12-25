"""Refit discovery, submission and wrong-answer risk using only pre-R39 observations."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from evals.miniwob import audit38, fit38, panels38

HISTORY = "b23359d3b48ad81d580c52acdccf49e4bb1eb3199ac36b5314be704d723194a3"


def samples(previous):
    first = previous / "value/fit.json"
    history = previous / "summary.json"
    if panels38.sha(first) != audit38.FIT_SHA or panels38.sha(history) != HISTORY:
        raise ValueError("changed history")
    rows = json.loads(first.read_bytes())["samples"]
    seen = set()
    for r in json.loads(history.read_bytes())["mall"]:
        if not r["replay"] or r["aborted"]:
            raise ValueError("incomplete historical trajectory")
        for event in fit38.events(r["trace"], set(r["refs"]), "R38/" + r["id"]):
            key = tuple(event[k] for k in ("task", "site", "move", "before", "term"))
            if event["repeat"] or key in seen:
                continue
            seen.add(key)
            rows.append(
                dict(
                    source=f"R38/{r['id']}/{r['arm']}",
                    **{
                        k: event[k]
                        for k in ("task", "site", "at", "move", "features", *fit38.HEADS)
                    },
                )
            )
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("previous", type=Path)
    parser.add_argument("dest", type=Path)
    args = parser.parse_args()
    rows = samples(args.previous)
    result = dict(samples=rows, history=[audit38.FIT_SHA, HISTORY], **fit38.build(rows))
    with args.dest.open("x") as f:
        json.dump(result, f, sort_keys=True, indent=2)
    print(result["summary"]["all"], result["summary"]["brier"])


if __name__ == "__main__":
    main()
