"""Replay only recorded R31 dispatches in a clean offline browser, without inference.

Stop before a dispatch when the observed page has changed. Record pixel drift
separately: it affects exact agreement but does not invalidate a text action.
Run each study arm in its own process to isolate BrowserGym and direct Playwright.
"""

from __future__ import annotations

import argparse
import ast
import multiprocessing
import re
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

from browserops_agent import gateway, trace
from evals.miniwob import (
    audit28,
    audit29,
    panels31,
    planner26,
    replay30,
    report,
    run,
    run30,
    run31,
    screen31,
    tools31,
    vision28,
)
from evals.miniwob.replay30 import OUTCOME, check, expected_frames, stamp

SITES = ("mall31", "transfer31")
SINGLE = ("click", "hover", "focus", "dblclick")
DOUBLE = ("fill", "select_option", "press", "drag_and_drop")
PIXELS = {"mouse_click": 2, "mouse_drag_and_drop": 4, "scroll_at": 4}


def literal(node: ast.expr) -> Any:
    if isinstance(node, ast.Constant) and type(node.value) in (str, int):
        return node.value
    if (
        isinstance(node, ast.UnaryOp)
        and isinstance(node.op, ast.USub)
        and isinstance(node.operand, ast.Constant)
        and type(node.operand.value) is int
    ):
        return -node.operand.value
    raise ValueError("expected a literal argument")


def check_command(command: str, page: str, panel: str) -> None:
    """Validate one canonical primitive before the BrowserGym action parser."""
    check(type(command) is str and 0 < len(command) <= 1800, "command length")
    try:
        call = ast.parse(command, mode="eval").body
    except (SyntaxError, RecursionError) as exc:
        raise ValueError("invalid command") from exc
    if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Name) or call.keywords:
        raise ValueError("expected a simple command")
    name = call.func.id
    args = [literal(node) for node in call.args]
    check(command == f"{name}({', '.join(map(repr, args))})", "noncanonical command")
    if name in PIXELS:
        check(panel not in SITES and len(args) == PIXELS[name], "unexpected pixel command")
        for i, v in enumerate(args):
            offset = name == "scroll_at" and i >= 2
            check(type(v) is int and (-16000 <= v <= 16000 if offset else 0 <= v < 4096), "pixel")
        return
    check(name in SINGLE + DOUBLE and len(args) == (1 if name in SINGLE else 2), "unknown command")
    check(all(type(s) is str and s.isprintable() for s in args), "invalid arguments")
    controls = planner26.controls(page)
    for key in args if name == "drag_and_drop" else args[:1]:
        check(re.fullmatch("[0-9]{1,8}", key) and key in controls, "target not on screen")
    if name in DOUBLE:
        max_len = 1600 if (panel, name, args[0]) == ("mall31", "fill", "41") else 160
        check(len(args[1]) <= max_len, "argument too long")
        if name == "press":
            check(args[1] in tools31.KEYS, "unsupported key")


def validate(directory: Path, row: dict, panel: str, strategy: str) -> None:
    frames, steps = row["frames"], row["steps"]
    limit = panels31.limit("fresh31" if panel in screen31.ARMS else panel)
    check(len(steps) <= limit and 1 <= len(frames) <= len(steps) + 1, "budget")
    check(
        frames[0]["image"] == row["initial_image_sha256"] and frames[0]["command"] is None,
        "wrong initial frame",
    )
    for frame in frames:
        check(isinstance(frame["page"], str), "missing frame text")
        audit28.check_image(directory, frame["image"])
    cursor = 0
    for index, step in enumerate(steps):
        check(step["model_call"] is True, "expected model decision")
        if strategy == panels31.CONTROL:
            check(step["page"] == frames[cursor]["page"], "inconsistent page")
            replay30.response(step, step["options"])
        if "image_sha256" in step:
            check(step["raw_image_sha256"] == frames[cursor]["image"], "wrong visual frame")
            audit28.check_image(directory, step["image_sha256"])
        if "reply" not in step:
            check(
                row["outcome"].startswith("gateway_")
                and index == len(steps) - 1
                and "command" not in step,
                "missing reply",
            )
        if "command" not in step:
            check("action_error" not in step, "error without action")
            continue
        check(step.get("verify") != "invalid_proposal", "rejected command dispatched")
        check(type(step["action_error"]) is bool, "missing action error flag")
        check_command(step["command"], step["page"], panel)
        cursor += 1
        check(cursor < len(frames) and frames[cursor]["command"] == step["command"], "dispatch")
    check(cursor + 1 == len(frames), "extra frames")


def read(directory: Path) -> tuple[dict, str, list[dict]]:
    _, episodes, digest = report.read(directory)
    events: list[Any] = trace.verify_journal(directory / "events.jsonl")
    header = events[0]["payload"]
    panel, strategy = header["panel"], header["strategy"]
    check(digest == events[-1]["sha256"], "journal changed")
    check(header["study"] == "R31" and strategy in panels31.STRATEGIES.get(panel, ()), "study")
    check(header["files"] == run31.sources(panel, strategy), "unexpected source")
    check(header["cases"] == panels31.cases(panel), "unexpected cases")
    check(header["limit"] == panels31.limit(panel) and header["workers"] == 1, "runner")
    check(header["commit"] == run.COMMIT and header["html_sha256"] == run.HTML, "benchmark")
    check(header["model"] == run30.MODEL and header["vision_model"] == vision28.MODEL, "model")
    check(header["vision_limit"] == vision28.MAX_FRAMES, "vision limit")
    audit29.sha(header["digest"])
    audit29.sha(header["vision_digest"])
    rows = [e["payload"] for e in events[1:-1]]
    for row, ep in zip(rows, episodes, strict=True):
        check(("host" in row) == (panel in SITES), "host presence")
        if panel in SITES:
            check(row["host"]["success"] is ep.full_credit, "host verdict")
        validate(directory, row, panel, strategy)
    return header, digest, rows


def compare(row: dict, result: dict) -> dict:
    check((row["task"], row["seed"]) == (result["task"], result["seed"]), "wrong case")
    diffs = []
    if row["goal"] != result["goal"]:
        diffs.append("goal")
    if row.get("host") != result["host"]:
        diffs.append("host")
    expected = expected_frames(row)
    actual = result["frames"]
    check(1 <= len(actual) <= len(expected), "invalid frame count")
    if len(expected) != len(actual):
        diffs.append("frame_count")
    for i, (a, b) in enumerate(zip(expected, actual, strict=False)):
        check(a["command"] == b["command"], "unexpected replay dispatch")
        audit29.sha(b["image"])
        audit29.sha(b["text_sha256"])
        check(type(b["action_error"]) is bool, "missing replay error flag")
        for key in ("text_sha256", "image", "action_error"):
            if a[key] != b[key]:
                diffs.append(f"{key}:{i}")
    if result["halt"]:
        diffs.append(result["halt"])
    outcome = {key: row[key] for key in OUTCOME}
    diffs += [key for key, value in outcome.items() if result["actual"][key] != value]
    verdict = (
        row["goal"] == result["goal"]
        and row.get("host") == result["host"]
        and len(expected) == len(actual)
        and not result["halt"]
        and outcome == result["actual"]
    )
    return {**result, "expected": outcome, "verdict_match": verdict, "differences": diffs}


def replay(env: Any, row: dict, flatten: Any, panel: str, strategy: str) -> dict:
    obs, _ = env.reset(seed=row["seed"])
    goal = obs["goal"]
    frame = run30.frame(obs, flatten)
    frames = [stamp(frame)]
    reward, raw, terminated, truncated = 0, None, False, False
    halt = "wrong_goal" if row["goal"] != goal else ""
    for step in row["steps"]:
        if halt:
            break
        if "command" not in step:
            continue
        cursor = len(frames) - 1
        if terminated or truncated:
            halt = f"early_terminal:{cursor}"
            break
        page = frame["page"]
        visible = page if strategy == panels31.CONTROL else tools31.visible_page(page, obs)
        if page != row["frames"][cursor]["page"] or visible != step["page"]:
            halt = f"page_changed:{cursor}"
            break
        command = step["command"]
        check_command(command, visible, panel)
        check(command == row["frames"][cursor + 1]["command"], "dispatch mismatch")
        obs, reward, terminated, truncated, info = env.step(command)
        raw = info["task_info"].get("RAW_REWARD_GLOBAL")
        frame = run30.frame(obs, flatten)
        frames.append(stamp(frame, command, bool(obs["last_action_error"])))
    return compare(
        row,
        dict(
            task=row["task"],
            seed=row["seed"],
            goal=goal,
            frames=frames,
            halt=halt,
            host=env.audit() if panel in SITES else None,
            actual=dict(
                reward=float(reward),
                raw_reward=raw,
                terminated=bool(terminated),
                truncated=bool(truncated),
            ),
        ),
    )


def job(args: tuple) -> dict:
    url, panel, strategy, row = args
    env, flatten = run31.environment(url, panel, row["task"])
    try:
        return replay(env, row, flatten, panel, strategy)
    finally:
        env.close()


def summary(header: dict, digest: str, rows: list[dict], cases: list[dict]) -> dict:
    checked = [compare(r, c) for r, c in zip(rows, cases, strict=True)]
    check(cases == checked, "inconsistent replay case counters")
    return {
        **{k: header[k] for k in ("model", "panel", "strategy", "protocol_sha256", "chromium")},
        "journal_sha256": digest,
        "episodes": len(cases),
        "cases": cases,
        "exact_matches": sum(not c["differences"] for c in cases),
        "matching_verdicts": sum(c["verdict_match"] for c in cases),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--workers", type=int, choices=range(1, 5), default=2)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("output exists")
    header, digest, rows = read(args.directory)
    url = run.html_url(args.root)
    with gateway.without_model_api_key():
        spec = run30.protocol(
            "fresh30",
            "agent30",
            header,
            dict(
                model=header["vision_model"],
                digest=header["vision_digest"],
                ollama=header["vision_ollama"],
            ),
        )
        for key in ("chromium", "python", "packages"):
            check(spec[key] == header[key], f"changed {key}")
        jobs = [(url, header["panel"], header["strategy"], row) for row in rows]
        if args.workers == 1:
            cases = list(map(job, jobs))
        else:
            context = multiprocessing.get_context("spawn")
            with ProcessPoolExecutor(args.workers, mp_context=context) as pool:
                cases = list(pool.map(job, jobs))
    check(read(args.directory)[1] == digest, "journal changed during replay")
    data = summary(header, digest, rows, cases)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    trace.write_json(args.output, data)
    print({key: data[key] for key in ("episodes", "exact_matches", "matching_verdicts")})


if __name__ == "__main__":
    main()
