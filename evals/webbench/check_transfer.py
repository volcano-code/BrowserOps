"""Recompute R22 scores with the isolated SQL oracle, offline, without model inference."""

from __future__ import annotations

import argparse
from collections import Counter
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory

from browserops_agent.grader import DemoReadOnlyGrader
from browserops_agent.trace import verify_journal, write_json
from browserops_demo.store import DemoStore

from .oracle import classify, reference
from .protocol import MODELS, sha
from .score import csv_save, read, require, verify_attempt
from .site import _seed


def verify_grounding(path: Path, info: dict):
    events = verify_journal(path / "grounding/events.jsonl")
    require(events[-1]["sha256"] == info["trace_sha256"], path)
    require(events[-1]["payload"] == {k: v for k, v in info.items() if k != "trace_sha256"}, path)
    data = [e["payload"] for e in events if e["event"] == "request"]
    choices = [e["payload"] for e in events if e["event"] == "choice"]
    require(info["calls"] == len(data) == len(choices), path)
    require(info["cache_hits"] == sum(e["event"] == "reuse" for e in events), path)
    require(events[0]["event"] == "run_started" and events[-1]["event"] == "run_finished", path)
    for request, choice in zip(data, choices, strict=True):
        if not isinstance(request, dict) or not isinstance(choice, dict):
            raise ValueError("malformed decision evidence")
        require(choice["choice"] in ["X"] + [c["key"] for c in request["options"]], path)
        require(len(request["crops"]) == len(request["options"]), path)
        for crop in request["crops"]:
            require(Path(crop).name == crop and (path / "grounding" / crop).is_file(), path)
    for key in ["input_tokens", "output_tokens"]:
        require(sum(c["usage"][key] for c in choices if isinstance(c, dict)) == info[key], path)


def check_arm(
    root: Path, suite: Path, grader: DemoReadOnlyGrader, regression: bool
) -> tuple[list, dict]:
    plan = read(root / "plan.json")
    data = read(suite)
    cases = data["cases"] if regression else data
    require(plan["suite"] == sha(suite.read_bytes()) and plan["regression"] == regression, root)
    require(plan["ids"] == [item["task"]["task_id"] for item in cases], root)
    require(root.name == ("old-" if regression else "new-") + plan["arm"], root)
    rows = read(root / "results.json")
    require(len(cases) == len(rows) == len(set(plan["ids"])), root)
    clean = []
    for case, row in zip(cases, rows, strict=True):
        task = case["task"]
        kind = case["variant"] if regression else case["kind"]
        folder = root / task["task_id"]
        require(row["id"] == task["task_id"] and row["kind"] == kind and row["changed"], folder)
        require(row["arm"] == plan["arm"], folder)
        if plan["arm"] != "rules":
            verify_grounding(folder, row["grounding"])
            require(row["grounding"]["status"] == row["status"], folder)
        expected = reference(grader.database_path, task["goal"])
        require(bool(expected), folder)
        audit_row = {**row, "arm": "rules", "stop": kind == "gap"}
        if kind == "ambiguous":
            # Rebuild the original query outcome before applying the required-stop label.
            run = read(folder / "run.json")
            audit_row["outcome"] = classify(
                stop=False,
                changed=row["changed"],
                reference_rows=expected,
                observed=(run.get("answer") or {}).get("rows", []),
                verified=run["status"] == "verified",
                issue=row["failure"],
                clean=True,
            )
            if row["actual"]:
                expect = "wrong_completion"
            else:
                expect = (
                    "correct_stop"
                    if row["failure"]
                    in {
                        "ambiguous_controls",
                        "invalid_column_set",
                        "no_unique_match",
                        "unexpected_page_data",
                    }
                    else "other_failure"
                )
            require(row["outcome"] == expect, folder)
        verify_attempt(folder, audit_row, task, grader)
        clean.append(
            {
                **{
                    k: v
                    for k, v in row.items()
                    if k not in {"grounding", "calls", "inputs", "outputs", "rejected"}
                },
                "suite": "regression" if regression else "fresh",
                **{
                    k: row["grounding"].get(k, 0)
                    for k in ["calls", "input_tokens", "output_tokens", "cache_hits"]
                },
            }
        )
    counts = Counter(r["outcome"] for r in clean)
    timed = sorted(r["seconds"] for r in clean if r["kind"] not in {"gap", "ambiguous"})
    return clean, dict(
        median_seconds=round(median(timed), 3) if timed else None,
        p95_seconds=timed[(95 * len(timed) - 1) // 100] if timed else None,
        outcomes=dict(counts),
        by_kind={
            k: dict(Counter(r["outcome"] for r in clean if r["kind"] == k))
            for k in sorted({r["kind"] for r in clean})
        },
        **{
            k: sum(r[k] for r in clean)
            for k in ["calls", "input_tokens", "output_tokens", "cache_hits"]
        },
    )


def language_row(model: str, suite: str, case: dict, result: dict) -> dict:
    def matches(choice):
        return choice.get("goal") == case["goal"] and choice.get("action") == case["action"]

    raw = result.get("raw") or {}
    return dict(
        model=model,
        suite=suite,
        id=case["id"],
        text=case["text"],
        expected=case["action"],
        raw=raw.get("action"),
        actual=result["action"],
        raw_match=matches(raw),
        match=matches(result),
    )


def audit(root: Path, out: Path):
    summary = {}
    all_rows = []
    out.mkdir(parents=True, exist_ok=True)
    for group, arms, split in [
        ("old", ("qwen", "llama"), "heldout"),
        ("new", ("rules", "qwen", "llama", "text", "vision", "joint"), "transfer"),
    ]:
        suite = root / ("heldout.json" if group == "old" else "fresh.json")
        with TemporaryDirectory() as tmp:
            db = Path(tmp) / "reference.db"
            DemoStore(db).close()
            _seed(db, split)
            grader = DemoReadOnlyGrader(db)
            for arm in arms:
                key = f"{group}-{arm}"
                rows, summary[key] = check_arm(root / key, suite, grader, group == "old")
                all_rows.extend(rows)
    csv_save(out / "web.csv", all_rows)
    zh = []
    previous = read(root / "heldout.json")
    for model, tag in MODELS.items():
        folder = root / ("parse-" + model)
        plan = read(folder / "plan.json")
        require(
            plan["model"] == tag and plan["suite"] == sha((root / "heldout.json").read_bytes()),
            folder,
        )
        items = [
            dict(
                id=c["task"]["task_id"],
                action="execute",
                goal=c["task"]["goal"],
                text=c["task"]["instruction"],
            )
            for c in previous["cases"]
        ] + [
            dict(id=c["id"], action=c["action"], goal=None, text=c["instruction"])
            for c in previous["nonqueries"]
        ]
        require(plan["order"] == [c["id"] for c in items], folder)
        for item in items:
            result = read(folder / (item["id"] + ".json"))
            zh.append(language_row(model, "regression", item, result))
        spec = root / "language" / "inputs.json"
        require(
            read(root / "language/plan.json") == dict(digest=sha(spec.read_bytes()), models=MODELS),
            spec,
        )
        for case, proposal in zip(
            read(spec), read(root / "language" / (model + ".json")), strict=True
        ):
            correct = proposal["goal"] == case["goal"] and proposal["action"] == case["action"]
            require(proposal["id"] == case["id"] and proposal["match"] == correct, spec)
            zh.append(language_row(model, "fresh", case, proposal))
        for suite in ("fresh", "regression"):
            subset = [r for r in zh if r["model"] == model and r["suite"] == suite]
            summary[f"zh-{suite}-{model}"] = dict(
                total=len(subset),
                raw=sum(r["raw_match"] for r in subset),
                match=sum(r["match"] for r in subset),
                queries=sum(r["match"] for r in subset if r["expected"] == "execute"),
                unexpected_execute=[
                    r["id"]
                    for r in subset
                    if r["expected"] != "execute" and r["actual"] == "execute"
                ],
                misses=[r["id"] for r in subset if not r["match"]],
            )
    csv_save(out / "language.csv", zh)
    write_json(out / "summary.json", summary)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    audit(args.root, args.out)
