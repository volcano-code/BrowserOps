"""Reconstruct model requests and validated actions; report paired, disjoint cohorts."""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path
from statistics import mean

from browserops_agent import trace
from evals.miniwob import (
    audit29,
    audit30,
    panels31,
    replay30,
    replay31,
    report,
)
from evals.miniwob import (
    planner31 as planner,
)

BASE = panels31.CONTROL
REF = panels31.CANDIDATE
require = replay31.check


def verify_proposals(row: dict, strategy: str, limit: int, *, policy=planner.Planner) -> None:
    """Rebuild scope, memory, request and command from the recorded observations."""
    if strategy == BASE:
        for entry in row["steps"]:
            replay30.response(entry, entry["options"])
        return
    engine = policy(planner.Memory(strategy != "no_memory31"), strategy != "react31")
    steps = row["steps"]
    for i, entry in enumerate(steps):
        page = entry["page"]
        engine.memory.record(page, len(engine.events) + 1)
        scope = engine.scope(page, row["goal"])
        require(
            scope == entry["scope"] and engine.memory.view() == entry["memory"], "changed evidence"
        )
        require(engine.feedback == entry["feedback"], "feedback mismatch")
        require((engine.planning and engine.revise) == entry["revision"], "plan flag")
        req = engine.request(row["goal"], page, scope, entry.get("advice", {}), limit - i)
        require(
            replay30.sha([req.messages, req.response_schema]) == entry["request_sha256"],
            "different model input",
        )
        if "reply" not in entry:
            require(i + 1 == len(steps) and "command" not in entry, "unanswered action")
            break
        try:
            action, command = engine.decide(entry["reply"], page, scope)
        except ValueError:
            require(
                entry["verify"] == "invalid_proposal" and "command" not in entry,
                "invalid action executed",
            )
            engine.feedback = "Invalid action. Use a different offered tool or valid value."
            engine.revise = True
            continue
        require(entry.get("command", "") == command, "command changed")
        if not command:
            require(i + 1 == len(steps) and row["outcome"] == "model_stop", "invalid stop")
            break
        require(entry["tool"] == action.tool and entry["plan"] == engine.plan, "proposal changed")
        if i + 1 < len(steps):
            observed = engine.observe(
                page, steps[i + 1]["page"], entry["action_error"], command, action
            )
            require(observed == entry["verify"], "reported change mismatch")


def targets(step: dict, strategy: str) -> int:
    if strategy == BASE:
        options = step["options"].values()
        return len({str(item["evidence"].get("target", item["description"])) for item in options})
    return len({bid for ids in step["scope"].values() for bid in ids})


def facts(row: dict, strategy: str, check: dict):
    ep = report.Episode.model_validate(row)
    steps = row["steps"]
    commands = [s for s in steps if "command" in s]
    multi = sum(targets(s, strategy) > 1 for s in commands)
    host = row.get("host", {})
    repeated = [(planner.signature(s["page"]), s["command"]) for s in commands]
    revisions = sum(bool(i and s.get("revision") and s.get("command")) for i, s in enumerate(steps))
    has_plan = any(s.get("plan") and s.get("command") for s in steps)
    return {
        "goal": row["goal"],
        "initial_image_sha256": row["initial_image_sha256"],
        "initial_page_sha256": hashlib.sha256(row["frames"][0]["page"].encode()).hexdigest(),
        "outcome": row["outcome"],
        "raw_reward": ep.raw_reward,
        "full_credit": ep.full_credit,
        "model_calls": len(steps),
        "vision_calls": sum("image_sha256" in s for s in steps),
        "model_errors": int(ep.outcome.startswith("gateway_")),
        "vision_errors": sum(bool(s.get("vision_error")) for s in steps),
        "actions": len(commands),
        "frames": len(row["frames"]),
        "action_errors": sum(s["action_error"] for s in commands),
        "invalid": sum(s.get("verify") == "invalid_proposal" for s in steps),
        "duplicates": len(repeated) - len(set(repeated)),
        "multitarget_actions": multi,
        "won_with_choices": int(ep.full_credit and multi > 0),
        "won_with_plan": int(ep.full_credit and has_plan),
        "has_plan": int(has_plan),
        "revisions": revisions,
        "won_with_revision": int(ep.full_credit and revisions > 0),
        "fills": sum(s["command"].startswith("fill(") for s in commands),
        "long_wins": int(ep.full_credit and len(commands) > 6),
        "exact": int(not check["differences"]),
        "verdict": int(check["verdict_match"]),
        "reproduced_wins": int(check["verdict_match"] and ep.full_credit),
        "shops_searched": len(set(host.get("searched", []))),
        "all_shops": int(host.get("searched_all", False)),
        "submitted": int(host.get("done", False)),
        "checkpoint_score": host.get("score"),
        "grade_complete": int(host.get("grader_success", False)),
        "correct_urls_visited": host.get("visited_count", 0),
        "all_urls_visited": int(host.get("visited_answers", False)),
        **{k: sum(s.get(k) or 0 for s in steps) for k in audit29.COSTS},
    }


def aggregate(rows):
    scores = [r["checkpoint_score"] for r in rows if r["checkpoint_score"] is not None]
    numeric = [
        k
        for k, v in rows[0].items()
        if isinstance(v, (int, bool)) and k not in ("checkpoint_score", "raw_reward")
    ]
    return {
        "episodes": len(rows),
        "outcomes": dict(Counter(r["outcome"] for r in rows)),
        "mean_checkpoint": mean(scores) if scores else None,
        **{k: sum(r[k] for r in rows) for k in numeric},
    }


def load_arm(directory: Path, panel: str, strategy: str):
    h, digest, rows = replay31.read(directory)
    require((h["panel"], h["strategy"]) == (panel, strategy), "wrong arm")
    evidence = json.loads((directory / "replay.json").read_text())
    require(
        replay31.summary(h, digest, rows, evidence["cases"]) == evidence, "incorrect replay summary"
    )
    metrics = []
    for row, check in zip(rows, evidence["cases"], strict=True):
        verify_proposals(row, strategy, h["limit"])
        metrics.append(facts(row, strategy, check))
    return h, digest, metrics


def audit(root: Path) -> dict:
    protocol = None
    panels = {}
    total = []
    for panel, strategies in panels31.STRATEGIES.items():
        cases = [dict(**c, arms={}) for c in panels31.cases(panel)]
        arms = {}
        for strategy in strategies:
            h, digest, rows = load_arm(root / panel / strategy, panel, strategy)
            settings = {
                k: h[k]
                for k in ("model", "digest", "vision_model", "vision_digest", *audit30.VERSIONS)
            }
            if protocol is None:
                protocol = settings
            require(settings == protocol, "mixed model weights or environment")
            total.extend(rows)
            for case, entry in zip(cases, rows, strict=True):
                case.setdefault("goal", entry["goal"])
                case["arms"][strategy] = entry
            arms[strategy] = dict(**aggregate(rows), journal=digest, protocol=h["protocol_sha256"])
        pairs = [audit30.paired(cases, arm, REF) for arm in strategies if arm != REF]
        panels[panel] = dict(cases=cases, arms=arms, pairs=pairs)
    return dict(settings=protocol, panels=panels, totals=aggregate(total))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--csv", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists() or args.csv.exists() or args.output.resolve() == args.csv.resolve():
        parser.error("choose two new paths")
    data = audit(args.root)
    audit29.export_csv(args.csv, data)
    trace.write_json(args.output, data)
    for name, panel in data["panels"].items():
        print(name, {arm: item["full_credit"] for arm, item in panel["arms"].items()})


if __name__ == "__main__":
    main()
