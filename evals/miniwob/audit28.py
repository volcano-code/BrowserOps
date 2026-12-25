"""Audit paired R28 arms, screenshot inputs and independent execution replays offline.

Every comparison is oriented from the named control to long28. The controller
and vision requests have separate token counts. Long completions require more
than six actual browser dispatches, excluding skipped and blocked proposals.
"""

import argparse
import hashlib
import importlib
import io
import json
import re
from collections import Counter
from pathlib import Path

from browserops_agent import trace
from evals.miniwob import (
    audit27,
    compare26,
    panels26,
    panels28,
    policy,
    replay,
    report,
    run,
    run28,
    vision28,
)

REFERENCE = "long28"
MODEL_KEYS = ("model", "digest", "vision_model", "vision_digest")
TOTAL_FIELDS = (
    "episodes",
    "full_credit",
    "model_calls",
    "vision_calls",
    "total_calls",
    "vision_errors",
    "replayed_images",
    "matching_images",
    "executed_actions",
    "episodes_over_six_actions",
    "full_credit_over_six_actions",
    "exact_matches",
    "matching_verdicts",
)


def check_image(directory: Path, digest: str) -> None:
    if not isinstance(digest, str) or not re.fullmatch("[a-f0-9]{64}", digest):
        raise ValueError("invalid image digest")
    image = directory / "images" / f"{digest}.png"
    if image.is_symlink() or image.parent.is_symlink():
        raise ValueError("unexpected image link")
    data = image.read_bytes()
    if not data.startswith(b"\x89PNG\r\n\x1a\n") or hashlib.sha256(data).hexdigest() != digest:
        raise ValueError(f"wrong PNG or image digest at {image}")
    with importlib.import_module("PIL.Image").open(io.BytesIO(data), formats=["PNG"]) as png:
        if png.width * png.height > 2_000_000:
            raise ValueError("screenshot exceeds controller viewport")
        png.verify()


def check_step(step: dict, strategy: str) -> None:
    if type(step.get("model_call")) is not bool:
        raise ValueError("missing model call flag")
    if strategy != "adaptive":
        size = step.get("memory_size")
        if type(size) is not int or size < 0 or (strategy == "no_memory28" and size):
            raise ValueError("invalid memory size or memory in ablated arm")
        if "memory" in step and (
            not isinstance(step["memory"], list) or len(step["memory"]) != size
        ):
            raise ValueError("memory size disagrees with recorded observations")
        if not isinstance(step.get("phase"), str) or not step["phase"].strip():
            raise ValueError("missing planner phase")
        if strategy == "no_plan28" and (step["phase"] != "reactive" or step.get("milestones")):
            raise ValueError("planning evidence in ablated arm")
    image = "image_sha256" in step
    if step.get("visual_cache_hit") and (
        image or strategy in {"adaptive", "no_vision28"} or not step["model_call"]
    ):
        raise ValueError("unexpected visual cache hit")
    for name in ("vision_input_tokens", "vision_output_tokens"):
        value = step.get(name)
        if value is not None and (type(value) is not int or value < 0 or (not image and value)):
            raise ValueError("invalid vision usage")
    if not image:
        if step.get("vision_reply") or step.get("vision_error"):
            raise ValueError("vision evidence without a recorded screenshot")
        return
    if strategy in {"adaptive", "no_vision28"} or not step["model_call"]:
        raise ValueError("unexpected image in text-only arm or queued action")
    if step.get("vision_error"):
        if not isinstance(step["vision_error"], str):
            raise ValueError("invalid vision error")
        return
    if not isinstance(step.get("vision_reply"), str):
        raise ValueError("missing visual response or failure")
    result = vision28.Perception.model_validate_json(step["vision_reply"])
    if result.target and result.target not in policy.observation(step["page"])[1]:
        raise ValueError("unbound target in accepted visual response")


def observations(directory: Path, strategy: str, rows: list[dict]) -> dict:
    images: set[str] = set()
    phases = Counter()
    usage: list[dict] = []
    long_actions = long_slots = memory_peak = memory_episodes = 0
    long_wins = []
    image_episodes = cache_hits = 0
    for row in rows:
        commands = replay.checked_steps(row, strategy)
        steps = row["steps"]
        dispatched = sum(command is not None for command in commands)
        if dispatched > 6:
            long_actions += 1
            episode = report.Episode.model_validate(row)
            if episode.full_credit:
                long_wins.append(
                    {
                        "task": episode.task,
                        "seed": episode.seed,
                        "actions": dispatched,
                        "slots": len(steps),
                    }
                )
        long_slots += int(len(steps) > 6)
        frames = sum("image_sha256" in step for step in steps)
        if frames > vision28.MAX_FRAMES:
            raise ValueError("vision request limit exceeded")
        image_episodes += int(frames > 0)
        memory_used = visual_available = False
        for step in steps:
            check_step(step, strategy)
            if step.get("visual_cache_hit"):
                if not visual_available:
                    raise ValueError("cache hit without earlier accepted image in this episode")
                cache_hits += 1
            if strategy != "adaptive":
                phases[step["phase"]] += 1
                memory_peak = max(memory_peak, step["memory_size"])
                memory_used |= step["memory_size"] > 0
            if "image_sha256" in step:
                digest = step["image_sha256"]
                if not isinstance(digest, str) or digest not in images:
                    check_image(directory, digest)
                    images.add(digest)
                usage.append(step)
                visual_available |= not step.get("vision_error")
        memory_episodes += int(memory_used)
    tokens = {}
    for key in ("vision_input_tokens", "vision_output_tokens"):
        values = [step.get(key) for step in usage]
        tokens[key] = None if None in values else sum(v for v in values if v is not None)
    return {
        "episodes_over_six_slots": long_slots,
        "episodes_over_six_actions": long_actions,
        "full_credit_over_six_actions": len(long_wins),
        "long_full_cases": long_wins,
        "memory_episodes": memory_episodes,
        "memory_peak": memory_peak,
        "phase_steps": dict(phases),
        "vision_calls": len(usage),
        "vision_episodes": image_episodes,
        "visual_cache_hits": cache_hits,
        "vision_errors": sum(bool(step.get("vision_error")) for step in usage),
        "distinct_images": len(images),
        **tokens,
    }


def pixels(path: Path, rows: list[dict]) -> dict:
    """All vision inputs need a new browser capture, including repeated frames."""
    source = {
        (r["task"], r["seed"], i): s["image_sha256"]
        for r in rows
        for i, s in enumerate(r["steps"], 1)
        if "image_sha256" in s
    }
    replayed = json.loads(path.read_text())
    declared = {
        (r["task"], r["seed"], int(d.split(":")[1]))
        for r in replayed["mismatches"]
        for d in r["differences"]
        if d.startswith("pixels:")
    }
    checks = replayed.get("image_checks", [])
    mismatch = set()
    for item in checks:
        key = (item["task"], item["seed"], item["step"])
        if key not in source or not re.fullmatch("[a-f0-9]{64}", item["sha256"]):
            raise ValueError("unexpected screenshot recheck")
        if source.pop(key) != item["sha256"]:
            mismatch.add(key)
    if source or mismatch != declared:
        raise ValueError("incomplete or inconsistent screenshot rechecks")
    return {"replayed_images": len(checks), "matching_images": len(checks) - len(mismatch)}


def check_run(directory: Path, panel: str, strategy: str, arm: dict) -> tuple[dict, dict]:
    events = trace.verify_journal(directory / "events.jsonl")
    header = events[0]["payload"]
    if (
        not isinstance(header, dict)
        or events[-1]["sha256"] != arm["journal_sha256"]
        or header["panel"] != panel
        or replay.journal_strategy(header) != strategy
        or header["commit"] != run.COMMIT
        or header["html_sha256"] != run.HTML
        or header["files"] != run28.sources()
        or header["vision_model"] != vision28.MODEL
        or header["vision_limit"] != vision28.MAX_FRAMES
        or header["budgets"] != {s: panels28.budget(s) for s in panels28.STRATEGIES}
    ):
        raise ValueError(f"wrong source, panel, strategy or benchmark at {directory}")
    models = {key: header[key] for key in MODEL_KEYS}
    if not all(isinstance(v, str) and v.strip() for v in models.values()) or not all(
        re.fullmatch("[a-f0-9]{64}", models[k]) for k in ("digest", "vision_digest")
    ):
        raise ValueError("invalid model or weight digest")
    rows = []
    for event in events[1:-1]:
        row = event["payload"]
        if not isinstance(row, dict):
            raise ValueError(f"invalid episode at {directory}")
        rows.append(row)
    measures = observations(directory, strategy, rows)
    for field in ("input_tokens", "output_tokens"):
        controller = arm["overall"][field]
        vision = measures["vision_" + field]
        measures["total_" + field] = (
            controller + vision if controller is not None and vision is not None else None
        )
    return models, {
        **arm["overall"],
        **measures,
        **pixels(directory / "replay.json", rows),
        "total_calls": arm["overall"]["model_calls"] + measures["vision_calls"],
        "journal_sha256": arm["journal_sha256"],
        "protocol_sha256": arm["protocol_sha256"],
        "by_group": arm["by_group"],
        "by_task": arm["by_task"],
        **audit27.check_replay(directory / "replay.json", header, arm["journal_sha256"], rows),
    }


def audit(root: Path) -> dict:
    previous = {case["task"] for cases in panels26.PANELS.values() for case in cases}
    previous.update(
        c["task"] for p, cases in panels28.PANELS.items() if p != "fresh28" for c in cases
    )
    if previous.intersection(c["task"] for c in panels28.PANELS["fresh28"]):
        raise ValueError("fresh28 overlaps earlier tasks")
    models = None
    panels = {}
    runs = []
    for panel in panels28.ARMS:
        strategies = [s for s in panels28.ARMS[panel] if s != REFERENCE] + [REFERENCE]
        paths = {s: root / panel / s for s in strategies}
        actual = {p.parent.name for p in (root / panel).glob("*/events.jsonl")}
        if set(paths) != actual:
            raise ValueError(f"expected exactly the predeclared arms for {panel}")
        compared = compare26.compare(list(paths.values()))
        arms = {}
        for (strategy, directory), arm in zip(
            paths.items(), compared["arms"].values(), strict=True
        ):
            identity, metrics = check_run(directory, panel, strategy, arm)
            if models is not None and identity != models:
                raise ValueError("unpaired controller or vision weights")
            models = identity
            arms[strategy] = metrics
            runs.append(metrics)
        pairs = []
        for pair in compared["pairs"]:
            if pair["b"].rsplit("/", 1)[-1] == REFERENCE:
                control = pair["a"].rsplit("/", 1)[-1]
                differences = {
                    "delta_" + key: arms[REFERENCE][key] - arms[control][key]
                    for key in (
                        "full_credit",
                        "model_calls",
                        "vision_calls",
                        "total_calls",
                        "executed_actions",
                        "full_credit_over_six_actions",
                    )
                }
                pairs.append({**pair, "control": control, **differences})
        panels[panel] = {
            "episodes": compared["episodes"],
            "distinct_initial_inputs": compared["distinct_initial_inputs"],
            "arms": arms,
            "pairs": pairs,
        }
    return {
        "models": models,
        "reference": REFERENCE,
        "totals": {k: sum(r[k] for r in runs) for k in TOTAL_FIELDS},
        "panels": panels,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("choose a new output file")
    try:
        result = audit(args.root)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        trace.write_json(args.output, result)
    except (KeyError, TypeError, ValueError, OSError) as exc:
        parser.error(str(exc))
    print(trace.canonical_json(result["totals"]))


if __name__ == "__main__":
    main()
