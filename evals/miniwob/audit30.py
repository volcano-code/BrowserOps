"""Offline R30 audit. Preserve all episodes, pair only identical initial inputs.

A is the named control and B is agent30. Choice counts exclude 'stop' and
count R29 (operation, control) combinations versus R30 semantic tool options.
Missing raw rewards are reported and excluded from the observed raw mean.
"""

from __future__ import annotations

import argparse
import hashlib
from collections import Counter
from pathlib import Path
from statistics import mean

from browserops_agent import trace
from evals.miniwob import (
    audit28,
    audit29,
    cross30,
    panels30,
    replay30,
    report,
)

REFERENCE = "agent30"
BASE = "grounded29"
VERSIONS = ("python", "chromium", "packages", "ollama", "vision_ollama")
COUNTS = (
    "steps",
    "executed_actions",
    "action_errors",
    "model_calls",
    "model_errors",
    "invalid_proposals",
    "vision_calls",
    "vision_errors",
    "total_calls",
    "single_option_calls",
    "multi_option_calls",
    "single_fixed_calls",
    "free_text_calls",
    "queued_steps",
    "frames",
    "reached_second",
    "reached_third",
    "storage_isolated",
    "three_site_isolation_checks",
    "ordered",
    "source_match",
    "receipt_match",
    "submitted_fields",
    "correct_fields",
    "expected_fields",
    "visited_origins",
    "documents",
    "long_completions",
)


def require(value: object, reason: str) -> None:
    if not value:
        raise ValueError(reason)


def check_protocol(header: dict, panel: str, arm: str) -> None:
    require(header["panel"] == panel and header["strategy"] == arm, "wrong study arm")
    require(all(header[k] for k in VERSIONS), "missing version")
    require(
        set(header["packages"])
        == {
            "browsergym-core",
            "browsergym-miniwob",
            "gymnasium",
            "playwright",
            "numpy",
            "pillow",
            "httpx",
            "pydantic",
        }
        and all(header["packages"].values()),
        "missing package versions",
    )


def host_metrics(row: dict, ep: report.Episode, fixture=cross30) -> dict:
    host = row["host"]
    origins = host["origins"]
    submitted = host["submitted"]
    expected = fixture.workflow(ep.task, ep.seed).expected
    correct = [
        {
            key: i < len(submitted) and submitted[i].get(key) == value
            for key, value in values.items()
        }
        for i, values in enumerate(expected)
    ]
    require(
        origins
        and all(o in cross30.ORIGINS for o in origins)
        and host["correct"] == correct
        and host["success"] is ep.full_credit,
        "inconsistent host outcome",
    )
    flags = ("storage_isolated", "ordered", "source_match", "receipt_match")
    require(all(type(host[k]) is bool for k in flags), "invalid host flag")
    if ep.full_credit:
        require(
            all(host[k] for k in flags)
            and submitted == expected
            and origins == list(cross30.ORIGINS)
            and host["documents"] == len(cross30.METHODS),
            "unverified cross-site completion",
        )
    return dict(
        reached_second=int(cross30.SERVICE in origins),
        three_site_isolation_checks=int(len(set(origins)) == 3 and host["storage_isolated"]),
        reached_third=int(cross30.ARCHIVE in origins),
        visited_origins=len(set(origins)),
        documents=host["documents"],
        correct_fields=sum(sum(d.values()) for d in correct),
        submitted_fields=sum(map(len, submitted)),
        expected_fields=sum(map(len, expected)),
        **{k: int(host[k]) for k in flags},
    )


def decision_counts(steps: list[dict], arm: str) -> tuple[list[int], int]:
    """Validate dispatches even on delayed actions and count choices only at calls."""
    counts = []
    free = 0
    for s in steps:
        if not s["model_call"]:
            require(not s["input_tokens"] and not s["output_tokens"], "queued action charged")
            continue
        if arm == BASE:
            counts.append(sum(len(set(ids)) for ids in s["scope"].values()))
            free += int(any(s["scope"].get(k) for k in ("fill", "select_option")))
        else:
            options = s["options"]
            require("stop" not in options, "stop counted twice")
            counts.append(len(options))
            free += int(any(not item["commands"] for item in options.values()))
    require(all(n > 0 for n in counts), "empty choice set")
    return counts, free


def case_metrics(row: dict, ep: report.Episode, arm: str, panel: str, check: dict) -> dict:
    steps = row["steps"]
    frames = row["frames"]
    counts, free = decision_counts(steps, arm)
    images = [s for s in steps if "image_sha256" in s]
    cursor = len(frames) - 1
    require((check["task"], check["seed"]) == (ep.task, ep.seed), "different replay case")
    gateway_errors = int(ep.outcome.startswith("gateway_"))
    require(
        sum(s["model_call"] and "reply" not in s for s in steps) == gateway_errors,
        "missing gateway result",
    )
    metrics = {
        "full_credit": ep.full_credit,
        "success": ep.success,
        "raw_reward": ep.raw_reward,
        "positive_partial": ep.success and not ep.full_credit,
        "outcome": ep.outcome,
        "elapsed_s": ep.elapsed_s,
        "steps": len(steps),
        "executed_actions": cursor,
        "long_completions": int(ep.full_credit and cursor > 6),
        "frames": len(frames),
        "model_calls": len(counts),
        "vision_calls": len(images),
        "total_calls": len(images) + len(counts),
        "model_errors": gateway_errors,
        "invalid_proposals": sum(
            s.get("verify") == "invalid_proposal" or s.get("error") == "invalid_plan" for s in steps
        ),
        "vision_errors": sum(bool(s.get("vision_error")) for s in images),
        "action_errors": sum(bool(s.get("action_error")) for s in steps),
        "single_option_calls": counts.count(1),
        "multi_option_calls": sum(n > 1 for n in counts),
        "free_text_calls": free,
        "single_fixed_calls": sum(
            len(s["options"]) == 1 and bool(next(iter(s["options"].values()))["commands"])
            for s in steps
            if arm != BASE and s["model_call"]
        ),
        "queued_steps": len(steps) - len(counts),
        "option_counts": counts,
        "exact_match": not check["differences"],
        "verdict_match": check["verdict_match"],
        "differences": check["differences"],
        **{
            k: audit29.tokens(images if k.startswith("vision_") else steps, k)
            for k in audit29.COSTS
        },
    }
    if panel == "cross30":
        metrics.update(host_metrics(row, ep))
    return metrics


def summarize(rows: list[dict]) -> dict:
    n = len(rows)
    raw = [r["raw_reward"] for r in rows if r["raw_reward"] is not None]
    full = sum(r["full_credit"] for r in rows)
    positive = sum(r["success"] for r in rows)
    exact = sum(r["exact_match"] for r in rows)
    verdict = sum(r["verdict_match"] for r in rows)
    return {
        "episodes": n,
        "full_credit": full,
        "full_credit_rate": full / n,
        "successes": positive,
        "success_rate": positive / n,
        "positive_partial": positive - full,
        "failures": n - positive,
        "all_single_fixed_successes": sum(
            r["full_credit"]
            and r["model_calls"] > 0
            and r["model_calls"] == r["single_fixed_calls"]
            for r in rows
        ),
        "not_full": n - full,
        "raw_observed": len(raw),
        "raw_missing": n - len(raw),
        "mean_raw_reward": mean(raw) if raw else None,
        "mean_raw_zero_missing": sum(raw) / n,
        "outcomes": dict(Counter(r["outcome"] for r in rows)),
        "exact_matches": exact,
        "matching_verdicts": verdict,
        "exact_match_rate": exact / n,
        "verdict_match_rate": verdict / n,
        **{k: sum(r.get(k, 0) for r in rows) for k in COUNTS},
        **{k: audit29.tokens(rows, k) for k in audit29.COSTS},
    }


def check_arm(directory: Path, panel: str, arm: str) -> tuple[dict, list, dict, list]:
    # Replay verifier binds environment, source hashes, weights metadata,
    # proposals, actions, all frame PNGs, visual evidence and replay counters.
    result = replay30.verify(directory)
    events = trace.verify_journal(directory / "events.jsonl")
    header = events[0]["payload"]
    digest = result["journal_sha256"]
    if not isinstance(header, dict) or events[-1]["sha256"] != digest:
        raise ValueError("journal changed")
    check_protocol(header, panel, arm)
    episodes = []
    rows = []
    starts = []
    for event, check in zip(events[1:-1], result["cases"], strict=True):
        row = event["payload"]
        if not isinstance(row, dict):
            raise ValueError("invalid episode")
        ep = report.Episode.model_validate(row)
        episodes.append(ep)
        start = row["frames"][0]
        starts.append((ep.goal, start["page"], start["image"]))
        rows.append(case_metrics(row, ep, arm, panel, check))
    stats = summarize(rows)
    require(
        all(stats[k] == result[k] for k in ("exact_matches", "matching_verdicts")),
        "wrong replay counts",
    )
    for key in ("task", "group"):
        stats["by_" + key] = {
            name: summarize(
                [r for r, e in zip(rows, episodes, strict=True) if getattr(e, key) == name]
            )
            for name in dict.fromkeys(getattr(e, key) for e in episodes)
        }
    stats.update(protocol_sha256=header["protocol_sha256"], journal_sha256=digest)
    return header, starts, stats, rows


def paired(rows: list[dict], arm: str, reference: str = REFERENCE) -> dict:
    def ids(item):
        return {k: item[k] for k in ("task", "seed", "group")}

    matched = []
    misses = []
    for case in rows:
        a, b = (case["arms"][k] for k in (arm, reference))
        issues = [
            field
            for field in ("goal", "initial_page_sha256", "initial_image_sha256")
            if a[field] != b[field]
        ]
        if issues:
            misses.append({**ids(case), "differences": issues})
        else:
            matched.append(case)

    def hits(name):
        return {i for i, r in enumerate(matched) if r["arms"][name]["full_credit"]}

    left, right = hits(arm), hits(reference)
    n = len(matched)
    delta = len(right) - len(left)
    return dict(
        a=arm,
        b=reference,
        control=arm,
        paired=n,
        unpaired=misses,
        a_full_credit=len(left),
        b_full_credit=len(right),
        both=len(left & right),
        a_only=len(left - right),
        b_only=len(right - left),
        neither=n - len(left | right),
        ties=n - len(left ^ right),
        delta_full_credit=delta if n else None,
        delta_pp=round(100 * delta / n, 6) if n else None,
        a_only_cases=[ids(matched[i]) for i in sorted(left - right)],
        b_only_cases=[ids(matched[i]) for i in sorted(right - left)],
    )


def audit(root: Path) -> dict:
    models = versions = None
    panels = {}
    allrows = []
    for panel, arms in panels30.ARMS.items():
        actual = {d.parent.name for d in (root / panel).glob("*/events.jsonl")}
        require(actual == set(arms), f"unexpected or missing arm for {panel}")
        metrics = {}
        cases = [{**c, "arms": {}} for c in panels30.cases(panel)]
        inputs = None
        for arm in arms:
            h, starts, stats, rows = check_arm(root / panel / arm, panel, arm)
            weights = {k: h[k] for k in audit28.MODEL_KEYS}
            runtime = {k: h[k] for k in VERSIONS}
            if models is None:
                models, versions = weights, runtime
            require(models == weights and versions == runtime, "mixed weights or runtime")
            for case, row, start in zip(cases, rows, starts, strict=True):
                goal, page, image = start
                row.update(
                    goal=goal,
                    initial_image_sha256=image,
                    initial_page_sha256=hashlib.sha256(page.encode()).hexdigest(),
                )
                if inputs is None:
                    case.update(goal=goal, initial_image_sha256=image)
                case["arms"][arm] = row
            if inputs is None:
                inputs = starts
            metrics[arm] = stats
            allrows.extend(rows)
        pairs = []
        for arm in arms:
            if arm == REFERENCE:
                continue
            pair = paired(cases, arm)
            for key in ("task", "group"):
                pair["by_" + key] = {
                    k: paired([c for c in cases if c[key] == k], arm)
                    for k in dict.fromkeys(c[key] for c in cases)
                }
            pairs.append(pair)
        unpaired = [{"control": p["a"], **miss} for p in pairs for miss in p["unpaired"]]
        panels[panel] = dict(
            episodes=len(cases),
            distinct_initial_inputs=len(set(inputs or [])),
            arms=metrics,
            cases=cases,
            pairs=pairs,
            unpaired=unpaired,
        )
    return dict(
        models=models,
        versions=versions,
        reference=REFERENCE,
        panels=panels,
        totals=summarize(allrows),
    )


def export_csv(path: Path, result: dict) -> None:
    audit29.export_csv(path, result)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--csv", type=Path)
    args = parser.parse_args()
    if args.output.exists() or (
        args.csv and (args.csv.exists() or args.output.resolve() == args.csv.resolve())
    ):
        parser.error("choose distinct new output files")
    try:
        result = audit(args.root)
        if args.csv:
            export_csv(args.csv, result)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        trace.write_json(args.output, result)
    except (ValueError, KeyError, OSError, TypeError) as exc:
        parser.error(str(exc))
    print(trace.canonical_json(result["totals"]))


if __name__ == "__main__":
    main()
