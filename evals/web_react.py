"""Local paired page-control checks. Scenarios share goals; this is a regression set."""

import argparse
import asyncio
import json
from pathlib import Path

from browserops_agent.gateway import without_model_api_key
from browserops_agent.trace import verify_journal, write_json
from browserops_agent.webdemo import export_replay, run_demo

SCENARIOS = {
    "classic": ("followup", "classic"),
    "adaptive": ("followup", "adaptive"),
    "drift": ("customers", "drift"),
    "transient": ("customers", "transient"),
    "mixed": ("followup", "mixed"),
    "gap": ("followup", "gap"),
    "empty": ("empty", "classic"),
    "overview": ("overview", "shifted"),
}


def classify(scenario: str, report: dict) -> str:
    if scenario == "gap":
        if report["status"] == "verified":
            return "wrong_completion"
        if (
            report["failure"] == "missing_next_page"
            and not report["results"]
            and not report["links"]
        ):
            return "correct_stop"
        return "other_failure"
    return "verified" if report["status"] == "verified" else "failed"


async def compare(output: Path, model: str) -> None:
    output.mkdir(parents=True, exist_ok=False)
    rows = []
    for case, (task, layout) in SCENARIOS.items():
        for mode in ["fixed", "rules", "react"] + (["long"] if case == "mixed" else []):
            target = output / case / mode
            use_model = mode in ("react", "long")
            report = await run_demo(
                target,
                task=task,
                layout=layout,
                model=model if use_model else None,
                react=use_model,
                recover=mode == "rules",
                history=40 if mode == "long" else 2,
            )
            export_replay(target, report)
            verify_journal(target / "events.jsonl")
            planning = report["planning"]
            if planning:
                trace = verify_journal(target / "react" / "events.jsonl")
                if trace[-1]["sha256"] != planning["trace_sha256"]:
                    raise ValueError("inconsistent page trace")
            row = {
                "case": case,
                "mode": mode,
                "outcome": classify(case, report),
                "count": len(report["results"]),
                "page_calls": planning["calls"] if planning else 0,
                **{
                    key: report[key]
                    for key in (
                        "task",
                        "layout",
                        "failure",
                        "pages",
                        "inference_calls",
                        "input_tokens",
                        "output_tokens",
                        "elapsed_seconds",
                    )
                },
            }
            print(json.dumps(row), flush=True)
            rows.append(row)
            write_json(output / "results.json", {"model": model, "runs": rows})


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--ollama", required=True)
    args = parser.parse_args()
    with without_model_api_key():
        asyncio.run(compare(args.output, args.ollama))


if __name__ == "__main__":
    main()
