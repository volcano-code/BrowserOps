"""Re-execute a complete frozen MiniWoB journal offline, without a model."""

from __future__ import annotations

import argparse
import hashlib
import importlib
import logging
import multiprocessing
from concurrent.futures import ProcessPoolExecutor
from functools import partial
from pathlib import Path
from typing import Any

from browserops_agent import gateway, trace
from evals.miniwob import panels26, panels28, policy, report, run


def journal_strategy(header: dict) -> str:
    if "panel" not in header and "strategy" not in header:
        if header["cases"] in (run.PANEL, run.SMOKE):
            return "legacy"
    else:
        strategy = header.get("strategy")
        panel = header.get("panel")
        if isinstance(strategy, str) and isinstance(panel, str):
            if panel in panels28.PANELS:
                allowed = panels28.ARMS[panel]
                cases = panels28.PANELS[panel]
            else:
                allowed = panels26.STRATEGIES
                cases = panels26.PANELS.get(panel)
            if cases and strategy in allowed and header.get("cases") == cases:
                return strategy
    raise ValueError("unrecognized panel, strategy or case order")


def checked_command(
    step: dict, strategy: str = "legacy", previous: dict | None = None
) -> tuple[str, str]:
    """Build from the original response. Recorded commands are never executable input."""
    _, ids = policy.observation(step["page"])
    allow_skip = strategy == "adaptive" or strategy in panels28.STRATEGIES
    if strategy == "legacy":
        action = policy.Action.model_validate_json(step["reply"])
    else:
        from evals.miniwob.planner26 import Plan

        plan = Plan.model_validate_json(step["reply"]).plan
        index = step.get("plan_index")
        if type(index) is not int or not 0 <= index < len(plan):
            raise ValueError("invalid plan index")
        if step.get("model_call") is not (index == 0):
            raise ValueError("model call flag disagrees with plan index")
        if index and (
            previous is None
            or (
                "command" not in previous
                and not (
                    allow_skip
                    and previous.get("skipped") is True
                    and previous.get("page") == step["page"]
                )
            )
            or previous.get("reply") != step["reply"]
            or previous.get("plan_index") != index - 1
        ):
            raise ValueError("queued command lacks an uninterrupted plan prefix")
        action = plan[index]
    command = action.command(ids)
    if "skipped" in step:
        if not allow_skip or "command" in step or step["skipped"] is not True:
            raise ValueError("invalid skip marker")
        from evals.miniwob.planner27 import redundant

        if step.get("verify") != "already_satisfied" or not redundant(action, step["page"]):
            raise ValueError("skipped action lacks positive readback")
        return "", action.target
    if command != step["command"]:
        raise ValueError("recorded command does not match the validated model reply")
    return command, action.target


def checked_steps(row: dict, strategy: str) -> list[tuple[str, str] | None]:
    steps = row["steps"]
    # R25–27 journals remain bound to the original six-slot limit.
    limit = panels28.budget(strategy) if strategy in panels28.STRATEGIES else policy.MAX_CALLS
    if len(steps) > limit:
        raise ValueError("step count exceeds policy budget")
    result = []
    for i, step in enumerate(steps):
        checked = None
        if "command" in step or "skipped" in step:
            checked = checked_command(step, strategy, steps[i - 1] if i else None)
            if "skipped" in step:
                checked = None
        result.append(checked)
    return result


def replay(env: Any, row: dict, flatten: Any, strategy: str = "legacy") -> dict:
    commands = checked_steps(row, strategy)
    obs, _ = env.reset(seed=row["seed"])
    differences = []
    images: list[dict] = []
    reward, terminated, truncated = 0, False, False
    raw_reward = None
    if obs["goal"] != row["goal"]:
        differences.append("goal")
    else:
        for i, step in enumerate(row["steps"], 1):
            if terminated or truncated:
                differences.append(f"early_end:{i}")
                break
            page, ids = policy.observation(
                flatten(
                    obs["axtree_object"],
                    extra_properties=obs["extra_element_properties"],
                    with_clickable=True,
                    skip_generic=False,
                )
            )
            if "image_sha256" in step:
                from evals.miniwob import vision28

                png, _ = vision28.frame(obs, ids)
                sha = hashlib.sha256(png).hexdigest()
                images.append({"step": i, "sha256": sha})
                if sha != step["image_sha256"]:
                    differences.append(f"pixels:{i}")
            if page != step["page"]:
                differences.append(f"page:{i}")
                if step.get("skipped"):
                    break  # No positive readback on this live page for the suffix.
            checked = commands[i - 1]
            if checked is None:
                continue  # Invalid reply, gateway failure or repetition stop.
            command, target = checked
            if target not in ids:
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
        "expected": expected,
        "actual": result,
    }


def episode(job: tuple[str, dict, str]) -> dict:
    url, row, strategy = job
    if row["task"] in {"journey-contact", "journey-stock"}:
        from evals.miniwob import journey28

        env, flatten = journey28.make(row["task"])
        try:
            return replay(env, row, flatten, strategy)
        finally:
            env.close()
    logging.getLogger("browsergym.core.env").setLevel(logging.ERROR)
    importlib.import_module("browsergym.miniwob")
    actions = importlib.import_module("browsergym.core.action.highlevel").HighLevelActionSet(
        subsets=["bid"], strict=True, multiaction=False
    )
    obs_tools = importlib.import_module("browsergym.utils.obs")
    flatten = partial(
        obs_tools.flatten_axtree_to_str,
        ignored_properties=(*obs_tools.IGNORED_AXTREE_PROPERTIES, "url"),
    )
    env = importlib.import_module("gymnasium").make(
        "browsergym/miniwob." + row["task"],
        task_kwargs={"base_url": url},
        action_mapping=actions.to_python_code,
        slow_mo=0,
        pw_chromium_kwargs=run.chromium(),
        pw_context_kwargs={"offline": True},
    )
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
    if header.get("panel") in panels28.PANELS:
        summary["image_checks"] = [
            {"task": r["task"], "seed": r["seed"], **check}
            for r in results
            for check in r["image_checks"]
        ]
    if "panel" in header:
        summary.update(strategy=strategy, panel=header["panel"])
    args.output.parent.mkdir(parents=True, exist_ok=True)
    trace.write_json(args.output, summary)


if __name__ == "__main__":
    main()
