"""R23 paired evaluation. Only the input script is available to this runner."""

import argparse
import asyncio
import json
import re
from pathlib import Path

from browserops_agent.gateway import without_model_api_key
from browserops_agent.trace import write_json
from browserops_agent.webflow import run_flow

from .protocol import MODELS, sha
from .site import BenchServer


def inputs(path: Path) -> list[dict]:
    cases = json.loads(path.read_bytes())
    if not cases or len({c["id"] for c in cases}) != len(cases):
        raise ValueError("empty or duplicate case")
    for c in cases:
        if (
            set(c) != {"id", "text", "answer", "confirm", "variant", "rename"}
            or not re.fullmatch("[A-Z][0-9]{2}", c["id"])
            or type(c["confirm"]) is not bool
            or c["variant"] not in {"classic", "columns", "load", "drift", "transfer", "gap"}
            or bool(c["rename"]) != (c["variant"] == "transfer")
        ):
            raise ValueError("invalid public inputs")
    return cases


def layout_headers(c: dict) -> dict:
    return {
        "x-layout": c["variant"],
        "x-run": c["id"],
        "x-presentation": json.dumps(c["rename"], ensure_ascii=True),
    }


async def run(path: Path, directory: Path, model: str):
    cases = inputs(path)
    directory.mkdir(parents=True, exist_ok=False)
    write_json(
        directory / "plan.json",
        dict(inputs=sha(path.read_bytes()), model=model, ids=[c["id"] for c in cases]),
    )
    with BenchServer(directory / "journey") as site:
        for case in cases:
            folder = directory / case["id"]
            try:
                result = await run_flow(
                    folder,
                    case["text"],
                    model,
                    task_id=case["id"],
                    fixture=site,
                    headers=layout_headers(case),
                    confirm=lambda _, c=case: c["confirm"],
                    clarify=lambda _, c=case: c["answer"],
                )
                print(case["id"], result["status"], result["failure"], result["pages"], flush=True)
            except Exception as exc:
                folder.mkdir(exist_ok=True)
                write_json(folder / "harness-error.json", dict(error=type(exc).__name__))
                print(case["id"], "harness_error", type(exc).__name__, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inputs", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("model", choices=MODELS)
    args = parser.parse_args()
    with without_model_api_key():
        asyncio.run(run(args.inputs, args.output, MODELS[args.model]))
