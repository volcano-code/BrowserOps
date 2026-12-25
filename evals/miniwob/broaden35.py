"""Post-hoc first-page coverage probe. Never makes a model call or submits an answer."""

from __future__ import annotations

import argparse
import json
import os
import re
from pathlib import Path

from browserops_agent import trace
from evals.miniwob import (
    audit28,
    gate34,
    native35,
    panels35,
    replay35,
    routes35,
    run,
    run33,
)

check = replay35.check


def broaden(plan: dict, tried: list[str]) -> str:
    """Move quantitative qualifiers to verification and shorten to a product or category."""
    options = []
    for key in ("query", "category", "alternative"):
        phrase = routes35._short(plan.get(key, ""))
        words = [
            w
            for w in phrase.split()
            if not routes35._QUANTITY.fullmatch(w)
            and not re.fullmatch(
                r"(?:\d+(?:[.,x-]\d+)*|over|under|above|below|between|up|max|min|gb|ghz|mhz|tb|gbps|fastest|speed|read|write)",
                w,
                re.I,
            )
        ]
        options.append(" ".join(words[:2]))
        if key == "category":
            options.append(routes35._ALIAS.get(routes35._kind(phrase).casefold(), ""))
    seen = {gate34.normalize(t) for t in tried}
    return next((q for q in routes35._unique(options) if gate34.normalize(q) not in seen), "")


def paths(root):
    for panel in ("specific", "vague"):
        for index in range(1, len(panels35.CASES[panel]) + 1):
            folder = run33.folder_for(root, panels35.ENGINE, panel, panels35.NEW, index)
            dest = root / "broaden" / panel / str(index)
            yield folder, dest


def queries(row):
    plan = row["verification"]["plan"]
    result = {}
    for site in (1, 2, 3, 4):
        initial = [
            f["query"] for f in row["trace"] if f["action"] == "search" and f["shop"] == site
        ]
        if initial and (term := broaden(plan, initial)):
            result[site] = term
    return result


def collect(root):
    chromium = run.preflight()
    webmall = Path(os.environ["BROWSEROPS_WEBMALL_ROOT"])
    for folder, dest in paths(root):
        if (dest / "pages.json").is_file():
            continue
        h, row, digest = replay35.read(folder)
        check(chromium == h["chromium"], "browser changed")
        terms = queries(row)
        dest.mkdir(exist_ok=False, parents=True)
        journal = trace.RunJournal(dest)
        journal.append("run_started", dict(journal=digest, task=row["task"]))
        with native35.Session(webmall, row["task"], evidence=dest / "images") as page:
            check(page.goal == row["goal"], "changed task")
            for site, query in terms.items():
                page.search(site, query)
            journal.append("run_finished", dict(trace=page.trace))
        end = trace.verify_journal(journal.path)[-1]["sha256"]
        trace.write_json(dest / "pages.json", dict(journal=end))
        print(h["panel"], folder.name, len(terms), flush=True)


def verify(root):
    records = []
    for folder, dest in paths(root):
        _, row, digest = replay35.read(folder)
        events = trace.verify_journal(dest / "events.jsonl")
        check(
            [e["event"] for e in events] == ["run_started", "run_finished"]
            and events[0]["payload"] == dict(journal=digest, task=row["task"])
            and json.loads((dest / "pages.json").read_text()) == dict(journal=events[-1]["sha256"]),
            "different probe",
        )
        payload = events[-1]["payload"]
        if not isinstance(payload, dict):
            raise ValueError("missing listings")
        frames = payload["trace"]
        terms = queries(row)
        check(
            len(frames) == 3 * len(terms) + 1
            and frames[0]["action"] == "start"
            and frames[0]["url"] == row["trace"][0]["url"],
            "unexpected probe operations",
        )
        for f in frames:
            audit28.check_image(dest, f["image"])
        batch = set()
        for i, (site, term) in enumerate(terms.items()):
            history = frames[3 * i + 1 : 3 * i + 4]
            check(
                [f["action"] for f in history] == ["open_shop", "fill_search", "search"]
                and all(f["shop"] == site for f in history)
                and history[-1]["query"] == term,
                "wrong probe",
            )
            batch.update(c["url"] for c in history[-1]["items"])
        seen = {item["url"] for f in row["trace"] for item in f.get("items", [])}
        refs = set(json.loads((folder / "replay.json").read_text())["references"])
        records.append(
            dict(
                task=row["task"],
                queries=list(terms.items()),
                actions=len(frames) - 1,
                required=len(refs),
                original=len(seen & refs),
                extra=len((batch - seen) & refs),
                new_cards=len(batch - seen),
            )
        )
    return records


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("directory", type=Path)
    cli.add_argument("--score", action="store_true")
    args = cli.parse_args()
    if args.score:
        records = verify(args.directory)
        trace.write_json(args.directory / "broaden.json", records)
        print(len(records), "probes", sum(r["extra"] for r in records), "extra matching links")
    else:
        collect(args.directory)
