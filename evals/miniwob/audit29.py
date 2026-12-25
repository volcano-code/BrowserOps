"""Offline paired R29 audit. Counts use actual dispatches and strict terminal scores.

Controls are A, grounded29 is B. Each CSV row is one task/seed, not one arm.
The visual-group coverage metric treats a missing request separately from a failed
one. Neither indicates that the perception model understood the image correctly.
"""

import argparse
import csv
import json
import re
from collections import Counter
from pathlib import Path

from browserops_agent import trace
from evals.miniwob import (
    actions29,
    audit27,
    audit28,
    compare26,
    panels26,
    panels28,
    panels29,
    planner27,
    planner28,
    policy,
    replay29,
    report,
    run,
    run29,
    vision28,
    vision29,
)

REFERENCE = "grounded29"
TOTAL_FIELDS = (
    *audit28.TOTAL_FIELDS,
    "vision_episodes",
    "visual_group_episodes",
    "visual_group_without_vision",
    "replayed_raw_images",
    "matching_raw_images",
    "replayed_initial_images",
    "matching_initial_images",
)
EXTRAS = (
    "model_calls",
    "vision_calls",
    "total_calls",
    "vision_errors",
    "visual_cache_hits",
    "label_matches",
    "label_rebindings",
    "pixel_counts",
    "pixel_selections",
    "extended_actions",
    "action_errors",
)
COSTS = ("input_tokens", "output_tokens", "vision_input_tokens", "vision_output_tokens")


def sha(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch("[a-f0-9]{64}", value):
        raise ValueError("missing or invalid digest")
    return value


def check_replay(header: dict, digest: str, rows: list[dict], data: dict) -> dict:
    """Check verdict counters and coverage of initial, raw and transformed screenshots."""
    originals = {(r["task"], r["seed"]): r for r in rows}
    exact = verdicts = len(rows)
    successes = sum(r["outcome"] == "success" for r in rows)
    failures = {}
    for item in data["mismatches"]:
        diff = audit27.Mismatch.model_validate(item)
        key = diff.task, diff.seed
        if key not in originals or key in failures or not diff.differences:
            raise ValueError("unknown, duplicate or empty mismatch")
        row = originals[key]
        expected = audit27.Verdict.model_validate({**row, "success": row["outcome"] == "success"})
        actual = diff.actual
        changes = {k for k, v in expected if v != getattr(actual, k)}
        reasons = set(diff.differences)
        allowed = {"goal", "initial_pixels", *changes}
        for i, step in enumerate(row["steps"], 1):
            allowed.update((f"page:{i}", f"early_end:{i}"))
            if "visual_geometry" in step:
                allowed.add(f"geometry:{i}")
            if "command" in step:
                allowed.update((f"target_absent:{i}", f"action_error:{i}"))
            for prefix in ("", "raw_"):
                if prefix + "image_sha256" in step:
                    allowed.add(f"{prefix}pixels:{i}")
        if (
            diff.expected != expected
            or not changes <= reasons <= allowed
            or actual.success != (actual.reward == 1 and actual.terminated and not actual.truncated)
        ):
            raise ValueError("inconsistent replay mismatch")
        failures[key] = reasons
        exact -= 1
        verdicts -= int(bool(changes) or "goal" in reasons)
        successes += int(actual.success) - int(expected.success)

    keys = ("model", "panel", "strategy", "protocol_sha256", "chromium")
    totals = dict(exact_matches=exact, matching_verdicts=verdicts, successes=successes)
    metadata = {k: header[k] for k in keys}
    metadata.update(journal_sha256=digest, episodes=len(rows), **totals)
    if trace.canonical_json({k: data.get(k) for k in metadata}) != trace.canonical_json(metadata):
        raise ValueError("replay metadata or counts disagree with the journal")

    result = dict(exact_matches=exact, matching_verdicts=verdicts, replay_successes=successes)
    for prefix in ("", "raw_", "initial_"):
        field = prefix + "image_sha256"
        if prefix == "initial_":
            source = {(*key, 0): row[field] for key, row in originals.items()}
            checks = data["initial_checks"]
        else:
            source = {
                (*key, index): step[field]
                for key, row in originals.items()
                for index, step in enumerate(row["steps"], 1)
                if field in step
            }
            checks = data.get(prefix + "image_checks", [])
        matched = 0
        for check in checks:
            key = check["task"], check["seed"]
            index = 0 if prefix == "initial_" else check["step"]
            if type(index) is not int or (*key, index) not in source:
                raise ValueError("unknown or duplicate replay image")
            same = source.pop((*key, index)) == sha(check["sha256"])
            reason = "initial_pixels" if not index else f"{prefix}pixels:{index}"
            if same == (reason in failures.get(key, set())):
                raise ValueError("inconsistent replay image mismatch")
            matched += int(same)
        if source:
            raise ValueError("missing replay image")
        result[f"replayed_{prefix}images"] = len(checks)
        result[f"matching_{prefix}images"] = matched
    return {**result, "mismatches": data["mismatches"]}


def tokens(items: list[dict], key: str) -> int | None:
    values = [step.get(key) for step in items]
    if any(v is not None and (type(v) is not int or v < 0) for v in values):
        raise ValueError("invalid token usage")
    return None if None in values else sum(v for v in values if v is not None)


def check_case(directory: Path, strategy: str, row: dict, episode: report.Episode) -> dict:
    steps = row["steps"]
    if len(steps) > panels29.budget(strategy):
        raise ValueError("decision budget exceeded")
    commands = replay29.checked_steps(row, strategy)
    audit28.check_image(directory, row["initial_image_sha256"])
    images = []
    labels = changes = counts = selections = 0
    for step, command in zip(steps, commands, strict=True):
        if step.get("command") != (command[0] if command else None):
            raise ValueError("dispatch disagrees with reconstructed plan")
        if strategy == "tools29" and (
            step.get("phase") != "reactive"
            or step.get("subgoal")
            or step.get("memory_size") != 0
            or step.get("memory")
        ):
            raise ValueError("planning or memory in the tool-only arm")
        if strategy == "novision29" and (
            "visual_hint" in step
            or "visual_geometry" in step
            or "click_part" in step.get("scope", {})
            or any(
                name.startswith("part")
                for locations in step.get("points", {}).values()
                for name in locations
            )
        ):
            raise ValueError("visual evidence in the vision-off arm")
        if type(step.get("model_call")) is not bool:
            raise ValueError("missing main model call flag")
        if not step["model_call"] and (step["input_tokens"] or step["output_tokens"]):
            raise ValueError("queued action charged tokens")
        if step.get("visual_cache_hit") and (
            not step["model_call"] or not any(not s.get("vision_error") for s in images)
        ):
            raise ValueError("cache hit without an earlier accepted frame")
        if "image_sha256" not in step:
            if any(step.get(k) for k in ("vision_error", "vision_reply", *COSTS[2:])) or (
                "raw_image_sha256" in step
            ):
                raise ValueError("vision evidence without a model image")
            continue
        if not step["model_call"] or step.get("visual_cache_hit") or strategy == "novision29":
            raise ValueError("unexpected vision request")
        images.append(step)
        audit28.check_image(directory, step["image_sha256"])
        if strategy != "long28":
            audit28.check_image(directory, step["raw_image_sha256"])
        if step.get("vision_error"):
            continue
        reply = step["vision_reply"]
        target = vision28.Perception.model_validate_json(reply).target
        if target and target not in policy.observation(step["page"])[1]:
            raise ValueError("unbound visual target")
        if strategy != "long28":
            geometry = step["visual_geometry"]
            if target and target not in geometry["centres_xy"]:
                raise ValueError("target absent from rendered view")
            hint = vision29.ground(row["goal"], step["page"], geometry, reply)
            if hint != step["visual_hint"]:
                raise ValueError("visual evidence disagrees with grounding")
            labels += int("label_match" in hint)
            changes += int("label_match" in hint and hint["target"] != target)
            counts += int("pixel_count" in hint)
            selections += int("pixel_targets" in hint)
    if len(images) > vision28.MAX_FRAMES:
        raise ValueError("vision request limit exceeded")
    calls = sum(s["model_call"] for s in steps)
    return {
        "full_credit": episode.full_credit,
        "outcome": episode.outcome,
        "raw_reward": episode.raw_reward,
        "steps": len(steps),
        "executed_actions": sum(c is not None for c in commands),
        "extended_actions": sum(
            c[0].partition("(")[0] not in {"fill", "select_option", "click", "focus"}
            for c in commands
            if c is not None
        ),
        "action_errors": sum(bool(s.get("action_error")) for s in steps),
        "model_calls": calls,
        "vision_calls": len(images),
        "total_calls": calls + len(images),
        "vision_errors": sum(bool(s.get("vision_error")) for s in images),
        "visual_cache_hits": sum(bool(s.get("visual_cache_hit")) for s in steps),
        "label_matches": labels,
        "label_rebindings": changes,
        "pixel_counts": counts,
        "pixel_selections": selections,
        "elapsed_s": episode.elapsed_s,
        **{k: tokens(images if k.startswith("vision_") else steps, k) for k in COSTS},
    }


def check_arm(directory: Path, panel: str, strategy: str) -> tuple[dict, list, dict, list]:
    plan, episodes, digest = report.read(directory)
    events = trace.verify_journal(directory / "events.jsonl")
    header = events[0]["payload"]
    if not isinstance(header, dict) or events[-1]["sha256"] != digest:
        raise ValueError("journal changed")
    if (
        header["strategy"] != strategy
        or header["panel"] != panel
        or header["cases"] != panels29.PANELS[panel]
        or header["files"] != run29.sources()
        or header["controller_files"] != run29.controller_sources(strategy)
        or header["todo"] != run29.todo_sources(panel)
        or header["commit"] != run.COMMIT
        or header["html_sha256"] != run.HTML
        or header["vision_model"] != vision28.MODEL
        or header["vision_limit"] != vision28.MAX_FRAMES
        or header["budgets"] != {s: panels29.budget(s) for s in panels29.STRATEGIES}
    ):
        raise ValueError(f"unexpected study protocol at {directory}")
    sha(header["digest"])
    sha(header["vision_digest"])
    rows, starts, cases = [], [], []
    for event, ep in zip(events[1:-1], episodes, strict=True):
        row = event["payload"]
        if not isinstance(row, dict):
            raise ValueError("invalid episode data")
        rows.append(row)
        page = ep.steps[0].page if ep.steps else None
        starts.append((ep.goal, page, sha(row["initial_image_sha256"])))
        cases.append(check_case(directory, strategy, row, ep))
    replay = json.loads((directory / "replay.json").read_text(encoding="utf-8"))
    wins = [
        dict(task=e.task, seed=e.seed, actions=c["executed_actions"], slots=c["steps"])
        for e, c in zip(episodes, cases, strict=True)
        if e.full_credit and c["executed_actions"] > 6
    ]
    visual = [c for e, c in zip(episodes, cases, strict=True) if e.group == "visual"]
    usage = {k: tokens(cases, k) for k in COSTS}
    for k in COSTS[:2]:
        parts = (usage[k], usage["vision_" + k])
        usage["total_" + k] = None if None in parts else sum(v for v in parts if v is not None)
    metrics = {
        **report.summarize(episodes),
        **usage,
        **{k: sum(c[k] for c in cases) for k in EXTRAS},
        **check_replay(header, digest, rows, replay),
        "protocol_sha256": plan.protocol_sha256,
        "journal_sha256": digest,
        "visual_group_episodes": len(visual),
        "visual_group_without_vision": sum(not c["vision_calls"] for c in visual),
        "vision_episodes": sum(c["vision_calls"] > 0 for c in cases),
        "episodes_over_six_actions": sum(c["executed_actions"] > 6 for c in cases),
        "full_credit_over_six_actions": len(wins),
        "long_full_cases": wins,
        "outcomes": dict(Counter(c["outcome"] for c in cases)),
        "action_counts": dict(
            Counter(
                s["command"].partition("(")[0]
                for row in rows
                for s in row["steps"]
                if s.get("command")
            )
        ),
        "full_with_extended_actions": sum(
            c["full_credit"] and c["extended_actions"] > 0 for c in cases
        ),
        "elapsed_s": round(sum(e.elapsed_s for e in episodes), 4),
        "by_task": report.breakdown(episodes, "task"),
        "by_group": report.breakdown(episodes, "group"),
    }
    return header, starts, metrics, cases


def comparisons(cases: list[dict], controls: list[str]) -> list[dict]:
    ids = set(range(len(cases)))
    hits = {
        arm: {i for i, row in enumerate(cases) if row["arms"][arm]["full_credit"]}
        for arm in [*controls, REFERENCE]
    }
    pairs = []
    for arm in controls:
        a, b = hits[arm], hits[REFERENCE]
        pair = {
            "control": arm,
            "a": arm,
            "b": REFERENCE,
            **compare26.paired(a, b, ids),
            "delta_full_credit": len(b) - len(a),
        }
        for label, subset in [("a_only", a - b), ("b_only", b - a)]:
            pair[label + "_cases"] = [
                {k: cases[i][k] for k in ("task", "seed", "group")} for i in sorted(subset)
            ]
        for field in ("task", "group"):
            keys = dict.fromkeys(r[field] for r in cases)
            pair["by_" + field] = {
                k: compare26.paired(a, b, {i for i, r in enumerate(cases) if r[field] == k})
                for k in keys
            }
        pairs.append(pair)
    return pairs


def verify_empty_domain(ref: tuple, observed: tuple, row: dict, repeat: dict) -> None:
    """A zero-step run logged no AX text. Require an independent reset and empty scope."""
    goal, page, image = ref
    if (
        not page
        or observed != (goal, None, image)
        or row["outcome"] != "no_actions"
        or row["steps"]
        or row["full_credit"]
        or row["model_calls"]
        or row["vision_calls"]
        or repeat.get("goal") != goal
        or repeat.get("page") != page
        or repeat.get("initial_image_sha256") != image
        or repeat.get("points") != {}
        or repeat.get("scope") != {}
    ):
        raise ValueError("incomplete or mismatched zero-step reset")
    live = planner27.snapshot(page)
    facts = planner27.infer(goal, page)
    planner28.Memory(True).bind(goal, live, facts)
    planner28.requirements(goal, live, facts)
    if not live or actions29.domain(page, goal, {}, facts):
        raise ValueError("reported empty action domain is inconsistent")


def audit(root: Path) -> dict:
    known = {
        c["task"]
        for study in (panels26.PANELS, panels28.PANELS, panels29.PANELS)
        for panel, tasks in study.items()
        if panel != "fresh29"
        for c in tasks
    }
    if known.intersection(c["task"] for c in panels29.PANELS["fresh29"]):
        raise ValueError("fresh29 overlaps a known task")
    models = None
    panels = {}
    totals = dict.fromkeys(TOTAL_FIELDS, 0)
    for panel, strategies in panels29.ARMS.items():
        actual = {f.parent.name for f in (root / panel).glob("*/events.jsonl")}
        if actual != set(strategies):
            raise ValueError(f"expected exactly the registered strategies for {panel}")
        protocol = starts = None
        resets = []
        cases = []
        arms = {}
        for strategy in strategies:
            header, inputs, metrics, rows = check_arm(root / panel / strategy, panel, strategy)
            weights = {k: header[k] for k in audit28.MODEL_KEYS}
            if models is not None and weights != models:
                raise ValueError("different controller or vision weights")
            models = weights
            varying = {"strategy", "controller_files", "protocol_sha256"}
            shared = trace.canonical_json({k: v for k, v in header.items() if k not in varying})
            if starts is None:
                protocol, starts = shared, inputs
                cases = [
                    {**case, "goal": start[0], "initial_image_sha256": start[2], "arms": {}}
                    for case, start in zip(header["cases"], inputs, strict=True)
                ]
            if starts != inputs and strategy == REFERENCE and panel == "fresh29":
                for case, ref, actual, row in zip(cases, starts, inputs, rows, strict=True):
                    if ref == actual or actual[1] is not None:
                        continue
                    path = root / "empty-domain.json"
                    if not path.is_file():
                        raise ValueError("missing independent zero-step reset")
                    key = f"{case['task']}-{case['seed']}"
                    repeat = json.loads(path.read_text(encoding="utf-8")).get(key, {})
                    if (repeat.get("task"), repeat.get("seed")) != (case["task"], case["seed"]):
                        raise ValueError("reset case differs")
                    verify_empty_domain(ref, actual, row, repeat)
                    row["initial_text_from_reset"] = True
                    resets.append(key)
            if shared != protocol or any(
                ref != actual and not row.get("initial_text_from_reset")
                for ref, actual, row in zip(starts, inputs, rows, strict=True)
            ):
                raise ValueError(f"unpaired protocol, goal, initial page or pixels in {panel}")
            for case, row in zip(cases, rows, strict=True):
                case["arms"][strategy] = row
            arms[strategy] = metrics
            for field in TOTAL_FIELDS:
                totals[field] += metrics[field]
        controls = [s for s in strategies if s != REFERENCE]
        panels[panel] = {
            "episodes": len(cases),
            "initial_text_from_reset": resets,
            "distinct_initial_inputs": len(set(starts or [])),
            "arms": arms,
            "pairs": comparisons(cases, controls),
            "cases": cases,
        }
    return {"models": models, "reference": REFERENCE, "totals": totals, "panels": panels}


def export_csv(path: Path, result: dict) -> None:
    records = []
    for panel, section in result["panels"].items():
        for case in section["cases"]:
            record = {"panel": panel, **{k: v for k, v in case.items() if k != "arms"}}
            for arm, values in case["arms"].items():
                record.update({arm + "_" + k: v for k, v in values.items()})
            for k, v in record.items():
                if isinstance(v, str) and v.lstrip().startswith(("=", "-", "+", "@")):
                    record[k] = "'" + v
            records.append(record)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8-sig", newline="") as output:
        fields = list(dict.fromkeys(k for record in records for k in record))
        writer = csv.DictWriter(output, fields)
        writer.writeheader()
        writer.writerows(records)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--csv", type=Path)
    args = parser.parse_args()
    if args.output.exists() or (
        args.csv and (args.csv.exists() or args.csv.resolve() == args.output.resolve())
    ):
        parser.error("choose distinct new output files")
    try:
        result = audit(args.root)
        if args.csv:
            export_csv(args.csv, result)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        trace.write_json(args.output, result)
    except (ValueError, OSError, KeyError, TypeError) as exc:
        parser.error(str(exc))
    print(trace.canonical_json(result["totals"]))


if __name__ == "__main__":
    main()
