"""Score one real Chinese interpretation per input separately from webpage execution."""

import argparse
import asyncio
import json
from dataclasses import asdict
from pathlib import Path

from browserops_agent.gateway import GatewayConfig, GatewayError, OpenAICompatibleGateway
from browserops_agent.intent import IntentError, request_intent
from browserops_agent.trace import write_json

from .protocol import MODELS, load, sha


async def parse(path: Path, output: Path, model: str):
    data = load(path)
    cases = {c["task"]["task_id"]: c["task"]["instruction"] for c in data["cases"]}
    cases.update({c["id"]: c["instruction"] for c in data["nonqueries"]})
    # Expected actions and SQL rows never enter this call.
    output.mkdir(parents=True, exist_ok=False)
    gateway = OpenAICompatibleGateway(
        GatewayConfig(
            base_url="http://127.0.0.1:11434",
            protocol="ollama",
            model=model,
            response_format="json_object",
            timeout_seconds=90,
            max_output_tokens=1024,
        )
    )
    write_json(
        output / "plan.json",
        {"model": model, "suite": sha(path.read_bytes()), "order": list(cases)},
    )
    for key, text in cases.items():
        try:
            decision, reply = await request_intent(text, gateway)
            row = {
                **decision.model_dump(),
                "raw": json.loads(reply.content),
                "usage": asdict(reply.usage),
            }
        except (IntentError, GatewayError) as exc:
            row = {
                "action": "error",
                "goal": None,
                "error": exc.code,
                "usage": asdict(exc.usage) if exc.usage else None,
            }
        write_json(output / f"{key}.json", row)


if __name__ == "__main__":
    args = argparse.ArgumentParser()
    args.add_argument("suite", type=Path)
    args.add_argument("output", type=Path)
    args.add_argument("model", choices=MODELS)
    a = args.parse_args()
    asyncio.run(parse(a.suite, a.output, MODELS[a.model]))
