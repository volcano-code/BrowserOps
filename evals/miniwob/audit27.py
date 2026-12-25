"""Offline Round 27 journal and replay audit. Pass the same study root to every phase.

primary verifies the original regression27/fresh27 runs at 2570d66.
postcheck pairs the original full baselines with 181fc3c adaptive runs under postcheck/.
followup verifies adapt27 against the current sources, separating diagnostic and holdout.
current (default) checks a new run of the two primary panels against the current sources.
Choose separate output files and details directories for each phase.
"""

import argparse
import hashlib
import json
import re
from collections import Counter
from pathlib import Path

from browserops_agent import gateway, trace
from evals.miniwob import compare26, panels26, replay, report, run

MODELS = {"qwen": "qwen3:8b-q4_K_M", "llama": "llama3:8b"}
PANELS = ("regression27", "fresh27")
STRATEGIES = ("full", "adaptive")
PHASES = ("current", "primary", "postcheck", "followup")
# SHA-256 of the git blobs' contents. Only these files changed in the follow-up.
FROZEN_RUNNER = {
    "run26.py": "192b645ccc305fe72aa137aea228c14719c0b96f66a21289f398e9fce6dd0492",
    "panels26.py": "bf393bcf29d0844dafdcda5d33ea2495fc14cac356d05ed093b648e9befd8001",
}
FROZEN_PLANNER = {
    "primary": "2367af4bbbe6dcbeaac56d48dda20efcb10c27f74e6edc62c5e804c993d9dfd5",
    "postcheck": "c593b36347a769d2cb1aea0abec45a3d42f6e86292721dc4197529912fef9778",
}


def sources(strategy: str) -> dict[str, str]:
    names = ["run.py", "run26.py", "policy.py", "panels26.py", "planner26.py", "requirements.txt"]
    if strategy == "adaptive":
        names.append("planner27.py")
    paths = [Path(__file__).with_name(name) for name in names]
    paths += [Path(gateway.__file__), Path(trace.__file__)]
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}


def expected_sources(strategy: str, phase: str) -> dict[str, str]:
    files = sources(strategy)
    if phase in FROZEN_PLANNER:
        files.update(FROZEN_RUNNER)
        if strategy == "adaptive":
            files["planner27.py"] = FROZEN_PLANNER[phase]
    return files


class Verdict(report.Record):
    raw_reward: float | None
    reward: float
    terminated: bool
    truncated: bool
    success: bool


class Mismatch(report.Record):
    task: report.Name
    seed: int
    expected: Verdict
    actual: Verdict
    differences: list[report.Name]


def check_replay(path: Path, header: dict, digest: str, rows: list[dict]) -> dict:
    """Recompute aggregate counts from the journal plus replay's sparse mismatch list."""
    data = json.loads(path.read_text(encoding="utf-8"))
    fields = ("model", "panel", "strategy", "protocol_sha256", "chromium")
    expected = {k: header[k] for k in fields}
    expected.update(journal_sha256=digest, episodes=len(rows))
    originals = {(r["task"], r["seed"]): r for r in rows}
    matching = len(rows)
    successes = sum(r["outcome"] == "success" for r in rows)
    mismatches = []
    if not isinstance(data, dict) or not isinstance(data.get("mismatches"), list):
        raise ValueError(f"invalid replay in {path}")
    for record in data["mismatches"]:
        diff = Mismatch.model_validate(record)
        row = originals.pop((diff.task, diff.seed), None)
        if row is None or not diff.differences:
            raise ValueError(f"duplicate, unknown or empty replay mismatch in {path}")
        original = Verdict.model_validate({**row, "success": row["outcome"] == "success"})
        allowed = {"goal", *Verdict.model_fields}
        for i, step in enumerate(row["steps"], 1):
            allowed.update((f"page:{i}", f"early_end:{i}"))
            if "image_sha256" in step:
                allowed.add(f"pixels:{i}")
            if "command" in step:
                allowed.update((f"action_error:{i}", f"target_absent:{i}"))
        if original != diff.expected or not allowed.issuperset(diff.differences):
            raise ValueError(f"inconsistent replay mismatch in {path}")
        actual = diff.actual
        changed = {k for k, v in original if getattr(actual, k) != v}
        reported = set(diff.differences).intersection(Verdict.model_fields)
        if changed != reported or actual.success != (
            actual.reward == 1 and actual.terminated and not actual.truncated
        ):
            raise ValueError(f"inconsistent verdict differences in {path}")
        matching -= int(bool(changed) or "goal" in diff.differences)
        successes += int(actual.success) - int(original.success)
        mismatches.append(diff.model_dump(exclude={"expected", "actual"}))
    expected.update(
        exact_matches=len(rows) - len(mismatches), matching_verdicts=matching, successes=successes
    )
    if trace.canonical_json({k: data.get(k) for k in expected}) != trace.canonical_json(expected):
        raise ValueError(f"replay metadata or counts disagree with journal in {path}")
    return {
        "matching_verdicts": matching,
        "exact_matches": expected["exact_matches"],
        "replay_successes": successes,
        "mismatches": mismatches,
    }


def check_run(
    path: Path, model: str, panel: str, strategy: str, arm: dict, phase: str = "current"
) -> tuple[dict, list[report.Episode]]:
    events = trace.verify_journal(path / "events.jsonl")
    header = events[0]["payload"]
    if (
        not isinstance(header, dict)
        or events[-1]["sha256"] != arm["journal_sha256"]
        or header["model"] != model
        or not re.fullmatch("[0-9a-f]{64}", arm["digest"])
        or header["panel"] != panel
        or replay.journal_strategy(header) != strategy
        or header["commit"] != run.COMMIT
        or header["html_sha256"] != run.HTML
        or header["files"] != expected_sources(strategy, phase)
    ):
        raise ValueError(f"wrong model, panel, strategy, benchmark or source in {path}")
    rows = []
    for event in events[1:-1]:
        row = event["payload"]
        if not isinstance(row, dict):
            raise ValueError(f"invalid episode in {path}")
        replay.checked_steps(row, strategy)
        rows.append(row)
    fields = (
        "episodes",
        "full_credit",
        "partial_credit",
        "model_calls",
        "executed_actions",
        "input_tokens",
        "output_tokens",
        "repair_episodes",
        "full_after_repair",
        "loop_episodes",
        "repeated_dispatches",
        "outcomes",
    )
    summary = {
        "journal_sha256": arm["journal_sha256"],
        "protocol_sha256": arm["protocol_sha256"],
        **{k: arm["overall"][k] for k in fields},
        **check_replay(path / "replay.json", header, arm["journal_sha256"], rows),
    }
    if phase == "followup":
        summary["by_group"] = {
            label: {k: metrics[k] for k in fields} for label, metrics in arm["by_group"].items()
        }
    return summary, [report.Episode.model_validate(r) for r in rows]


def guard_outcomes(baseline: list[report.Episode], adaptive: list[report.Episode]) -> dict:
    """Track old guard stops even when the new strategy uses a different outcome label."""
    cases = [b for a, b in zip(baseline, adaptive, strict=True) if a.outcome == "guard_stop"]
    return {
        "episodes": len(cases),
        "adaptive_full_credit": sum(row.full_credit for row in cases),
        "adaptive_outcomes": dict(Counter(row.outcome for row in cases)),
    }


def validate_panels(phase: str) -> tuple[str, ...]:
    if phase not in PHASES:
        raise ValueError("unknown audit phase")
    prior = [c for p in ("smoke", "regression", "transfer") for c in panels26.PANELS[p]]
    fresh = panels26.PANELS["fresh27"]
    if {c["task"] for c in fresh}.intersection(c["task"] for c in prior):
        raise ValueError("fresh panel overlaps a prior template")
    if phase != "followup":
        return PANELS
    known = {c["task"] for c in prior + fresh}
    followup = panels26.PANELS["adapt27"]
    if {c["group"] for c in followup} != {"diagnostic", "holdout"} or any(
        (c["task"] in known) != (c["group"] == "diagnostic") for c in followup
    ):
        raise ValueError("invalid diagnostic or holdout templates")
    if {c["seed"] for c in followup}.intersection(c["seed"] for c in prior + fresh):
        raise ValueError("followup reuses prior seeds")
    return ("adapt27",)


def paired_summary(pair: dict, rows: dict, separate_groups: bool) -> dict:
    a, b = pair["a"], pair["b"]
    if separate_groups:
        # Report diagnostic and holdout independently. Each paired case has two runs.
        groups = {}
        for label, result in pair["by_group"].items():
            count = sum(result[k] for k in ("both", "a_only", "b_only", "neither"))
            groups[label] = {
                "paired_cases": count,
                "episodes": 2 * count,
                "full_credit_before": result["both"] + result["a_only"],
                "full_credit_after": result["both"] + result["b_only"],
                "delta_cases": result["b_only"] - result["a_only"],
                **result,
            }
        return {"a": a, "b": b, "by_group": groups}
    keys = ("a", "b", "both", "a_only", "b_only", "neither", "delta_pp")
    return {
        **{k: pair[k] for k in keys},
        "old_guard_stops": guard_outcomes(rows[a], rows[b]),
    }


def audit(root: Path, phase: str = "current") -> tuple[dict, dict]:
    """Use compare26 to validate full paired inputs, protocol hashes and reward accounting."""
    details, panels, digests = {}, {}, {}
    runs, reused = [], []
    for panel in validate_panels(phase):
        paths = {}
        for folder, model in MODELS.items():
            for strategy in STRATEGIES:
                use_patch = phase == "postcheck" and strategy == "adaptive"
                base = root / "postcheck" if use_patch else root
                paths[model, strategy] = base / folder / panel / strategy
        comparison = compare26.compare(list(paths.values()))
        details[panel] = comparison
        arms, rows = {}, {}
        for (model, strategy), path in paths.items():
            key = f"{model}/{strategy}"
            arm = comparison["arms"].get(key)
            if not arm or digests.setdefault(model, arm["digest"]) != arm["digest"]:
                raise ValueError(f"missing arm or different model digest in {path}")
            arms[key], rows[key] = check_run(path, model, panel, strategy, arm, phase)
            runs.append(arms[key])
            if phase == "postcheck" and strategy == "full":
                reused.append(arms[key])
        pairs = [
            paired_summary(pair, rows, phase == "followup")
            for pair in comparison["pairs"]
            if pair["a"].rsplit("/", 1)[0] == pair["b"].rsplit("/", 1)[0]
        ]
        panels[panel] = {
            "episodes": comparison["episodes"],
            "distinct_initial_inputs": comparison["distinct_initial_inputs"],
            "arms": arms,
            "pairs": pairs,
        }
    if len(set(digests.values())) != len(MODELS):
        raise ValueError("the model tags must identify distinct weights")
    totals = {
        k: sum(row[k] for row in runs)
        for k in (
            "episodes",
            "model_calls",
            "executed_actions",
            "exact_matches",
            "matching_verdicts",
        )
    }
    if phase == "postcheck":
        for key in list(totals):
            reused_count = sum(row[key] for row in reused)
            totals["reused_baseline_" + key] = reused_count
            totals["new_" + key] = totals[key] - reused_count
    return {"phase": phase, "totals": totals, "model_digests": digests, "panels": panels}, details


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("root", type=Path)
    parser.add_argument("--phase", choices=PHASES, default="current")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--details", type=Path, help="also save full per-panel comparisons")
    args = parser.parse_args()
    try:
        summary, details = audit(args.root, args.phase)
        files = {args.output.resolve(): summary}
        if args.details:
            for panel, result in details.items():
                target = (args.details / f"{panel}.json").resolve()
                if target in files:
                    parser.error("output collides with panel details")
                files[target] = result
        if any(path.exists() for path in files):
            parser.error("choose new output files")
        for path, result in files.items():
            path.parent.mkdir(exist_ok=True, parents=True)
            trace.write_json(path, result)
    except (ValueError, TypeError, OSError, KeyError) as exc:
        parser.error(str(exc))
    print(trace.canonical_json(summary["totals"]))


if __name__ == "__main__":
    main()
