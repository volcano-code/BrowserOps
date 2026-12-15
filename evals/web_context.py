"""Reprice the exact same page states with a different history window on local Ollama."""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path

from browserops_agent.contracts import AgentTask
from browserops_agent.gateway import GatewayConfig, ModelGateway, OpenAICompatibleGateway
from browserops_agent.trace import verify_journal, write_json
from browserops_agent.webreact import PROMPT, PagePlanner


async def replay(source: Path, output: Path, model: str, gateway: ModelGateway) -> dict:
    report = json.loads((source / "report.json").read_text(encoding="utf8"))
    trace = verify_journal(source / "react" / "events.jsonl")
    recorded = report["planning"]
    start = trace[0]["payload"]
    if (
        not isinstance(start, dict)
        or start["prompt"] != PROMPT
        or report["selector"] != model
        or recorded["history"] != 2
        or report["status"] != "verified"
        or trace[-1]["sha256"] != recorded["trace_sha256"]
    ):
        raise ValueError("need a matching verified short-history run")
    requests = [e["payload"] for e in trace if e["event"] == "request"]
    decisions = [e["payload"] for e in trace if e["event"] == "decision"]
    if not decisions or decisions != recorded["steps"] or len(requests) != len(decisions):
        raise ValueError("incomplete page trace")
    output.mkdir(parents=True, exist_ok=False)
    planner = PagePlanner(AgentTask.model_validate(start["task"]), gateway, output, history=40)
    pairs = []
    for raw, step in zip(requests, recorded["steps"], strict=True):
        if not isinstance(raw, dict):
            raise ValueError("invalid recorded request")
        ctx = raw["context"]
        planner.completed = ctx["completed_tables"]
        planner.history = 2
        short, _ = planner.build_request(step["observation"], step["feedback"])
        if json.loads(short.messages[-1]["content"]) != ctx:
            raise ValueError("could not reproduce short prompt")
        planner.history = 40
        long, kept = planner.build_request(step["observation"], step["feedback"])
        reply = await gateway.complete(long)
        if reply.usage.input_tokens is None:
            raise ValueError("missing usage")
        pair = {
            "step": step["step"],
            "short_input": step["usage"]["input_tokens"],
            "long_input": reply.usage.input_tokens,
            "long_kept": kept,
            "original_action": step["action"],
            "alternative": json.loads(reply.content)["action"],
        }
        planner.journal.append("counterfactual", pair)
        pairs.append(pair)
        # Advance only with recorded decisions. No browser action is dispatched.
        planner.steps.append(step)
    planner.close("replayed")
    result = {
        "model": model,
        "source_sha256": recorded["trace_sha256"],
        "pairs": pairs,
        "short_input": sum(p["short_input"] for p in pairs),
        "long_input": sum(p["long_input"] for p in pairs),
    }
    write_json(output / "comparison.json", result)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--ollama", required=True)
    a = parser.parse_args()
    gateway = OpenAICompatibleGateway(
        GatewayConfig(
            base_url="http://127.0.0.1:11434",
            protocol="ollama",
            model=a.ollama,
            max_output_tokens=512,
            timeout_seconds=90,
            response_format="json_schema",
        )
    )
    r = asyncio.run(replay(a.source, a.output, a.ollama, gateway))
    print(r["model"], len(r["pairs"]), r["short_input"], r["long_input"])


if __name__ == "__main__":
    main()
