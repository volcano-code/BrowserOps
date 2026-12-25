"""Independent R30 replay. Rebind each proposal before any browser dispatch.

The journal contains the policy input and screenshots even if there was no
action. Verification of a saved replay does not require a driver or a model.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import multiprocessing
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

from browserops_agent import gateway, trace
from evals.miniwob import (
    actions29,
    agent30,
    audit28,
    audit29,
    panels30,
    planner26,
    planner27,
    planner28,
    replay29,
    report,
    run,
    run30,
    vision28,
    vision29,
)

OLD = "grounded29"
OUTCOME = ("reward", "raw_reward", "terminated", "truncated")


def check(ok: object, error: str) -> None:
    if not ok:
        raise ValueError(error)


def sha(data: object) -> str:
    return hashlib.sha256(trace.canonical_json(data).encode()).hexdigest()


def response(step: dict, options: dict) -> list[str]:
    if "reply" not in step:
        check("command" not in step, "missing reply")
        return []
    try:
        commands = agent30.commands(step["reply"], options)
    except ValueError:
        if step.get("verify") == "invalid_proposal" and "command" not in step:
            return []
        raise
    check(step.get("verify") != "invalid_proposal", "valid proposal marked invalid")
    if step.get("verify") == "repeated":
        check(len(commands) == 1 and "command" not in step, "invalid repetition")
        return []
    check(len(commands) <= 1, "unsupported multi-action decision")
    check(commands == ([step["command"]] if "command" in step else []), "unbound command")
    return commands


def validate(directory: Path, row: dict, strategy: str) -> None:
    frames, steps = row["frames"], row["steps"]
    check(len(steps) <= panels30.LIMIT and 1 <= len(frames) <= panels30.LIMIT + 1, "budget")
    check(
        frames[0]["image"] == row["initial_image_sha256"] and frames[0]["command"] is None,
        "initial",
    )
    for frame in frames:
        check(isinstance(frame["page"], str), "missing frame text")
        audit28.check_image(directory, frame["image"])
    if strategy == OLD:
        replay29.checked_steps(row, OLD)
    i = images = 0
    for j, s in enumerate(steps):
        check(frames[i]["page"] == s["page"], "step and frame disagree")
        check(type(s["model_call"]) is bool, "invalid call flag")
        if strategy != OLD:
            check(s["model_call"] and s["options"], "missing option set")
            if strategy == "stateless30":
                check(s["memory"] == {}, "unexpected memory")
            if "reply" not in s:
                check(
                    row["outcome"].startswith("gateway_") and j == len(steps) - 1, "missing reply"
                )
            response(s, s["options"])
            if "command" in s:
                check(s["plan_index"] == 0, "unexpected suffix")
        if "image_sha256" in s:
            check(s["model_call"] and s["raw_image_sha256"] == frames[i]["image"], "raw frame")
            audit28.check_image(directory, s["image_sha256"])
            images += 1
            if not s.get("vision_error"):
                hint = vision29.ground(
                    row["goal"], s["page"], s["visual_geometry"], s["vision_reply"]
                )
                check(hint == s["visual_hint"], "unbound visual reply")
        else:
            check(
                not any(
                    k in s
                    for k in (
                        "raw_image_sha256",
                        "vision_reply",
                        "vision_error",
                        "visual_geometry",
                        "visual_hint",
                    )
                ),
                "missing visual input",
            )
        if "command" in s:
            i += 1
            check(type(s["action_error"]) is bool, "missing error flag")
            check(
                i < len(frames) and frames[i]["command"] == s["command"], "missing dispatch frame"
            )
    check(i + 1 == len(frames) and images <= vision28.MAX_FRAMES, "unexpected evidence count")


def same_sources(recorded: dict, current: dict) -> bool:
    """Validate the exact original checkpoint after adding type information only.

    The benchmark snapshot is also distributed separately. No changed logic,
    whitespace, or other files are accepted through this compatibility path.
    """
    if recorded == current:
        return True
    if recorded.keys() != current.keys():
        return False
    edits = {
        "run30.py": (
            "bc2d7484d41e162c52e99249104fd60ac29bb91150f05e462936d46b9dfb070f",
            [
                (b"task: str) -> tuple:", b"task: str):"),
                (b"strategy, info, visual) -> dict:", b"strategy, info, visual):"),
            ],
        ),
        "geometry30.py": (
            "e83bbbfb741fff5bb43c15be81186db56c2f5aba6abe5b492460acf116bb7909",
            [
                (b"from typing import Any, cast", b"from typing import Any"),
                (b"rgb = cast(tuple[int, int, int], pixels[x, y])", b"rgb = pixels[x, y]"),
            ],
        ),
    }
    for name in current:
        if recorded[name] == current[name]:
            continue
        if name not in edits or recorded[name] != edits[name][0]:
            return False
        code = Path(run30.__file__).with_name(name).read_bytes()
        if hashlib.sha256(code).hexdigest() != current[name]:
            return False
        for typed, original in edits[name][1]:
            if code.count(typed) != 1:
                return False
            code = code.replace(typed, original)
        if hashlib.sha256(code).hexdigest() != recorded[name]:
            return False
    return True


def read(directory: Path) -> tuple[dict, str, list[dict]]:
    _, _, digest = report.read(directory)
    events: list[Any] = trace.verify_journal(directory / "events.jsonl")
    header = events[0]["payload"]
    panel, strategy = header["panel"], header["strategy"]
    check(digest == events[-1]["sha256"], "journal changed")
    check(strategy in panels30.ARMS.get(panel, ()), "unknown strategy")
    check(
        same_sources(header["files"], run30.sources(panel, strategy))
        and header["cases"] == panels30.cases(panel),
        "unexpected source or task",
    )
    check(
        header["commit"] == run.COMMIT and header["html_sha256"] == run.HTML, "unexpected benchmark"
    )
    check(
        header["vision_model"] == vision28.MODEL and header["vision_limit"] == vision28.MAX_FRAMES,
        "unexpected vision model",
    )
    check(header["limit"] == panels30.LIMIT and header["workers"] == 1, "unexpected runner")
    audit29.sha(header["digest"])
    audit29.sha(header["vision_digest"])
    rows = [e["payload"] for e in events[1:-1]]
    for row in rows:
        check(("host" in row) == (panel == "cross30"), "cross-site assertions")
        validate(directory, row, strategy)
    return header, digest, rows


def stamp(frame: dict, cmd: str | None = None, error: bool = False) -> dict:
    return dict(
        text_sha256=sha(frame["page"]), image=frame["image"], command=cmd, action_error=error
    )


def expected_frames(row: dict) -> list[dict]:
    steps = [s for s in row["steps"] if "command" in s]
    return [stamp(row["frames"][0])] + [
        stamp(f, s["command"], s["action_error"])
        for f, s in zip(row["frames"][1:], steps, strict=True)
    ]


def expected_vision(row: dict) -> list[dict]:
    return [
        dict(
            step=i,
            raw=s["raw_image_sha256"],
            image=s["image_sha256"],
            geometry_sha256=sha(s["visual_geometry"]),
        )
        for i, s in enumerate(row["steps"], 1)
        if "image_sha256" in s
    ]


def compare(row: dict, result: dict) -> dict:
    check((row["task"], row["seed"]) == (result["task"], result["seed"]), "different replay case")
    diffs = []
    if row["goal"] != result["goal"]:
        diffs.append("goal")
    if row.get("host") != result["host"]:
        diffs.append("host")
    for key, expected in (("frames", expected_frames(row)), ("vision", expected_vision(row))):
        actual = result[key]
        if len(expected) != len(actual):
            diffs.append(key + "_count")
        for i, (a, b) in enumerate(zip(expected, actual, strict=False)):
            if a != b:
                diffs.append(f"{key}:{i}")
    outcome = {k: row[k] for k in OUTCOME}
    if result["halt"]:
        diffs.append(result["halt"])
    for k in OUTCOME:
        if outcome[k] != result["actual"][k]:
            diffs.append(k)
    verdict_match = (
        outcome == result["actual"] and row["goal"] == result["goal"] and not result["halt"]
    )
    return {**result, "expected": outcome, "verdict_match": verdict_match, "differences": diffs}


def replay(
    env: Any, row: dict, flatten: Any, strategy: str, *, state: agent30.State | None = None
) -> dict:
    legacy = strategy == OLD
    bound = replay29.checked_steps(row, OLD) if legacy else []
    if state is None:
        state = agent30.State(agent30.Ledger(strategy == "agent30"))
    obs, _ = env.reset(seed=row["seed"])
    goal = obs["goal"]
    memory = planner28.Memory(True)
    actual_frame = run30.frame(obs, flatten)
    facts = planner27.infer(goal, actual_frame["page"])
    frames = [stamp(actual_frame)]
    expected = expected_frames(row)
    inputs = expected_vision(row)
    visions: list[dict] = []
    raw = None
    reward = 0
    terminated = truncated = False
    halt = "wrong_goal" if goal != row["goal"] else ""
    for i, s in enumerate(row["steps"]):
        if halt:
            break
        if terminated or truncated:
            halt = f"early_terminal:{i}"
            break
        if frames[-1] != expected[len(frames) - 1]:
            halt = f"frame_changed:{i}"
            break
        page, ids = planner26.observe(obs, flatten)
        if page != s["page"]:
            halt = f"page_changed:{i}"
            break
        digest = actual_frame["image"]
        if "image_sha256" in s:
            png, geometry = vision29.frame(obs, ids, page)
            record = dict(
                step=i + 1, raw=digest, image=replay29.digest(png), geometry_sha256=sha(geometry)
            )
            visions.append(record)
            if record != inputs[len(visions) - 1]:
                halt = f"visual_changed:{i}"
                break
        kind = ""
        if legacy:
            live = planner27.snapshot(page)
            memory.bind(goal, live, facts)
            planner28.requirements(goal, live, facts)
            points = actions29.locations(obs, page, goal, True)
            if points != s["points"]:
                halt = f"regions_changed:{i}"
                break
            checked = bound[i]
            if checked is None:
                continue
            action = actions29.Plan.model_validate_json(s["reply"]).plan[s["plan_index"]]
            try:
                cmd = action.command(page, actions29.domain(page, goal, points, facts), points)
            except ValueError:
                halt = f"domain_changed:{i}"
                break
            if action.target not in ids or checked != (cmd, action.target):
                halt = f"invalid_target:{i}"
                break
        else:
            options = state.choices(obs, page, goal, digest, panels30.LIMIT - i)
            if (
                options != s["options"]
                or state.memory.read() != s["memory"]
                or state.feedback != s["feedback"]
            ):
                halt = f"choices_changed:{i}"
                break
            proposed = response(s, options)
            if not proposed:
                if s.get("verify") == "invalid_proposal":
                    state.feedback = (
                        "Check the current field label, provide its exact value from evidence."
                    )
                continue
            cmd = proposed[0]
            choice = agent30.Decision.model_validate_json(s["reply"]).choice
            kind = options[choice]["evidence"].get("kind", "")
            if (digest, cmd) in state.attempted:
                halt = f"duplicate:{i}"
                break
            state.attempted.add((digest, cmd))
        if cmd != s["command"] or cmd != row["frames"][len(frames)]["command"]:
            halt = f"binding_changed:{i}"
            break
        obs, reward, terminated, truncated, info = env.step(cmd)
        raw = info["task_info"].get("RAW_REWARD_GLOBAL")
        error = bool(obs["last_action_error"])
        actual_frame = run30.frame(obs, flatten)
        frames.append(stamp(actual_frame, cmd, error))
        if legacy and not (terminated or truncated):
            after = actual_frame["page"]
            if planner28.layout_changed(
                planner27.snapshot(page), planner27.snapshot(after), page, after
            ):
                basic = actions29.Plan.model_validate_json(s["reply"]).plan[s["plan_index"]].basic()
                if basic and not error:
                    memory.depart(goal, page, basic, after)
                facts = planner27.infer(goal, after)
        if not legacy:
            state.feedback = (
                "action failed"
                if error
                else "changed"
                if page != actual_frame["page"] or digest != actual_frame["image"]
                else "unchanged"
            )
        if not legacy and not error:
            if kind in {"center", "midpoint", "contain", "grid"}:
                state.visual_actions.append(kind)
            state.executed.append(cmd)
    if not halt and not legacy and row["outcome"] == "no_actions":
        if state.choices(
            obs,
            actual_frame["page"],
            goal,
            actual_frame["image"],
            panels30.LIMIT - len(row["steps"]),
        ):
            halt = "unexpected_choices"
    return compare(
        row,
        dict(
            task=row["task"],
            seed=row["seed"],
            goal=goal,
            frames=frames,
            vision=visions,
            host=env.audit() if "host" in row else None,
            halt=halt,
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
    env, flatten = run30.environment(url, panel, row["task"])
    try:
        return replay(env, row, flatten, strategy)
    finally:
        env.close()


def summary(header: dict, digest: str, rows: list[dict], cases: list[dict]) -> dict:
    checked = [compare(r, c) for r, c in zip(rows, cases, strict=True)]
    check(cases == checked, "inconsistent case counters")
    mismatches = [c for c in cases if c["differences"]]
    return {
        **{k: header[k] for k in ("model", "panel", "strategy", "protocol_sha256", "chromium")},
        "journal_sha256": digest,
        "episodes": len(cases),
        "cases": cases,
        "mismatches": mismatches,
        "exact_matches": len(cases) - len(mismatches),
        "matching_verdicts": sum(c["verdict_match"] for c in cases),
    }


def verify(directory: Path) -> dict:
    header, digest, rows = read(directory)
    result = json.loads((directory / "replay.json").read_text(encoding="utf-8"))
    expected = summary(header, digest, rows, result["cases"])
    check(
        trace.canonical_json(expected) == trace.canonical_json(result),
        "inconsistent replay summary",
    )
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--workers", type=int, choices=range(1, 5), default=3)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("output exists")
    header, digest, rows = read(args.directory)
    url = run.html_url(args.root)
    spec: dict = run30.protocol(
        header["panel"],
        header["strategy"],
        header,
        dict(
            model=header["vision_model"],
            digest=header["vision_digest"],
            ollama=header["vision_ollama"],
        ),
    )
    check(same_sources(header["files"], spec["files"]), "unverified runner")
    spec["files"] = header["files"]
    check(sha(spec) == header["protocol_sha256"], "runtime differs from recorded environment")
    jobs = [(url, header["panel"], header["strategy"], row) for row in rows]
    with (
        gateway.without_model_api_key(),
        ProcessPoolExecutor(args.workers, mp_context=multiprocessing.get_context("spawn")) as pool,
    ):
        cases = list(pool.map(job, jobs))
    check(digest == read(args.directory)[1], "journal changed during replay")
    data = summary(header, digest, rows, cases)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    trace.write_json(args.output, data)
    print(
        trace.canonical_json(
            {k: data[k] for k in ("episodes", "exact_matches", "matching_verdicts")}
        )
    )


if __name__ == "__main__":
    main()
