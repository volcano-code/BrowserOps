"""Offline scoring of paired browser attempts and language predictions. No model calls."""

from __future__ import annotations

import argparse
import csv
import json
import math
from collections import Counter
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from typing import Any

from browserops_agent.grader import DemoReadOnlyGrader
from browserops_agent.trace import verify_journal, write_json
from browserops_agent.webdemo import grade_sources
from browserops_demo.store import DemoStore

from .oracle import classify, reference
from .protocol import MODELS, VARIANTS, load, schedule, sha
from .site import _seed

ARMS = ("fixed", "rules", "qwen", "llama", "no_history", "no_retry")


def read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def require(ok: bool, where: object):
    if not ok:
        raise ValueError(f"evidence mismatch in {where}")


def csv_save(path: Path, rows: list[dict]):
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        fields = list(dict.fromkeys(k for r in rows for k in r))
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def verify_attempt(folder: Path, row: dict, task: dict, grader: DemoReadOnlyGrader):
    if row["outcome"] == "harness_error":
        return
    run = read(folder / "run.json")
    audit = read(folder / "audit.json")
    journal = verify_journal(folder / "events.jsonl")
    start = journal[0]["payload"]
    require(isinstance(start, dict) and start.get("task") == task, folder)
    require(journal[-1]["sha256"] == run["trace_sha256"], folder)
    require(run["status"] == row["status"], folder)
    baseline = grader.capture()
    gold = reference(grader.database_path, task["goal"])
    require(audit["db"] == baseline.sha256 and audit["expected"] == gold, folder)
    checks = grade_sources(grader, baseline, folder / "events.jsonl")
    require(json.loads(json.dumps(checks)) == audit["source_checks"], folder)
    observed = (run.get("answer") or {}).get("rows", [])
    require(len(observed) == row["actual"] and len(gold) == row["expected"], folder)
    changed = "1" in audit["marker"]
    require(changed == row["changed"], folder)
    clean = (
        not read(folder / "blocked-requests.json")
        and len(checks) == run["tools_executed"]
        and all(c["passed"] for c in checks)
    )
    outcome = classify(
        stop=row["stop"],
        changed=changed,
        reference_rows=gold,
        observed=observed,
        verified=run["status"] == "verified",
        issue=row["failure"],
        clean=clean,
    )
    require(row["outcome"] == outcome, folder)
    if row["arm"] not in {"fixed", "rules"}:
        trace = verify_journal(folder / "react/events.jsonl")
        require(trace[-1]["sha256"] == audit["react_trace"], folder)
        pg = trace[0]["payload"]
        require(
            isinstance(pg, dict) and pg["history"] == (0 if row["arm"] == "no_history" else 2),
            folder,
        )
        calls = [e for e in trace if e["event"] == "request"]
        require(row["calls"] == run["model_calls"] + len(calls), folder)
        expected_model = MODELS.get(row["arm"], MODELS["qwen"])
        decisions = [e["payload"] for e in trace if e["event"] == "decision"]
        usage = [e["payload"] for e in journal if e["event"] == "model_usage"]
        for item in usage:
            require(
                isinstance(item, dict) and item["model"] in {expected_model, "unavailable"}, folder
            )
        if len(decisions) == len(calls) and all(isinstance(d, dict) for d in decisions):
            for key, label in (("input_tokens", "inputs"), ("output_tokens", "outputs")):
                counts = [d["usage"][key] for d in decisions if isinstance(d, dict)]
                if run[key] is not None and None not in counts:
                    require(row[label] == run[key] + sum(counts), folder)
        for event in trace:
            payload = event["payload"]
            if event["event"] == "decision" and isinstance(payload, dict):
                require(payload["model"] == expected_model, folder)


def summarize(rows: list[dict]) -> dict:
    valid = [r for r in rows if not r["stop"]]
    versions = {
        k: {r["id"]: r["outcome"] == "verified" for r in valid if (r["variant"] == "classic") == k}
        for k in (True, False)
    }
    standard, variant = versions[True], versions[False]
    seconds = sorted(r["seconds"] for r in rows)
    return {
        "classic": sum(standard.values()),
        "variant": sum(variant.values()),
        "paired_classic": sum(standard[k] for k in variant),
        "lost": sum(standard[k] and not variant[k] for k in variant),
        "gained": sum(not standard[k] and variant[k] for k in variant),
        "stops": sum(r["outcome"] == "correct_stop" for r in rows),
        "wrong_completion": sum(r["outcome"] == "wrong_completion" for r in rows),
        "outcomes": dict(Counter(r["outcome"] for r in rows)),
        "by_variant": {
            v: dict(Counter(r["outcome"] for r in rows if r["variant"] == v)) for v in VARIANTS
        },
        "median_s": median(seconds),
        "p95_s": seconds[math.ceil(0.95 * len(seconds)) - 1],
        **{
            key: sum(r[key] for r in rows) if all(r.get(key) is not None for r in rows) else None
            for key in ("inputs", "outputs", "calls", "rejected", "corrections")
        },
    }


def score(root: Path, output: Path):
    path = root / "heldout.json"
    data = load(path)
    cases = {c["task"]["task_id"]: c for c in data["cases"]}
    digest = sha(path.read_bytes())
    all_rows = []
    summary = {"suite": digest, "arms": {}, "language": {}, "comparisons": {}}
    output.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory() as tmp:
        database = Path(tmp) / "synthetic.db"
        DemoStore(database).close()
        _seed(database, "heldout")
        grader = DemoReadOnlyGrader(database)
        for arm in ARMS:
            plan = read(root / arm / "plan.json")
            rows = read(root / arm / "results.json")
            order = schedule(data, arm)
            require(plan["suite"] == digest and plan["arm"] == arm, arm)
            require([list(x) for x in order] == plan["order"] and len(rows) == len(order), arm)
            for row, (key, v) in zip(rows, order, strict=True):
                require(
                    (row["arm"], row["id"], row["variant"], row["stop"])
                    == (arm, key, v, v == "gap"),
                    arm,
                )
                verify_attempt(root / arm / f"{key}-{v}", row, cases[key]["task"], grader)
            summary["arms"][arm] = summarize(rows)
            all_rows.extend(rows)
    for row in all_rows:
        row["instruction"] = cases[row["id"]]["task"]["instruction"]
    csv_save(output / "runs.csv", all_rows)
    paired = {(r["arm"], r["id"], r["variant"]): r["outcome"] for r in all_rows}
    for arm in ARMS:
        if arm == "qwen":
            continue
        wins = []
        losses = []
        for key, v in schedule(data, arm):
            if v == "gap":
                continue
            main = paired["qwen", key, v] == "verified"
            other = paired[arm, key, v] == "verified"
            if main != other:
                (wins if main else losses).append(key + "-" + v)
        summary["comparisons"][arm] = {"qwen_only": wins, "other_only": losses}
    lang = []
    for arm, model in MODELS.items():
        directory = root / f"parse-{arm}"
        plan = read(directory / "plan.json")
        require(plan["suite"] == digest and plan["model"] == model, arm)
        queries = {k: ("execute", c["task"]["goal"]) for k, c in cases.items()}
        queries.update({x["id"]: (x["action"], None) for x in data["nonqueries"]})
        require(list(queries) == plan["order"], arm)
        matching = set()
        raw_matches = 0
        for key, (action, goal) in queries.items():
            prediction = read(directory / f"{key}.json")
            match = prediction["action"] == action and prediction["goal"] == goal
            raw = prediction.get("raw", {})
            raw_match = raw.get("action") == action and raw.get("goal") == goal
            if key in cases and raw_match:
                raw_matches += 1
            if match:
                matching.add(key)
            lang.append(
                dict(
                    model=model,
                    id=key,
                    expected=action,
                    actual=prediction["action"],
                    match=match,
                    raw_match=raw_match,
                    raw_goal=json.dumps(raw.get("goal")),
                    gold=json.dumps(goal),
                    predicted=json.dumps(prediction["goal"]),
                )
            )
        summary["language"][arm] = {
            "raw_goal_match": raw_matches,
            "goal_match": len(matching.intersection(cases)),
            "other_match": len(matching.difference(cases)),
            "unexpected_execute": [
                r["id"]
                for r in lang
                if r["model"] == model and r["expected"] != "execute" and r["actual"] == "execute"
            ],
            "joint_classic": sum(
                k in matching and paired[arm, k, "classic"] == "verified" for k in cases
            ),
            "joint_variant": sum(
                k in matching and paired[arm, k, c["variant"]] == "verified"
                for k, c in cases.items()
                if not c["stop"]
            ),
        }
    csv_save(output / "language.csv", lang)
    write_json(output / "metrics.json", summary)
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    score(args.root, args.output)
