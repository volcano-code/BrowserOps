"""Run and replay a separate post-development TodoMVC arm.

Use --output DIR --panel PANEL --strategy STRATEGY to collect and replay.
--defer-replay only collects. Use --output DIR --replay later without Ollama.
These are separate journals, never replacement trials for the primary study.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import os
import platform
from importlib.metadata import version
from pathlib import Path

from browserops_agent import gateway, trace
from evals.miniwob import (
    audit29,
    panels29,
    planner29,
    replay29,
    report,
    run,
    run29,
    todo29,
    vision28,
)

PANELS = {"external29": ("sequence29",), "transfer29": ("grounded29", "sequence29")}
BASE = "grounded29"  # Both controllers use the identical R29 action language.


def cases(panel: str) -> list[dict]:
    if panel == "external29":
        return panels29.PANELS[panel]
    if panel == "transfer29":
        return list(importlib.import_module("evals.miniwob.transfer29").CASES)
    raise ValueError("unknown follow-up panel")


def environment(panel: str, task: str):
    if panel == "external29":
        return todo29.make(task)
    if panel == "transfer29":
        return importlib.import_module("evals.miniwob.transfer29").make(task)
    raise ValueError("unknown follow-up panel")


def sources(panel: str, strategy: str) -> dict[str, str]:
    modules = ["followup29.py", "replay29.py", "todo29.py", "audit29.py", "report.py"]
    if strategy == "sequence29":
        modules.append("sequence29.py")
    if panel == "transfer29":
        modules.append("transfer29.py")
    return {**run29.sources(), **run29.controller_sources(BASE), **run29.hashes(*modules)}


def fixed(panel: str, strategy: str) -> dict:
    if strategy not in PANELS.get(panel, ()):
        raise ValueError("unexpected follow-up strategy")
    return dict(
        study="R29b",
        panel=panel,
        strategy=strategy,
        cases=cases(panel),
        files=sources(panel, strategy),
        vision_limit=vision28.MAX_FRAMES,
        budget=panels29.budget(BASE),
        vision_model=vision28.MODEL,
        upstream=todo29.COMMIT,
        assets=todo29.MANIFEST,
    )


def execute(directory: Path, panel: str, strategy: str, model: str) -> None:
    spec = fixed(panel, strategy)
    controller = (
        planner29 if strategy == BASE else importlib.import_module("evals.miniwob.sequence29")
    )
    info = run.local_model(model)
    vision = vision28.local_model()
    protocol = dict(
        **spec,
        chromium=run.preflight(),
        python=platform.python_version(),
        packages={k: version(k) for k in ("playwright", "pydantic", "httpx", "pillow", "numpy")},
        workers=1,
        ollama=info["ollama"],
        vision_digest=vision["digest"],
        vision_ollama=vision["ollama"],
        vision_cpu_adapter=os.environ.get("BROWSEROPS_R29_VISION_CPU") == "1",
    )
    digest = hashlib.sha256(trace.canonical_json(protocol).encode()).hexdigest()
    journal = trace.RunJournal(directory)
    journal.append("run_started", {**protocol, **info, "protocol_sha256": digest})
    with gateway.without_model_api_key():
        for i, case in enumerate(spec["cases"], 1):
            env, flatten = environment(panel, case["task"])
            try:
                captured = run29.Captured(env, directory)
                response = controller.interact(
                    captured, case["seed"], model, flatten, strategy, directory
                )
                row = {**response, **case, "initial_image_sha256": captured.initial}
                audit29.check_case(directory, BASE, row, report.Episode.model_validate(row))
                journal.append("episode", row)
                print("episode", i, "/", len(spec["cases"]), flush=True)
            finally:
                env.close()
    if (
        info != run.local_model(model)
        or vision != vision28.local_model()
        or spec != fixed(panel, strategy)
    ):
        raise ValueError("runtime changed during the follow-up")
    journal.append("run_finished", {"episodes": len(spec["cases"])})


def read(directory: Path) -> tuple[dict, str, list[dict]]:
    _, episodes, digest = report.read(directory)
    events = trace.verify_journal(directory / "events.jsonl")
    header = events[0]["payload"]
    if not isinstance(header, dict) or digest != events[-1]["sha256"]:
        raise ValueError("journal changed")
    spec = fixed(header["panel"], header["strategy"])
    if any(header[k] != v for k, v in spec.items()) or header["workers"] != 1:
        raise ValueError("follow-up protocol mismatch")
    for field in ("digest", "vision_digest"):
        audit29.sha(header[field])
    rows = []
    for event, episode in zip(events[1:-1], episodes, strict=True):
        row = event["payload"]
        if not isinstance(row, dict):
            raise ValueError("invalid episode")
        audit29.check_case(directory, BASE, row, episode)
        rows.append(row)
    return header, digest, rows


def replay(directory: Path) -> None:
    output = directory / "replay.json"
    if output.exists():
        raise FileExistsError(output)
    header, digest, rows = read(directory)
    if run.preflight() != header["chromium"]:
        raise ValueError("replay Chromium version changed")
    results = []
    with gateway.without_model_api_key():
        for i, row in enumerate(rows, 1):
            env, flatten = environment(header["panel"], row["task"])
            try:
                results.append(replay29.replay(env, row, flatten, BASE))
                print("replay", i, "/", len(rows), flush=True)
            finally:
                env.close()
    mismatches = [r for r in results if r["differences"]]
    data = {k: header[k] for k in ("model", "strategy", "panel", "chromium", "protocol_sha256")}
    data.update(
        journal_sha256=digest,
        episodes=len(results),
        mismatches=mismatches,
        exact_matches=len(results) - len(mismatches),
        successes=sum(r["actual"]["success"] for r in results),
        matching_verdicts=sum(
            r["actual"] == r["expected"] and "goal" not in r["differences"] for r in results
        ),
        initial_checks=[dict(task=r["task"], seed=r["seed"], sha256=r["initial"]) for r in results],
    )
    for key in ("image_checks", "raw_image_checks"):
        data[key] = [dict(task=r["task"], seed=r["seed"], **c) for r in results for c in r[key]]
    audit29.check_replay(header, digest, rows, data)
    trace.write_json(output, data)


def check(directory: Path) -> list[dict]:
    """Offline integrity check. Return original episodes, including failed trials."""
    header, digest, rows = read(directory)
    data = json.loads((directory / "replay.json").read_text(encoding="utf-8"))
    audit29.check_replay(header, digest, rows, data)
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--panel", choices=PANELS)
    parser.add_argument("--strategy", choices=(BASE, "sequence29"))
    parser.add_argument("--model")
    stage = parser.add_mutually_exclusive_group()
    stage.add_argument("--replay", action="store_true")
    stage.add_argument("--defer-replay", action="store_true")
    args = parser.parse_args()
    if (args.output / "replay.json").exists():
        parser.error("replay already exists")
    if args.replay:
        header, _, _ = read(args.output)
        for key in ("panel", "strategy", "model"):
            if getattr(args, key) and getattr(args, key) != header[key]:
                parser.error("arguments do not match the journal")
    else:
        if args.strategy not in PANELS.get(args.panel, ()):
            parser.error("specify a registered panel and strategy")
        if (args.output / "events.jsonl").exists():
            parser.error("journal already exists")
        execute(args.output, args.panel, args.strategy, args.model or "qwen3:8b-q4_K_M")
    if not args.defer_replay:
        replay(args.output)
        check(args.output)


if __name__ == "__main__":
    main()
