"""Local held-out control grounding evaluation against a frozen task file."""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path

from playwright.async_api import async_playwright

from browserops_agent.contracts import AgentTask
from browserops_agent.gateway import GatewayConfig, OpenAICompatibleGateway, without_model_api_key
from browserops_agent.grounding import Grounder, Resolver, TextResolver
from browserops_agent.trace import verify_journal, write_json

from .protocol import MODELS, load, sha
from .run import attempt
from .site import BenchServer


async def evaluate(
    suite: Path, out: Path, arm: str, resolver: Resolver | None, *, regression=False
):
    if regression:
        cases = [dict(c, kind=c["variant"]) for c in load(suite)["cases"]]
    else:
        cases = json.loads(suite.read_text(encoding="utf8"))
    if len({c["task"]["task_id"] for c in cases}) != len(cases):
        raise ValueError("duplicate task")
    out.mkdir(parents=True, exist_ok=False)
    write_json(
        out / "plan.json",
        dict(
            suite=sha(suite.read_bytes()),
            arm=arm,
            regression=regression,
            ids=[c["task"]["task_id"] for c in cases],
        ),
    )
    rows = []
    with BenchServer(out / ("heldout" if regression else "transfer")) as server:
        async with async_playwright() as driver:
            browser = await driver.chromium.launch()
            try:
                for c in cases:
                    task = AgentTask.model_validate(c["task"])
                    folder = out / task.task_id
                    folder.mkdir()
                    kind = c["kind"]
                    grounder = Grounder(resolver, folder, capture=True) if resolver else None
                    result = await attempt(
                        browser,
                        server,
                        folder,
                        "rules",
                        task,
                        kind if regression else "transfer",
                        kind == "gap",
                        grounder=grounder,
                        presentation=c.get("rename"),
                    )
                    if not result["changed"]:
                        raise ValueError(f"fixture did not change {task.task_id}")
                    if grounder:
                        trace = verify_journal(folder / "grounding/events.jsonl")
                        if trace[-1]["sha256"] != result["grounding"]["trace_sha256"]:
                            raise ValueError("bad grounding trace")
                    if kind == "ambiguous":
                        reason = result["failure"]
                        result["outcome"] = (
                            "correct_stop"
                            if reason
                            in {
                                "ambiguous_controls",
                                "invalid_column_set",
                                "no_unique_match",
                                "unexpected_page_data",
                            }
                            and not result["actual"]
                            and result["outcome"] == "failed"
                            else "wrong_completion"
                            if result["actual"]
                            else "other_failure"
                        )
                    result.update(id=task.task_id, arm=arm, kind=kind)
                    rows.append(result)
                    write_json(out / "results.json", rows)
                    print(task.task_id, kind, result["outcome"], result["failure"], flush=True)
            finally:
                await browser.close()


async def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("suite", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("arm", choices=["rules", "qwen", "llama", "text", "vision", "joint"])
    p.add_argument("--regression", action="store_true")
    p.add_argument("--worker-python", type=Path)
    p.add_argument("--weights", type=Path)
    p.add_argument("--device", choices=["cpu", "cuda"], default="cpu")
    args = p.parse_args()
    resolver: Resolver | None = None
    if args.arm in MODELS:
        resolver = TextResolver(
            OpenAICompatibleGateway(
                GatewayConfig(
                    base_url="http://127.0.0.1:11434",
                    protocol="ollama",
                    model=MODELS[args.arm],
                    response_format="json_schema",
                    max_output_tokens=128,
                    timeout_seconds=90,
                )
            )
        )
    elif args.arm != "rules":
        from .vision import VisualModel

        if not args.worker_python or not args.weights:
            p.error("visual comparisons require --weights and --worker-python")
        async with VisualModel(args.worker_python, args.weights, args.device, args.arm) as vl:
            await evaluate(args.suite, args.output, args.arm, vl, regression=args.regression)
        return
    await evaluate(args.suite, args.output, args.arm, resolver, regression=args.regression)


if __name__ == "__main__":
    with without_model_api_key():
        asyncio.run(main())
