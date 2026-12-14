"""Explicit real-model parsing followed by a separate, model-free browser grading pass."""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any

from browserops_agent.budget import BatchBudget
from browserops_agent.evaluation import _code_provenance
from browserops_agent.gateway import (
    GatewayConfig,
    GatewayError,
    OpenAICompatibleGateway,
    without_model_api_key,
)
from browserops_agent.intent import INTENT_PROMPT, IntentError, request_intent
from browserops_agent.trace import canonical_json, write_json

from .scoring import Split, load_requests, score_predictions


def _digest(data: str) -> str:
    return hashlib.sha256(data.encode()).hexdigest()


async def predict(
    requests: dict[str, str], gateway: OpenAICompatibleGateway, budget: BatchBudget, output: Path,
    split: Split = "development",
) -> dict[str, dict[str, Any]]:
    """One model call per case, no grader, no cross-case messages, no implicit retries."""
    output.mkdir(parents=True, exist_ok=False)
    cfg = gateway.config
    cap = min(cfg.max_output_tokens, 1024)
    manifest = {
        "split": split, "model": cfg.model, "protocol": cfg.protocol,
        "format": cfg.response_format, "output_limit": cap, "code": _code_provenance(),
        "schedule": list(requests), "request_hash": _digest(canonical_json(requests)),
        "prompt_hash": _digest(INTENT_PROMPT), "budget": budget.policy(),
        "context_tokens": cfg.context_tokens if cfg.protocol == "ollama" else None,
    }
    write_json(output / "manifest.json", manifest)
    records: dict[str, dict[str, Any]] = {
        key: {"action": "error", "status": "not_run", "goal": None} for key in requests
    }

    def checkpoint() -> None:
        write_json(output / "predictions.json", records)
        write_json(output / "usage.json", budget.snapshot())

    checkpoint()
    for key, instruction in requests.items():
        start = time.monotonic()
        record = records[key]
        try:
            budget.reserve(cap)
            record["status"] = "requested"
            try:
                decision, reply = await request_intent(instruction, gateway)
            except (IntentError, GatewayError) as exc:
                if exc.usage is not None:
                    model = exc.model if isinstance(exc, IntentError) else None
                    record.update(model=model, usage=asdict(exc.usage))
                    budget.settle(exc.usage)
                raise
            record.update(model=reply.model, usage=asdict(reply.usage))
            budget.settle(reply.usage)
            record.update(decision.model_dump(mode="json"), status="parsed",
                          model_goal=json.loads(reply.content)["goal"],
                          ticket_adjustment=decision.ticket_adjustment,
                          priority_adjustment=decision.priority_adjustment,
                          guard_reason=decision.guard_reason,
                          day_adjustment=decision.day_adjustment,
                          model_action="execute" if decision.guard_reason
                          else decision.action)
        except (IntentError, GatewayError) as exc:
            if record["status"] == "requested":
                record["status"] = "failed"
            record["error_code"] = exc.code
        finally:
            record["seconds"] = round(time.monotonic() - start, 6)
            budget.close_attempt()
            checkpoint()
        if budget.stop_code:
            for pending in records.values():
                if pending["status"] == "not_run":
                    pending["error_code"] = budget.stop_code
            checkpoint()
            break
    return records


async def run(output: Path, limits: list[int], split: Split = "development") -> int:
    config = GatewayConfig.from_env()
    budget = BatchBudget(config, *limits)
    with without_model_api_key():
        await predict(load_requests(split), OpenAICompatibleGateway(config), budget, output, split)
        # Grade the immutable snapshot from disk. No grader feedback enters the parser.
        frozen = (output / "predictions.json").read_text(encoding="utf-8")
        report = await score_predictions(json.loads(frozen), output / "grading", split=split)
        summary = {
            "predictions_sha256": _digest(frozen), "usage": budget.snapshot(),
            "summary": report["summary"], "execution_provider": "fixture",
            "model_stage": "intent_only",
        }
        write_json(output / "summary.json", summary)
        print(json.dumps(summary, indent=2))
        return 1 if budget.stop_code else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split", choices=["development", "held_out"], default="development")
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--provider", choices=["compatible"], required=True)
    parser.add_argument("--batch-budget", required=True, type=int, nargs=4,
                        metavar=("CALLS", "TOKENS", "MICRO_USD", "INPUT_RESERVE"))
    args = parser.parse_args()
    try:
        return asyncio.run(run(args.output, args.batch_budget, args.split))
    except GatewayError as exc:
        parser.error(exc.code)
    except (ValueError, OSError):
        parser.error("invalid inputs or unavailable evaluation directory")


if __name__ == "__main__":
    raise SystemExit(main())
