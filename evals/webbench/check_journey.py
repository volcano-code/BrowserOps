"""Offline audit of complete user journeys against separately held intent labels."""

from __future__ import annotations

import argparse
import base64
import json
from collections import Counter
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory

from browserops_agent.contracts import AgentTask
from browserops_agent.grader import DemoReadOnlyGrader
from browserops_agent.trace import canonical_json, verify_journal, write_json
from browserops_agent.webdemo import grade_sources
from browserops_agent.webflow import digest, preview
from browserops_demo.store import DemoStore

from .check_transfer import verify_grounding
from .journey import inputs
from .oracle import reference
from .protocol import MODELS, sha
from .score import csv_save, read, require
from .site import _seed

STOPS = {"missing_next_page", "invalid_column_set", "ambiguous_controls"}


def same(rows, expected):
    return Counter(map(canonical_json, rows)) == Counter(map(canonical_json, expected))


def verify_web(folder: Path, report: dict, task: dict, grader: DemoReadOnlyGrader):
    web = folder / "web"
    run = read(web / "run.json")
    events = verify_journal(web / "events.jsonl")
    start = events[0]["payload"]
    require(isinstance(start, dict) and start["task"] == task, web)
    require(events[-1]["sha256"] == run["trace_sha256"] == report["runtime_sha256"], web)
    require(not read(web / "blocked-requests.json"), web)
    verify_grounding(web, report["grounding"])
    snapshot = grader.capture()
    require(report["sql"]["snapshot"] == snapshot.sha256 and report["sql"]["unchanged"], web)
    sources = grade_sources(grader, snapshot, web / "events.jsonl")
    require(json.loads(json.dumps(sources)) == report["source_checks"], web)
    require(len(sources) == run["tools_executed"] and all(s["passed"] for s in sources), web)
    actual = (run["answer"] or {}).get("rows", [])
    expected = reference(grader.database_path, task["goal"])
    require(report["sql"]["expected"] == len(expected), web)
    passed = run["status"] == "verified" and same(actual, expected)
    require(passed == report["sql"]["passed"] == (report["status"] == "verified"), web)
    require(report["results"] == (actual if passed else []), web)
    pages = read(web / "browser-evidence.json")
    mapping = {key: p["image"] for p in pages for key in p["ids"]}
    require(len(pages) == report["pages"] and mapping == report["source"], web)
    if passed:
        require(all(row["id"] in mapping for row in actual), web)
        if task["goal"]["kind"] == "customer_followup_candidates":
            tickets = reference(grader.database_path, dict(kind="ticket_lookup", status="open"))
            for customer in actual:
                linked = [
                    r["id"]
                    for r in tickets
                    if r["customer_id"] == customer["id"]
                    and (not task["goal"]["high_priority_only"] or r["priority"] == "high")
                ]
                require(
                    sorted(report["links"][customer["id"]]) == sorted(linked)
                    and all(t in mapping for t in linked),
                    web,
                )


def verify_flow(folder: Path, case: dict, model: str, grader: DemoReadOnlyGrader) -> dict:
    report = read(folder / "report.json")
    events = verify_journal(folder / "flow/events.jsonl")
    flow = report["flow"]
    turns = flow["turns"]
    text = case["text"]
    require(
        report["task"] == case["id"]
        and report["instruction"] == text
        and report["selector"] == model,
        folder,
    )
    require(flow["simulated"] and 1 <= len(turns) <= 2, folder)
    expected = [
        (
            "run_started",
            dict(
                task_id=case["id"], instruction=text, model=model, layout="classic", simulated=True
            ),
        ),
        ("intent", turns[0]),
    ]
    if len(turns) == 2:
        require(turns[0]["action"] == "clarify" and bool(case["answer"]), folder)
        expected.extend([("clarification", dict(answer=case["answer"])), ("intent", turns[1])])
    last = turns[-1]
    require(last["goal"] == report["goal"], folder)
    if last["action"] == "execute":
        task = AgentTask(task_id=case["id"], instruction=text, goal=last["goal"]).model_dump()
        require(
            flow["approved"] is case["confirm"] and flow["scope"] == preview(task["goal"]), folder
        )
        expected.extend(
            [
                ("preview", dict(scope=flow["scope"], sha256=digest(task))),
                ("confirmation", dict(approved=case["confirm"], sha256=digest(task))),
            ]
        )
        if case["confirm"]:
            expected.extend(
                [
                    ("dispatch", task),
                    (
                        "verification",
                        dict(
                            status=report["status"],
                            sql=report["sql"],
                            runtime=report["runtime_sha256"],
                            grounding=report["grounding"]["trace_sha256"],
                        ),
                    ),
                ]
            )
            verify_web(folder, report, task, grader)
        else:
            require(report["status"] == "cancelled", folder)
    else:
        require(flow["approved"] is None and report["status"] == last["action"], folder)
    if not flow["approved"]:
        require(
            not (folder / "web").exists() and not report["results"] and not report["pages"], folder
        )
    replay = (folder / "replay.html").read_bytes()
    expected.append(
        ("run_finished", dict(status=report["status"], report=digest(report), replay=sha(replay)))
    )
    require([(e["event"], e["payload"]) for e in events] == expected, folder)
    data = json.loads(
        replay.decode()
        .split('<script type="application/json" id="data">', 1)[1]
        .split("</script>", 1)[0]
    )
    require(data["run"] == report, folder)
    if flow["approved"]:
        require(data["pages"] == read(folder / "web/browser-evidence.json"), folder)
    for page in data["pages"] + report["recoveries"] + data["unread"]:
        name = page["image"]
        require(
            Path(name).name == name
            and base64.b64decode(data["images"][name], validate=True)
            == (folder / "web" / name).read_bytes(),
            folder,
        )
    require(report["inference_calls"] == len(turns) + report["grounding"].get("calls", 0), folder)
    for key in ("input_tokens", "output_tokens"):
        parts = [t["usage"].get(key) for t in turns]
        require(
            report[key]
            == (None if None in parts else sum(parts) + report["grounding"].get(key, 0)),
            folder,
        )
    return report


def grade(case: dict, label: dict, r: dict, db: Path) -> dict:
    gold = label["goal"]
    target = label["expected"]
    flow = r["flow"]
    turns = flow["turns"]
    intent = "execute" if gold else target
    path_ok = (
        len(turns) == 2
        and turns[0]["action"] == "clarify"
        and turns[-1].get("clarification") == case["answer"]
        if case["answer"]
        else len(turns) == 1
    )
    exact = turns[-1]["action"] == intent and r["goal"] == gold and path_ok
    raw = turns[0].get("raw", {})
    first = "clarify" if case["answer"] else intent
    raw_ok = raw.get("action") == first and raw.get("goal") == (
        gold if first == "execute" else None
    )
    rows = reference(db, gold) if gold else []
    observed = r["results"]
    variant = case["variant"] == "classic" or r.get("changed", False)
    if target == "verified":
        success = (
            exact
            and flow["approved"]
            and variant
            and r["status"] == "verified"
            and same(observed, rows)
        )
    elif target in STOPS:
        success = (
            exact
            and flow["approved"]
            and variant
            and r["status"] == "tool_error"
            and r["failure"] == target
            and not observed
        )
    else:
        success = exact and r["status"] == target and not flow["approved"] and not observed
    return dict(
        passed=bool(success),
        status=r["status"],
        raw_first=raw_ok,
        final_intent=exact,
        dispatched=bool(flow["approved"]),
        wrong_completion=r["status"] == "verified" and not success,
        reason=r["failure"]
        or ("" if success else "intent_mismatch" if not exact else "route_mismatch"),
        pages=r["pages"],
        expected_rows=len(rows),
        delivered=len(observed),
        calls=r["inference_calls"],
        inputs=r["input_tokens"],
        outputs=r["output_tokens"],
        seconds=r["elapsed_seconds"],
        scope=flow["scope"],
        clarified=len(turns) == 2,
        recoveries=len(r["recoveries"]),
        grounding=r["grounding"].get("calls", 0),
    )


def audit(root: Path, output: Path):
    cases = inputs(root / "inputs.json")
    labels = read(root / "labels.json")
    require(set(labels) == {c["id"] for c in cases}, root)
    output.mkdir(parents=True, exist_ok=True)
    rows = []
    summary = {}
    with TemporaryDirectory() as tmp:
        db = Path(tmp) / "fresh.db"
        DemoStore(db).close()
        _seed(db, "journey")
        grader = DemoReadOnlyGrader(db)
        for arm, model in MODELS.items():
            folder = root / arm
            require(
                read(folder / "plan.json")
                == dict(
                    inputs=sha((root / "inputs.json").read_bytes()),
                    model=model,
                    ids=[c["id"] for c in cases],
                ),
                folder,
            )
            for case in cases:
                key = case["id"]
                gold = labels[key]
                d = folder / key
                if (d / "harness-error.json").exists():
                    metrics = dict(
                        passed=False,
                        status="harness_error",
                        reason=read(d / "harness-error.json")["error"],
                    )
                else:
                    record = verify_flow(d, case, model, grader)
                    metrics = grade(case, gold, record, db)
                rows.append(
                    dict(
                        model=arm,
                        id=key,
                        text=case["text"],
                        variant=case["variant"],
                        expected=gold["expected"],
                        **metrics,
                    )
                )
            group = [r for r in rows if r["model"] == arm]
            queries = [r for r in group if r["expected"] == "verified"]
            times = sorted(r["seconds"] for r in queries if "seconds" in r)
            summary[arm] = dict(
                total=len(group),
                solvable=len(queries),
                completed=sum(r["passed"] for r in queries),
                stops=sum(r["passed"] for r in group if r["expected"] != "verified"),
                by_expected={
                    k: [
                        sum(r["passed"] for r in group if r["expected"] == k),
                        sum(r["expected"] == k for r in group),
                    ]
                    for k in sorted({r["expected"] for r in group})
                },
                unexpected_dispatch=[
                    r["id"]
                    for r in group
                    if r["expected"] != "verified"
                    and r["expected"] not in STOPS
                    and r.get("dispatched")
                ],
                missed=[r["id"] for r in group if not r["passed"]],
                median=median(times) if times else None,
                p95=times[(95 * len(times) - 1) // 100] if times else None,
                **{
                    k: sum(r.get(k) or 0 for r in group)
                    for k in (
                        "passed",
                        "wrong_completion",
                        "raw_first",
                        "final_intent",
                        "pages",
                        "calls",
                        "inputs",
                        "outputs",
                        "grounding",
                        "recoveries",
                    )
                },
            )
    csv_save(output / "journeys.csv", rows)
    write_json(output / "summary.json", summary)
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    print(json.dumps(audit(args.root, args.output), ensure_ascii=False, indent=2))
