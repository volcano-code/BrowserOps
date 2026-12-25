"""One isolated UI trial with a caller-owned model, journal and accounting."""

from __future__ import annotations

import json
import time
from pathlib import Path

from browserops_agent import trace
from evals.miniwob import (
    audit28,
    checkpost32,
    panels32,
    replay30,
    replay31,
    report,
    run,
    run29,
    run30,
    supp32,
    surface32,
    surface33,
)

check = replay31.check
LIMIT = panels32.LIMIT
ARMS = ("grounded32", "surface33")


def _cycle(goal, arm):
    check(arm in ARMS, "unknown UI policy")
    cycle = supp32.Cycle(goal)
    if arm == "surface33":
        cycle.state = surface33.Surface()
    return cycle


def _decision(cycle, page, project, remaining, at, ask):
    """Reproduce the model input and command from one visible snapshot."""
    cmd = cycle.automatic(page)
    item: dict = dict(page=page, model_call=not cmd, input_tokens=0, output_tokens=0)
    if not cmd:
        projection = project()
        req = cycle.state.prepare(cycle.goal, page, projection, remaining)
        item.update(projection=projection)
        if req is None:
            return item, "", "no_actions"
        digest = replay30.sha([req.messages, req.response_schema])
        answer = ask(req, "ui", at, "")
        check(isinstance(answer, dict), "expected structured model response")
        item.update(
            reply=trace.canonical_json(answer),
            request_sha256=digest,
            input_tokens=None,
            output_tokens=None,
        )
        cmd = cycle.decide(item["reply"])
        if cmd is None:
            item.update(verify="invalid_proposal")
            return item, "", "guard_stop" if cycle.errors >= 3 else ""
        if not cmd:
            return item, "", "model_stop"
        item.update(plan=[cycle.state.milestone])
    if cmd not in (supp32.WAIT, supp32.SETTLE):
        replay31.check_command(cmd, page, "fresh31")
    return item, cmd, ""


def _finish(item, cycle, cmd, after, error):
    item.update(
        command=cmd, after=after, action_error=error, verify=cycle.observe(cmd, after, error)
    )


def _end(reward, terminated, truncated):
    if truncated:
        return "truncated"
    if terminated:
        return "success" if reward == 1 else "rejected"
    return ""


def execute(folder: Path, root: Path, case: dict, arm: str, ask) -> dict:
    check(arm in ARMS, "unknown UI policy")
    env, flatten = run29.environment(run.html_url(root), case["task"])
    try:
        started = time.monotonic()
        cap = run30.Capture(env, flatten, folder)
        obs, _ = cap.reset(seed=case["seed"])
        cycle = _cycle(obs["goal"], arm)
        reward, raw, terminated, truncated = 0, None, False, False
        steps: list[dict] = []
        page = supp32.visible(obs, flatten)
        cap.frames[-1]["visible"] = page
        for i in range(LIMIT):
            item, cmd, outcome = _decision(
                cycle,
                page,
                lambda obs=obs, page=page: surface32.sense(obs, page, cycle.goal),
                LIMIT - i,
                len(cap.frames) - 1,
                ask,
            )
            if outcome == "no_actions":
                cap.frames[-1]["terminal_projection"] = item["projection"]
                break
            steps.append(item)
            if outcome:
                break
            if not cmd:
                continue
            obs, reward, terminated, truncated, info = cap.step(cmd)
            raw = info["task_info"].get("RAW_REWARD_GLOBAL")
            page = supp32.visible(obs, flatten)
            cap.frames[-1]["visible"] = page
            _finish(item, cycle, cmd, page, bool(obs["last_action_error"]))
            outcome = _end(reward, terminated, truncated)
            if outcome:
                break
        else:
            outcome = "step_limit"
        row = dict(
            **case,
            goal=cycle.goal,
            steps=steps,
            frames=cap.frames,
            initial_image_sha256=cap.frames[0]["image"],
            outcome=outcome,
            reward=float(reward),
            raw_reward=raw,
            terminated=bool(terminated),
            truncated=bool(truncated),
            elapsed_s=round(time.monotonic() - started, 4),
        )
        report.Episode.model_validate(row)
        return row
    finally:
        env.close()


def _verify(row, arm, ask=None):
    ep = report.Episode.model_validate(row)
    cycle = _cycle(ep.goal, arm)
    steps = row["steps"]
    frames = row["frames"]
    check(len(steps) <= LIMIT and 1 <= len(frames) <= len(steps) + 1, "budget")
    check(
        frames[0]["image"] == row["initial_image_sha256"] and frames[0]["command"] is None,
        "initial frame",
    )
    check(ep.reward == int(ep.raw_reward is not None and ep.raw_reward > 0), "reward")
    at = 0
    halt = ""
    for i, s in enumerate(steps):
        check(not halt, "steps after termination")

        def recorded(*args, s=s):
            check("reply" in s, "missing response")
            return json.loads(s["reply"])

        item, cmd, halt = _decision(
            cycle,
            frames[at]["visible"],
            lambda s=s: s.get("projection"),
            LIMIT - i,
            at,
            ask if ask is not None else recorded,
        )
        if cmd:
            at += 1
            check(at < len(frames) and cmd == frames[at]["command"], "changed action")
            check(type(s["action_error"]) is bool, "invalid error flag")
            _finish(item, cycle, cmd, frames[at]["visible"], s["action_error"])
        check(trace.canonical_json(item) == trace.canonical_json(s), "step mismatch")
    check(at + 1 == len(frames), "unbound frames")
    end = _end(ep.reward, ep.terminated, ep.truncated)
    if end:
        check(not halt and steps and "command" in steps[-1], "unbound termination")
        halt = end
    if not halt and len(steps) < LIMIT:
        check("terminal_projection" in frames[-1], "incomplete study")
        check(not cycle.automatic(frames[-1]["visible"]), "unexecuted automatic action")
        req = cycle.state.prepare(
            ep.goal, frames[-1]["visible"], frames[-1]["terminal_projection"], LIMIT - len(steps)
        )
        check(req is None, "available options at stop")
        halt = "no_actions"
    check(ep.outcome == (halt or "step_limit"), "outcome mismatch")


def verify(folder: Path, row: dict, arm: str, ask=None) -> None:
    """Optionally read decisions from a separate transcript checker."""
    for frame in row["frames"]:
        audit28.check_image(folder, frame["image"])
    _verify(row, arm, ask)


def replay(root: Path, row: dict, arm: str) -> dict:
    _verify(row, arm)
    env, flatten = run29.environment(run.html_url(root), row["task"])
    try:
        return checkpost32.replay(env, row, flatten)
    finally:
        env.close()
