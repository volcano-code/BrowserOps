"""Isolated recovery study. Budget, held-out seeds and post-study arms are fixed."""

from __future__ import annotations

import argparse
import asyncio
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from browserops_agent import gateway, trace
from evals.miniwob import (
    held32,
    planner26,
    replay30,
    replay31,
    report,
    run,
    run29,
    run30,
    run32,
    strategy32,
    surface32,
    tools31,
)
from evals.miniwob import (
    panels32 as p,
)

WAIT = "noop(350)"
SETTLE = "noop(650)"
check = replay31.check


def sources():
    return {
        **run32.sources("unseen", p.MAIN),
        **run29.hashes("surface32.py", "anchors32.py", "supp32.py", "held32.py"),
    }


class Cycle:
    """The model authorizes a conditional click once. Polls still consume actions."""

    def __init__(self, goal):
        self.goal = goal
        self.state = surface32.Surface()
        self.pending = ""
        self.settle = False
        self.errors = 0

    def automatic(self, page):
        if self.settle:
            self.settle = False
            return SETTLE
        if self.pending:
            if not surface32.meets(self.goal, page):
                return WAIT
            cmd = self.pending
            self.pending = ""
            replay31.check_command(cmd, page, "fresh31")
            return cmd
        return ""

    def decide(self, reply):
        try:
            cmd = self.state.decide(reply)
        except ValueError:
            self.state.last = "Invalid option or value. Choose a new one."
            self.errors += 1
            return None
        self.errors = 0
        if cmd.startswith("click(") and surface32.comparison(self.goal):
            self.pending = cmd
            return WAIT
        return cmd

    def observe(self, cmd, after, error):
        if cmd in (WAIT, SETTLE):
            return "refresh"
        if cmd.startswith("mouse_click("):
            self.settle = True
        return self.state.observe(cmd, after, error)


def visible(obs, flatten):
    return tools31.visible_page(planner26.observe(obs, flatten)[0], obs)


def interact(env, seed, flatten):
    started = time.monotonic()
    client = strategy32.create_client(p.LARGE)
    obs, _ = env.reset(seed=seed)
    goal = obs["goal"]
    cycle = Cycle(goal)
    steps: list[dict] = []
    reward, raw, terminated, truncated = 0, None, False, False
    outcome = "step_limit"
    with ThreadPoolExecutor(max_workers=1) as pool:
        for i in range(p.LIMIT):
            page = visible(obs, flatten)
            cmd = cycle.automatic(page)
            entry: dict = dict(page=page, model_call=not cmd, input_tokens=0, output_tokens=0)
            if not cmd:
                projection = surface32.sense(obs, page, goal)
                req = cycle.state.prepare(goal, page, projection, p.LIMIT - i)
                if req is None:
                    outcome = "no_actions"
                    break
                entry.update(
                    projection=projection,
                    request_sha256=replay30.sha([req.messages, req.response_schema]),
                )
                steps.append(entry)
                try:
                    reply = pool.submit(asyncio.run, client.complete(req)).result()
                except gateway.GatewayError as exc:
                    outcome = "gateway_" + exc.code
                    break
                entry.update(
                    reply=reply.content,
                    input_tokens=reply.usage.input_tokens,
                    output_tokens=reply.usage.output_tokens,
                )
                cmd = cycle.decide(reply.content)
                if cmd is None:
                    entry.update(verify="invalid_proposal")
                    if cycle.errors >= 3:
                        outcome = "guard_stop"
                        break
                    continue
                if not cmd:
                    outcome = "model_stop"
                    break
                entry.update(plan=[cycle.state.milestone])
            else:
                steps.append(entry)
            obs, reward, terminated, truncated, info = env.step(cmd)
            raw = info["task_info"].get("RAW_REWARD_GLOBAL")
            after = visible(obs, flatten)
            error = bool(obs["last_action_error"])
            entry.update(
                command=cmd,
                after=after,
                action_error=error,
                verify=cycle.observe(cmd, after, error),
            )
            if terminated or truncated:
                outcome = "truncated" if truncated else "success" if reward == 1 else "rejected"
                break
    return dict(
        goal=goal,
        steps=steps,
        outcome=outcome,
        reward=float(reward),
        raw_reward=raw,
        terminated=bool(terminated),
        truncated=bool(truncated),
        elapsed_s=round(time.monotonic() - started, 4),
    )


def episode(url, folder, arm, case):
    if arm == p.MAIN:
        return run32.episode(url, folder, "unseen", p.MAIN, case, p.LARGE)
    env, flatten = run29.environment(url, case["task"])
    try:
        capture = run30.Capture(env, flatten, folder)
        result = interact(capture, case["seed"], flatten)
        row = dict(
            **case, **result, frames=capture.frames, initial_image_sha256=capture.frames[0]["image"]
        )
        report.Episode.model_validate(row)
        return row
    finally:
        env.close()


def execute(directory, root, panel, arm):
    if arm not in held32.ARMS[panel] or directory.exists():
        raise ValueError("unregistered or existing variant")
    url = run.html_url(root)
    info = run.local_model(p.LARGE)
    spec: dict = dict(
        study="post32",
        panel=panel,
        strategy=arm,
        cases=held32.CASES[panel],
        files=sources(),
        chromium=run.preflight(),
        limit=p.LIMIT,
        html_sha256=run.HTML,
        **info,
    )
    journal = trace.RunJournal(directory)
    journal.append("run_started", {**spec, "protocol_sha256": replay30.sha(spec)})
    for case in held32.CASES[panel]:
        row: dict = episode(url, directory, arm, case)
        journal.append("episode", row)
        print(case["task"], case["seed"], row["outcome"], len(row["steps"]), flush=True)
    check(
        info == run.local_model(p.LARGE)
        and sources() == spec["files"]
        and run.html_url(root) == url,
        "runtime changed",
    )
    journal.append("run_finished", dict(episodes=len(spec["cases"])))
    trace.verify_journal(directory / "events.jsonl")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--panel", choices=held32.ARMS, required=True)
    parser.add_argument("--arm", required=True)
    args = parser.parse_args()
    with gateway.without_model_api_key(), patch.object(run, "BASE", run32.address(p.LARGE)):
        execute(args.directory, args.root, args.panel, args.arm)
