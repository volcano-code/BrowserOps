"""Recheck recorded projections and replay R32 post-study operations in Chromium."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any, TypedDict

from browserops_agent import trace
from evals.miniwob import (
    audit28,
    audit30,
    audit32,
    held32,
    replay30,
    replay31,
    replay32,
    report,
    run,
    run29,
    run30,
    supp32,
    surface32,
)
from evals.miniwob import (
    panels32 as p,
)

check = replay31.check


def verify(row):
    cycle = supp32.Cycle(row["goal"])
    steps = row["steps"]
    check(len(steps) <= p.LIMIT, "limit")
    cursor = 0
    for i, s in enumerate(steps):
        page = s["page"]
        cmd = cycle.automatic(page)
        check(s["model_call"] is (not cmd), "unexpected model flag")
        if not cmd:
            req = cycle.state.prepare(row["goal"], page, s["projection"], p.LIMIT - i)
            if not req or s["request_sha256"] != replay30.sha([req.messages, req.response_schema]):
                raise ValueError("request mismatch")
            if "reply" not in s:
                check(
                    "command" not in s
                    and i == len(steps) - 1
                    and row["outcome"].startswith("gateway_"),
                    "unanswered decision",
                )
                break
            cmd = cycle.decide(s["reply"])
            if cmd is None:
                check(s["verify"] == "invalid_proposal" and "command" not in s, "invalid proposal")
                continue
            if not cmd:
                check(
                    "command" not in s and i == len(steps) - 1 and row["outcome"] == "model_stop",
                    "invalid stop",
                )
                break
            check([cycle.state.milestone] == s["plan"], "different milestone")
        cursor += 1
        check(cmd == s["command"] == row["frames"][cursor]["command"], "changed primitive")
        if cmd not in (supp32.WAIT, supp32.SETTLE):
            replay31.check_command(cmd, page, "fresh31")
        check(cycle.observe(cmd, s["after"], s["action_error"]) == s["verify"], "feedback")
        if i + 1 < len(steps):
            check(steps[i + 1]["page"] == s["after"], "incorrect after state")
    check(len(row["frames"]) == cursor + 1, "extra frame")


def read(directory):
    events: list[Any] = trace.verify_journal(directory / "events.jsonl")
    h = events[0]["payload"]
    panel, arm = h["panel"], h["strategy"]
    check(
        h["protocol_sha256"]
        == replay30.sha({k: v for k, v in h.items() if k != "protocol_sha256"}),
        "protocol",
    )
    check(
        h["files"] == supp32.sources()
        and h["model"] == p.LARGE
        and h["study"] == "post32"
        and h["html_sha256"] == run.HTML
        and h["limit"] == p.LIMIT,
        "changed runtime",
    )
    check(arm in held32.ARMS[panel] and h["cases"] == held32.CASES[panel], "wrong cases")
    check(events[-1]["payload"] == dict(episodes=len(h["cases"])), "episode count")
    rows = []
    for case, e in zip(h["cases"], events[1:-1], strict=True):
        r = e["payload"]
        ep = report.Episode.model_validate(r)
        check(
            report.Case.model_validate(r).model_dump() == case and e["event"] == "episode", "order"
        )
        check(
            (ep.outcome == "success") == ep.success
            and ep.reward == int(ep.raw_reward is not None and ep.raw_reward > 0),
            "reward",
        )
        check(r["initial_image_sha256"] == r["frames"][0]["image"], "initial")
        if arm == p.MAIN:
            replay31.validate(directory, r, "fresh31", arm)
            replay32.verify(r, arm)
        else:
            for frame in r["frames"]:
                audit28.check_image(directory, frame["image"])
            verify(r)
        rows.append(r)
    return h, rows, events[-1]["sha256"]


def replay(env, row, flatten):
    obs, _ = env.reset(seed=row["seed"])
    goal = obs["goal"]
    frame = run30.frame(obs, flatten)
    frames = [replay30.stamp(frame)]
    reward, raw, terminated, truncated = 0, None, False, False
    halt = "goal_changed" if row["goal"] != goal else ""
    for i, s in enumerate(row["steps"]):
        if halt or "command" not in s:
            continue
        if terminated or truncated:
            halt = f"early_end:{i}"
            break
        page = supp32.visible(obs, flatten)
        if page != s["page"] or frame["page"] != row["frames"][len(frames) - 1]["page"]:
            halt = f"screen_changed:{i}"
            break
        if s["model_call"] and s["projection"] != surface32.sense(obs, page, goal):
            halt = f"projection_changed:{i}"
            break
        cmd = s["command"]
        if cmd not in (supp32.WAIT, supp32.SETTLE):
            replay31.check_command(cmd, page, "fresh31")
        obs, reward, terminated, truncated, info = env.step(cmd)
        raw = info["task_info"].get("RAW_REWARD_GLOBAL")
        frame = run30.frame(obs, flatten)
        frames.append(replay30.stamp(frame, cmd, bool(obs["last_action_error"])))
    return replay31.compare(
        row,
        dict(
            goal=goal,
            task=row["task"],
            seed=row["seed"],
            halt=halt,
            frames=frames,
            host=None,
            actual=dict(
                reward=float(reward),
                raw_reward=raw,
                terminated=bool(terminated),
                truncated=bool(truncated),
            ),
        ),
    )


def execute(root, directory):
    path = directory / "replay.json"
    if path.exists():
        raise FileExistsError(path)
    h, rows, digest = read(directory)
    check(run.preflight() == h["chromium"], "browser")
    url = run.html_url(root)
    results = []
    for r in rows:
        env, flatten = run29.environment(url, r["task"])
        try:
            if h["strategy"] == p.MAIN:
                results.append(replay31.replay(env, r, flatten, "fresh31", p.MAIN))
            else:
                results.append(replay(env, r, flatten))
        finally:
            env.close()
    data = replay31.summary(h, digest, rows, results)
    trace.write_json(path, data)
    print(data["episodes"], data["matching_verdicts"])


def load(directory):
    h, rows, digest = read(directory)
    saved = json.loads((directory / "replay.json").read_text())
    check(saved == replay31.summary(h, digest, rows, saved["cases"]), "summary")
    return h, rows, saved["cases"]


class StudySummary(TypedDict):
    panels: dict[str, dict]
    additional: dict


def summary(root) -> tuple[StudySummary, list[dict]]:
    result = {}
    settings = None
    flat = []
    for panel, registration in held32.CASES.items():
        cases = [dict(**c, arms={}) for c in registration]
        arms = {}
        for arm in (p.MAIN, held32.SCREENS):
            reused = arm not in held32.ARMS[panel]
            h, rows, checks = (
                replay32.load(root / "14b/unseen" / arm)
                if reused
                else load(root / "post" / panel / arm)
            )
            check(
                h["strategy"] == arm and h["panel"] == ("unseen" if reused else panel),
                "wrong study",
            )
            sig = (h["digest"], h["ollama"], h["chromium"])
            if settings is None:
                settings = sig
            check(settings == sig, "different weights or browser")
            scores = []
            for c, row, proof in zip(cases, rows, checks, strict=True):
                check(
                    report.Case.model_validate(row).model_dump()
                    == {k: c[k] for k in ("task", "seed", "group")},
                    "different task",
                )
                steps = row["steps"]
                m = dict(
                    goal=row["goal"],
                    outcome=row["outcome"],
                    initial_image_sha256=row["initial_image_sha256"],
                    initial_page_sha256=hashlib.sha256(
                        row["frames"][0]["page"].encode()
                    ).hexdigest(),
                    full_credit=report.Episode.model_validate(row).full_credit,
                    calls=sum(s["model_call"] for s in steps),
                    actions=len(row["frames"]) - 1,
                    frames=len(row["frames"]),
                    verdict_match=proof["verdict_match"],
                    exact=not proof["differences"],
                    action_errors=sum(s.get("action_error", False) for s in steps),
                    gateway_errors=row["outcome"].startswith("gateway_"),
                )
                m["confirmed_wins"] = bool(m["full_credit"] and m["verdict_match"])
                c["arms"][arm] = m
                flat.append(
                    dict(panel=panel, arm=arm, task=c["task"], seed=c["seed"], reused=reused, **m)
                )
                scores.append(m)
            arms[arm] = audit32.aggregate(scores)
        result[panel] = dict(
            arms=arms, cases=cases, pair=audit30.paired(cases, p.MAIN, held32.SCREENS)
        )
    return StudySummary(
        panels=result,
        additional=audit32.aggregate(
            [
                {k: v for k, v in entry.items() if k not in ("seed", "reused")}
                for entry in flat
                if not entry["reused"]
            ]
        ),
    ), flat


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("directory", type=Path)
    cli.add_argument("--root", type=Path)
    args = cli.parse_args()
    if args.root:
        execute(args.root, args.directory)
    else:
        output = args.directory / "post.json"
        csv = args.directory / "补测逐题.csv"
        if output.exists() or csv.exists():
            cli.error("refusing to replace previous results")
        data, rows = summary(args.directory)
        trace.write_json(output, data)
        audit32.export(csv, rows)
        print(data["additional"])
