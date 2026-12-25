"""Offline R33 verification. Never aggregate success across unrelated cohorts."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from statistics import mean

from browserops_agent import trace
from evals.miniwob import audit32, inference33, layoutstudy33, replay33, report, run33
from evals.miniwob import panels33 as p

check = replay33.check
ENGINES = ("local14", "local", "cloud")


def registry(engine, *, layouts=False):
    # The small-model bridge is restricted to two policies on the prior failures.
    for panel in ["review"] if engine == "local" else p.CASES:
        for arm in (p.OLD, p.NEW) if engine == "local" else p.arms(panel):
            for i, case in enumerate(p.cases(panel), 1):
                yield panel, arm, i, case

    if layouts and engine == "local14":
        for arm in p.UI:
            for i, case in enumerate(layoutstudy33.benchmark().CASES, 1):
                yield "layout", arm, i, case


def project(h, row, proof, coverage, path):
    ui = h["panel"] in ("repair", "layout")
    if ui:
        win = report.Episode.model_validate(row).full_credit
        score = row["raw_reward"] or 0.0
        frames = [
            dict(**f, action="start" if not i else "execute") for i, f in enumerate(row["frames"])
        ]
        coverage = dict(
            required=1,
            correct=int(win),
            wrong=0,
            shops=0,
            visible=0,
            initial_correct_visible=0,
            extra_correct_visible=0,
            extra_correct_submitted=0,
            turns=0,
            opened=0,
            visited=0,
            replans=sum(
                any(k in s.get("verify", "").lower() for k in ("replan", "revise plan"))
                for s in row["steps"][:-1]
            ),
        )
    else:
        win = coverage["strict"]
        score = row["host"]["score"]
        frames = row["trace"]
    decisions = row["decisions"]
    return dict(
        suite="layouts" if h["panel"] == "layout" else "ui" if ui else "webmall",
        group=row["group"],
        engine=h["engine"],
        model=h["model"],
        panel=h["panel"],
        task=row["task"],
        seed=row["seed"],
        arm=h["arm"],
        directory=path.as_posix(),
        goal=row["goal"],
        success=win,
        outcome=row["outcome"],
        score=score,
        calls=len(decisions),
        actions=len(frames) - 1,
        verdict_match=proof["verdict_match"],
        exact=not proof["differences"],
        confirmed=win and proof["verdict_match"],
        cost_cny=sum(s["cost_micro"] for s in decisions) / 1_000_000,
        input_tokens=sum(s["input_tokens"] for s in decisions),
        output_tokens=sum(s["output_tokens"] for s in decisions),
        invalid=sum(bool(s.get("error")) for s in decisions),
        first=frames[0]["image"],
        start_text=inference33.digest(frames[0]["page" if ui else "url"]),
        **coverage,
        trace=frames,
        decisions=decisions,
    )


def summarize(rows):
    keys = (
        "success",
        "confirmed",
        "actions",
        "turns",
        "extra_correct_visible",
        "extra_correct_submitted",
        "calls",
        "input_tokens",
        "output_tokens",
        "invalid",
        "replans",
        "correct",
        "required",
        "wrong",
        "verdict_match",
        "exact",
    )
    return dict(
        n=len(rows),
        mean_score=mean(r["score"] for r in rows),
        **{k: sum(r[k] for r in rows) for k in keys},
    )


def paired(rows, old, new):
    def index(arm):
        return {(r["task"], r["seed"]): r for r in rows if r["arm"] == arm}

    a, b = index(old), index(new)
    check(a.keys() == b.keys(), "different assignment")
    paired = [k for k in a if all(a[k][f] == b[k][f] for f in ("first", "goal", "start_text"))]
    return dict(
        old=old,
        new=new,
        n=len(paired),
        unpaired=[list(k) for k in a if k not in paired],
        old_only=sum(a[k]["success"] and not b[k]["success"] for k in paired),
        new_only=sum(b[k]["success"] and not a[k]["success"] for k in paired),
        mean_change=mean(b[k]["score"] - a[k]["score"] for k in paired) if paired else None,
    )


def audit(root: Path):
    rows = []
    identity = {}
    seen = set()
    journals = set()
    refs = {}
    browser = set()
    for engine in ENGINES:
        if not (root / engine).exists():
            continue
        for panel, arm, i, case in registry(engine, layouts=(root / engine / "layout").exists()):
            folder = run33.folder_for(root, engine, panel, arm, i)
            h, episode, replay, coverage = replay33.load(folder)
            journals.add(folder / "events.jsonl")
            check(
                (h["case"], h["engine"], h["arm"], h["panel"]) == (case, engine, arm, panel),
                "wrong journal at registered path",
            )
            signature = {k: h.get(k) for k in ("model", "digest", "thinking", "effort", "context")}
            check(
                identity.setdefault(engine, signature) == signature, "weights or settings changed"
            )
            browser.add(h["chromium"])
            if panel not in ("repair", "layout"):
                answers = json.loads((folder / "replay.json").read_text())["references"]
                check(refs.setdefault(episode["task"], answers) == answers, "different answers")
            key = (engine, arm, case["task"], case["seed"])
            check(key not in seen, "reused trial")
            seen.add(key)
            rows.append(project(h, episode, replay, coverage, folder.relative_to(root)))
    check(len(browser) == 1, "missing evidence or changed Chromium")
    check(set(root.glob("*/*/*/*/events.jsonl")) == journals, "unregistered journal")
    cohorts = []
    for engine in identity:
        for panel in (*p.CASES, "layout"):
            group = [r for r in rows if r["engine"] == engine and r["panel"] == panel]
            if not group:
                continue
            arms = {
                arm: summarize([r for r in group if r["arm"] == arm])
                for arm in dict.fromkeys(r["arm"] for r in group)
            }
            new = p.UI[1] if panel in ("repair", "layout") else p.NEW
            pairs = [paired(group, arm, new) for arm in arms if arm != new]
            cohorts.append(dict(engine=engine, panel=panel, arms=arms, pairs=pairs))
    if "cloud" in identity:
        ledger = root / "cloud-usage.jsonl"
        check(ledger.is_file(), "missing cloud accounting")
        with inference33.Ledger(ledger, inference33.MAX_MICRO).locked() as (_, entries):
            billed = {e["id"]: e["billed"] for e in entries if "billed" in e}
            paid = [s for r in rows if r["engine"] == "cloud" for s in r["decisions"]]
            check(len({s["reservation"] for s in paid}) == len(paid), "duplicated charge")
            check(all(s["cost_micro"] == billed[s["reservation"]] for s in paid), "charge mismatch")
    return dict(models=identity, chromium=browser.pop(), cohorts=cohorts, rows=rows)


def export(path, rows):
    audit32.export(
        path,
        [
            {k: v for k, v in row.items() if k not in ("trace", "decisions", "strict")}
            for row in rows
        ],
    )


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("directory", type=Path)
    cli.add_argument("--output", type=Path)
    args = cli.parse_args()
    dest = args.output or args.directory
    dest.mkdir(exist_ok=True, parents=True)
    out = dest / "audit.json"
    csv = dest / "逐题结果.csv"
    if out.exists() or csv.exists():
        cli.error("choose a new destination")
    data = audit(args.directory)
    trace.write_json(out, data)
    export(csv, data["rows"])
    print(len(data["rows"]), "unique episodes")
