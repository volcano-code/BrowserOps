"""Pair first-study and follow-up records without counting reused controls twice."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from browserops_agent import trace
from evals.miniwob import (
    audit28,
    audit29,
    audit30,
    cross30,
    follow30,
    hold30,
    replay30,
    report,
    retest30,
    variant30,
)

CONTROLS = ("grounded29", "agent30")
GROUPS = {
    "cross30": (*CONTROLS, "stateless30", "bound30"),
    "variant30": (*CONTROLS, "bound30"),
    "repair30": (*CONTROLS, "precision30"),
    "hold30": (*CONTROLS, "precision30"),
}


def supplemental(directory: Path, panel: str, strategy: str, study: dict):
    cross = panel in follow30.ARMS
    module = follow30 if cross else retest30
    header, digest, rows = module.read(directory)
    audit30.check_protocol(header, panel, strategy)
    for keys, block in ((audit28.MODEL_KEYS, "models"), (audit30.VERSIONS, "versions")):
        audit30.require(
            {k: header[k] for k in keys} == study[block], "different model or environment"
        )
    audit30.require(header["limit"] == 14 and header["workers"] == 1, "different budget")
    evidence = json.loads((directory / "replay.json").read_text())
    checks = replay30.summary(header, digest, rows, evidence["cases"])
    audit30.require(
        trace.canonical_json(evidence) == trace.canonical_json(checks), "replay mismatch"
    )
    result = []
    for r, item in zip(rows, checks["cases"], strict=True):
        ep = report.Episode.model_validate(r)
        metrics = audit30.case_metrics(r, ep, strategy, "supplement", item)
        if cross:
            fixture = cross30 if panel == "cross30" else variant30
            metrics.update(audit30.host_metrics(r, ep, fixture))
        metrics.update(
            goal=r["goal"],
            initial_image_sha256=r["initial_image_sha256"],
            initial_page_sha256=hashlib.sha256(r["frames"][0]["page"].encode()).hexdigest(),
        )
        result.append(metrics)
    return result


def results(root: Path):
    study = audit30.audit(root)
    panels = {}
    added = []
    for panel, strategies in GROUPS.items():
        declared = follow30.fixture(panel).CASES if panel in follow30.ARMS else hold30.cases(panel)
        cases = [dict(**case, arms={}) for case in declared]
        metrics = {}
        for arm in strategies:
            if panel in {"cross30", "repair30"} and arm != strategies[-1]:
                name = "cross30" if panel == "cross30" else "fresh30"
                old = {
                    (r["task"], r["seed"]): r["arms"][arm] for r in study["panels"][name]["cases"]
                }
                rows = [old[(case["task"], case["seed"])] for case in cases]
            else:
                rows = supplemental(root / "post" / panel / arm, panel, arm, study)
                added.extend(rows)
            for case, r in zip(cases, rows, strict=True):
                case["arms"][arm] = r
                case.setdefault("goal", r["goal"])
                case.setdefault("initial_image_sha256", r["initial_image_sha256"])
            metrics[arm] = audit30.summarize(rows)
        pairs = []
        for arm in strategies[:-1]:
            pairs.append(audit30.paired(cases, arm, strategies[-1]))
        panels[panel] = dict(cases=cases, arms=metrics, pairs=pairs, episodes=len(cases))
    original = [
        a for group in study["panels"].values() for c in group["cases"] for a in c["arms"].values()
    ]
    return {
        "panels": panels,
        "added": audit30.summarize(added),
        "all_unique_runs": audit30.summarize(original + added),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--csv", type=Path, required=True)
    args = parser.parse_args()
    if args.csv.exists() or args.output.exists() or args.csv.resolve() == args.output.resolve():
        parser.error("choose new output paths")
    result = results(args.root)
    audit29.export_csv(args.csv, result)
    trace.write_json(args.output, result)
    for panel, group in result["panels"].items():
        print(panel, group["episodes"], {k: v["full_credit"] for k, v in group["arms"].items()})


if __name__ == "__main__":
    main()
