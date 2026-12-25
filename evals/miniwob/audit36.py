"""Rebuild the R36 study and diagnose forecast value only on executed listing operations."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from browserops_agent import trace
from evals.miniwob import audit33, audit35, host36, native32, replay36, run33
from evals.miniwob import panels36 as p

check = replay36.check


def observations(row, refs):
    """Observe novel URLs in the very next search, never label an unexecuted proposal."""
    frames = row["trace"]
    submitted = {
        url for f in frames if f["action"] == "fill_answer" for url in f["text"].split("###")
    }
    results = []
    for event in row["verification"].get("forecasts", []):
        if not event["executed"]:
            continue
        at = event["at"] + 1
        next_listing = next(
            (f for f in frames[at:] if f["action"] in ("search", "next_page")), None
        )
        if next_listing is None:
            check(frames[-1]["action"] != "submit", "missing listing")
            continue
        expected = "search" if event["move"] == "retry" else "next_page"
        check(
            next_listing["action"] == expected
            and next_listing["shop"] == int(event["site"])
            and next_listing["query"] == event["term"],
            "wrong forecast target",
        )
        seen = {c["url"] for f in frames[:at] for c in f.get("items", [])}
        new = {c["url"] for c in next_listing["items"]} - seen
        results.append(
            dict(
                task=row["task"],
                arm=row["arm"],
                panel=row["panel"],
                **event,
                novel=len(new),
                gain=len(new & set(refs)),
                submitted_gain=len(new & set(refs) & submitted),
            )
        )
    return results


def contingency(events):
    return {
        label: dict(
            n=len(selected),
            useful=sum(e["gain"] > 0 for e in selected),
            new_correct=sum(e["gain"] for e in selected),
            submitted_gain=sum(e["submitted_gain"] for e in selected),
            new_urls=sum(e["novel"] for e in selected),
        )
        for label, selected in [
            ("allow", [e for e in events if e["allow"]]),
            ("block", [e for e in events if not e["allow"]]),
        ]
    }


def matched_blocks(rows, events):
    """Require the same visible history and proposed move before attributing a blocked outcome."""

    def key(e):
        return e["task"], e["at"], e["site"], e["move"], e["term"]

    def prefix(row, at):
        return [{k: v for k, v in f.items() if k != "image"} for f in row["trace"][: at + 1]]

    ungated = {(r["task"]): r for r in rows if r["arm"] == "no_gate36"}
    trials = {key(e): e for e in events if e["arm"] == "no_gate36" and not e["allow"]}
    matches = []
    for row in rows:
        if row["arm"] != p.NEW or row["task"] not in ungated:
            continue
        for e in row["verification"].get("forecasts", []):
            trial = trials.get(key(dict(e, task=row["task"])))
            if (
                not e["executed"]
                and trial
                and prefix(row, e["at"]) == prefix(ungated[row["task"]], e["at"])
            ):
                matches.append(trial)
    return matches


def summarize(rows):
    result = audit35.summarize(rows)
    for name in ("forecasts", "allowed", "blocked"):
        result[name] = sum(r[name] for r in rows)
    return result


def paired(rows, arm):
    # audit35's helper targets its own strategy, so explicitly pair the new R36 policy here.
    from math import comb

    data: dict = audit33.paired(rows, arm, p.NEW)
    check(not data["unpaired"], "different initial observation")
    a, b = data["old_only"], data["new_only"]
    data["sign_p"] = min(1.0, 2 * sum(comb(a + b, i) for i in range(min(a, b) + 1)) / 2 ** (a + b))
    return data


def audit(root: Path, webmall: Path | None = None, bridge=False):
    engine = p.engine(bridge)
    arms = (p.OLD, p.NEW) if bridge else p.ARMS
    identities = {}
    answers = {}
    seen = set()
    rows = []
    events = []
    chromium = set()
    tasks = host36.tasks(webmall) if webmall is not None else None
    for panel, arm, idx, case in p.allocation(bridge):
        folder = run33.folder_for(root, engine, panel, arm, idx)
        h, episode, replay, stats = replay36.load(folder)
        check(
            (h["panel"], h["arm"], h["case"], h["engine"]) == (panel, arm, case, engine),
            "incorrect assignment",
        )
        check(folder not in seen, "duplicate case")
        seen.add(folder)
        identity = {k: h[k] for k in ("model", "digest", "context", "thinking")}
        check(identities.setdefault(engine, identity) == identity, "model mismatch")
        chromium.add(h["chromium"])
        refs = json.loads((folder / "replay.json").read_text())["references"]
        name = case["task"]
        check(answers.setdefault(name, refs) == refs, "answer set changed across arms")
        if tasks is not None:
            check(native32.local(tasks[name]["goal"]) == episode["goal"], "modified goal")
            check([native32.local(a) for a in tasks[name]["answers"]] == refs, "reference mismatch")
        row = audit33.project(h, episode, replay, stats, folder.relative_to(root))
        row.update(audit35.diagnostics(row))
        row["consulted"] = sum(
            d["stage"] == "replan" and d["attempt"] == 0 for d in row["decisions"]
        )
        measured = observations(row, refs)
        if arm != p.OLD:
            check(len(measured) == row["replans"], "incomplete forecast audit")
            check(
                sum(e["gain"] == 0 for e in measured) == row["barren"], "different forecast yield"
            )
        events.extend(measured)
        rows.append(row)
    check(len(chromium) == 1, "inconsistent Chromium")
    for name in ("events.jsonl", "replay.json"):
        check({f.parent for f in root.glob("*/*/*/*/" + name)} == seen, "unexpected trial")
    cohorts = []
    for panel in (*p.CASES, "unseen"):
        panels = ("specific", "vague") if panel == "unseen" else (panel,)
        group = [r for r in rows if r["panel"] in panels]
        if not group:
            continue
        subset = [e for e in events if e["panel"] in panels]
        cohorts.append(
            dict(
                panel=panel,
                engine=engine,
                arms={a: summarize([r for r in group if r["arm"] == a]) for a in arms},
                pairs=[paired(group, a) for a in arms if a != p.NEW],
                ungated=contingency([e for e in subset if e["arm"] == "no_gate36"]),
                matched=contingency(matched_blocks(group, subset))["block"],
            )
        )
    return dict(
        models=identities, chromium=chromium.pop(), cohorts=cohorts, rows=rows, events=events
    )


def compare_engines(main, bridge):
    """Anchor both sizes on identical tasks, browser, start observations and policies."""
    check(main["chromium"] == bridge["chromium"], "different browsers")
    result = {}
    for arm in (p.OLD, p.NEW):
        rows = [
            dict(row, arm=engine)
            for engine, data in (("8B", bridge), ("14B", main))
            for row in data["rows"]
            if row["arm"] == arm and row["panel"] in ("specific", "vague")
        ]
        pair = audit33.paired(rows, "8B", "14B")
        check(pair["n"] == 7 and not pair["unpaired"], "different bridge trials")
        result[arm] = pair
    return result


export = audit35.export


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("directory", type=Path)
    cli.add_argument(
        "--webmall", type=Path, help="Also check against the pinned upstream task sets"
    )
    cli.add_argument("--output", type=Path)
    cli.add_argument("--bridge", action="store_true")
    args = cli.parse_args()
    dest = args.output or args.directory
    dest.mkdir(exist_ok=True, parents=True)
    out, csv = dest / "audit.json", dest / "逐题结果.csv"
    if out.exists() or csv.exists():
        cli.error("choose an empty destination")
    data = audit(args.directory, args.webmall, args.bridge)
    trace.write_json(out, data)
    export(csv, data["rows"])
    print(len(data["rows"]), "audited runs with replays")
    for group in data["cohorts"]:
        print(group["panel"], [(k, v["success"], v["n"]) for k, v in group["arms"].items()])


if __name__ == "__main__":
    main()
