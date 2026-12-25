"""Fresh offline execution of R29 decisions with no model access.

Each dispatch is reconstructed from a validated response. Live control membership
and gesture positions must agree before the new browser receives that dispatch.
"""

from __future__ import annotations

import argparse
import hashlib
import multiprocessing
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

from browserops_agent import gateway, trace
from evals.miniwob import (
    actions29,
    panels29,
    planner26,
    planner27,
    report,
    run,
    run29,
    vision28,
    vision29,
)
from evals.miniwob import (
    replay as old,
)


def journal_strategy(header: dict) -> str:
    strategy, panel = header["strategy"], header["panel"]
    if (
        panel not in panels29.ARMS
        or strategy not in panels29.ARMS[panel]
        or header["cases"] != panels29.PANELS[panel]
        or header["files"] != run29.sources()
        or header["controller_files"] != run29.controller_sources(strategy)
        or header["todo"] != run29.todo_sources(panel)
    ):
        raise ValueError("inconsistent R29 sources or task panel")
    return strategy


def checked_steps(row: dict, strategy: str) -> list[tuple[str, str] | None]:
    if strategy == "long28":
        return old.checked_steps(row, strategy)
    if len(row["steps"]) > panels29.budget(strategy):
        raise ValueError("decision budget exceeded")
    previous: dict = {}
    commands: list[tuple[str, str] | None] = []
    for step in row["steps"]:
        cmd = None
        if "command" in step or "skipped" in step:
            index = step["plan_index"]
            plan = actions29.Plan.model_validate_json(step["reply"]).plan
            if (
                type(index) is not int
                or not 0 <= index < len(plan)
                or (index == 0) is not step["model_call"]
            ):
                raise ValueError("invalid plan index")
            if index:
                if (
                    previous.get("reply") != step["reply"]
                    or previous.get("plan_index") != index - 1
                    or previous.get("scope") != step["scope"]
                    or previous.get("action_error")
                    or not ("command" in previous or previous.get("skipped") is True)
                ):
                    raise ValueError("unbound plan suffix")
            elif len(plan) > step["limit"]:
                raise ValueError("plan too long")
            action = plan[index]
            command = action.command(step["page"], step["scope"], step["points"])
            if "skipped" in step:
                basic = action.basic()
                if (
                    step["skipped"] is not True
                    or "command" in step
                    or basic is None
                    or not planner27.redundant(basic, step["page"])
                ):
                    raise ValueError("invalid skip")
            elif command != step["command"]:
                raise ValueError("command differs from model reply")
            else:
                cmd = command, action.target
        elif not step["model_call"] and "plan_index" not in step:
            raise ValueError("missing decision")
        commands.append(cmd)
        previous = step
    return commands


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def replay(env: Any, row: dict, flatten: Any, strategy: str) -> dict:
    commands = checked_steps(row, strategy)
    obs, _ = env.reset(seed=row["seed"])
    differences: list[str] = []
    images: list[dict] = []
    raws: list[dict] = []
    initial = digest(vision28.frame(obs, [])[0])
    if initial != row["initial_image_sha256"]:
        differences.append("initial_pixels")
    reward, terminated, truncated = 0, False, False
    raw_reward = None
    if row["goal"] != obs["goal"]:
        differences.append("goal")
    else:
        for i, step in enumerate(row["steps"], 1):
            if terminated or truncated:
                differences.append(f"early_end:{i}")
                break
            page, ids = planner26.observe(obs, flatten)
            if "image_sha256" in step:
                png, _ = vision28.frame(obs, ids)
                if strategy != "long28":
                    raw = digest(png)
                    raws.append({"step": i, "sha256": raw})
                    if raw != step["raw_image_sha256"]:
                        differences.append(f"raw_pixels:{i}")
                    png, geo = vision29.frame(obs, ids, page)
                    if geo != step["visual_geometry"]:
                        differences.append(f"geometry:{i}")
                sha = digest(png)
                images.append({"step": i, "sha256": sha})
                if sha != step["image_sha256"]:
                    differences.append(f"pixels:{i}")
            if page != step["page"]:
                differences.append(f"page:{i}")
                if step.get("skipped"):
                    break
            checked = commands[i - 1]
            if checked is None:
                continue
            command, target = checked
            if target not in ids:
                differences.append(f"target_absent:{i}")
                break
            if strategy != "long28":
                points = actions29.locations(obs, page, row["goal"], strategy != "novision29")
                action = actions29.Plan.model_validate_json(step["reply"]).plan[step["plan_index"]]
                try:
                    check = action.command(page, step["scope"], points)
                except ValueError:
                    check = ""
                if check != command or points != step["points"]:
                    differences.append(f"target_absent:{i}")
                    break
            obs, reward, terminated, truncated, info = env.step(command)
            raw_reward = info["task_info"].get("RAW_REWARD_GLOBAL")
            if bool(obs["last_action_error"]) != step["action_error"]:
                differences.append(f"action_error:{i}")
    result = {
        "reward": float(reward),
        "raw_reward": raw_reward,
        "terminated": bool(terminated),
        "truncated": bool(truncated),
        "success": bool(reward == 1 and terminated and not truncated),
    }
    expected = {k: row[k] for k in ("reward", "raw_reward", "terminated", "truncated")}
    expected["success"] = row["outcome"] == "success"
    differences.extend(k for k in result if expected[k] != result[k])
    return {
        "task": row["task"],
        "seed": row["seed"],
        "differences": differences,
        "image_checks": images,
        "raw_image_checks": raws,
        "initial": initial,
        "expected": expected,
        "actual": result,
    }


def episode(job: tuple[str, dict, str]) -> dict:
    url, row, strategy = job
    env, flatten = run29.environment(url, row["task"])
    try:
        return replay(env, row, flatten, strategy)
    finally:
        env.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--workers", type=int, choices=range(1, 5), default=4)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("choose a new output file")
    plan, _, digest = report.read(args.directory)
    events = trace.verify_journal(args.directory / "events.jsonl")
    header: Any = events[0]["payload"]
    if (
        digest != events[-1]["sha256"]
        or header["html_sha256"] != run.HTML
        or header["commit"] != run.COMMIT
    ):
        parser.error("unexpected journal or benchmark version")
    rows: list[Any] = [e["payload"] for e in events[1:-1]]
    try:
        strategy = journal_strategy(header)
        for row in rows:
            checked_steps(row, strategy)
    except (KeyError, ValueError) as exc:
        parser.error(str(exc))
    url = run.html_url(args.root)
    if run.preflight() != header["chromium"]:
        parser.error("Chromium version differs from recorded run")
    results = []
    with (
        gateway.without_model_api_key(),
        ProcessPoolExecutor(args.workers, mp_context=multiprocessing.get_context("spawn")) as pool,
    ):
        for i, result in enumerate(pool.map(episode, [(url, row, strategy) for row in rows]), 1):
            results.append(result)
            if i % 10 == 0:
                print(f"{i}/{len(rows)}", flush=True)
    mismatches = [r for r in results if r["differences"]]
    summary = {
        "model": plan.model,
        "journal_sha256": digest,
        "protocol_sha256": plan.protocol_sha256,
        "chromium": header["chromium"],
        "episodes": len(results),
        "successes": sum(r["actual"]["success"] for r in results),
        "matching_verdicts": sum(
            r["actual"] == r["expected"] and "goal" not in r["differences"] for r in results
        ),
        "exact_matches": len(results) - len(mismatches),
        "mismatches": mismatches,
    }

    summary["initial_checks"] = [
        {"task": r["task"], "seed": r["seed"], "sha256": r["initial"]} for r in results
    ]
    for field in ("image_checks", "raw_image_checks"):
        summary[field] = [
            {"task": r["task"], "seed": r["seed"], **check} for r in results for check in r[field]
        ]
    if "panel" in header:
        summary.update(strategy=strategy, panel=header["panel"])
    args.output.parent.mkdir(parents=True, exist_ok=True)
    trace.write_json(args.output, summary)


if __name__ == "__main__":
    main()
