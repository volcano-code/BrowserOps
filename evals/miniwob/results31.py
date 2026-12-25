"""Pair WebMall and UI post-tests without pooling the reused primary controls."""

from __future__ import annotations

import argparse
from pathlib import Path

from browserops_agent import trace
from evals.miniwob import audit29, audit30, audit31, diag31, follow31, held31, replay31, screen31


def summarize(root: Path, primary: dict):
    panels = {}
    extra = []
    reused = {"review31": "mall31", "ui_repair": "workflow31"}
    for panel, registered in {
        **held31.CASES,
        **{k: screen31.cases(k) for k in screen31.ARMS},
    }.items():
        reference = "research31" if panel in held31.CASES else "progress31"
        reader = follow31 if panel in held31.CASES else diag31
        rows = [dict(**row, arms={}) for row in registered]
        stats = {}
        for name in ("plan31", reference):
            if panel in reused and name == "plan31":
                scores = primary["panels"][reused[panel]]
                replay31.check(
                    registered
                    == [{k: r[k] for k in ("task", "seed", "group")} for r in scores["cases"]],
                    "wrong reused controls",
                )
                values = [r["arms"][name] for r in scores["cases"]]
                stats[name] = scores["arms"][name]
            else:
                h, digest, values = reader.load_arm(root / "post" / panel / name)
                replay31.check((h["panel"], h["strategy"]) == (panel, name), "different arm")
                replay31.check(
                    {k: h[k] for k in primary["settings"]} == primary["settings"],
                    "different runtime",
                )
                stats[name] = dict(
                    **audit31.aggregate(values), journal=digest, protocol=h["protocol_sha256"]
                )
                extra.extend(values)
            for case, v in zip(rows, values, strict=True):
                case["arms"][name] = v
                case.setdefault("goal", v["goal"])
        pair = audit30.paired(rows, "plan31", reference)
        panels[panel] = dict(cases=rows, pairs=[pair], arms=stats)
    keys = (
        "full_credit",
        "actions",
        "model_calls",
        "vision_calls",
        "frames",
        "exact",
        "verdict",
        "reproduced_wins",
        "model_errors",
        "vision_errors",
        "action_errors",
        "invalid",
    )
    added = {key: sum(e[key] for e in extra) for key in keys}
    return {"panels": panels, "additional": dict(episodes=len(extra), **added)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--csv", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists() or args.csv.exists() or args.output.resolve() == args.csv.resolve():
        parser.error("choose new output paths")
    data = summarize(args.root, audit31.audit(args.root))
    audit29.export_csv(args.csv, data)
    trace.write_json(args.output, data)
    print(data["additional"])


if __name__ == "__main__":
    main()
