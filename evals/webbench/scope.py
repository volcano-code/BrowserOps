"""Re-run the standalone Chinese scope test from a local, frozen input list."""

import argparse
import asyncio
import json
from pathlib import Path

from browserops_agent.gateway import (
    GatewayConfig,
    GatewayError,
    OpenAICompatibleGateway,
    without_model_api_key,
)
from browserops_agent.intent import IntentError, request_intent
from browserops_agent.trace import write_json

from .protocol import MODELS, sha


async def evaluate(source: Path, output: Path):
    inputs = source.read_bytes()
    cases = json.loads(inputs)
    if not cases or len({c["id"] for c in cases}) != len(cases):
        raise ValueError("require unique, nonempty input cases")
    output.mkdir(parents=True, exist_ok=False)
    (output / "inputs.json").write_bytes(inputs)
    write_json(output / "plan.json", dict(digest=sha(inputs), models=MODELS))
    for key, tag in MODELS.items():
        model = OpenAICompatibleGateway(
            GatewayConfig(
                base_url="http://127.0.0.1:11434",
                model=tag,
                protocol="ollama",
                response_format="json_object",
                timeout_seconds=90,
                max_output_tokens=1024,
            )
        )
        rows = []
        for case in cases:
            try:
                result, reply = await request_intent(case["text"], model)
                row = {
                    **result.model_dump(),
                    "raw": json.loads(reply.content),
                    "reason": result.guard_reason,
                }
            except (IntentError, GatewayError) as exc:
                row = {"action": "error", "goal": None, "reason": exc.code}
            row["match"] = row["action"] == case["action"] and row["goal"] == case["goal"]
            rows.append(dict(id=case["id"], **row))
            write_json(output / (key + ".json"), rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    with without_model_api_key():
        asyncio.run(evaluate(args.source, args.output))
