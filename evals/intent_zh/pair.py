"""Run a budgeted local Ollama selector on frozen Chinese predictions."""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
from pathlib import Path
from typing import Any

from browserops_agent.budget import BatchBudget
from browserops_agent.gateway import (
    GatewayConfig,
    GatewayError,
    OpenAICompatibleGateway,
    _reject_constant,
    _unique_object,
    without_model_api_key,
)
from browserops_agent.trace import canonical_json, write_json

from .scoring import Split, load_requests, score_predictions


def _object(raw: bytes) -> dict[str, Any]:
    value = json.loads(raw, object_pairs_hook=_unique_object, parse_constant=_reject_constant)
    if not isinstance(value, dict):
        raise ValueError("expected an object")
    return value


def _load(
    source: Path, split: Split = "development",
) -> tuple[dict[str, dict], dict[str, Any]]:
    """Reject interrupted, partially metered and mismatched populations before any calls."""
    requests = load_requests(split)
    summary = _object((source / "summary.json").read_bytes())
    manifest = _object((source / "manifest.json").read_bytes())
    usage = _object((source / "usage.json").read_bytes())
    baseline = _object((source / "grading/report.json").read_bytes())
    frozen = (source / "predictions.json").read_bytes()
    records = _object(frozen)
    if (
        summary["model_stage"] != "intent_only" or summary["execution_provider"] != "fixture"
        or summary["predictions_sha256"] != hashlib.sha256(frozen).hexdigest()
        or summary["summary"] != baseline["summary"] or summary["summary"]["total"] != len(requests)
        or manifest["split"] != split or baseline.get("split", "development") != split
        or manifest["schedule"] != list(requests)
        or manifest["request_hash"] != hashlib.sha256(canonical_json(requests).encode()).hexdigest()
        or records.keys() != requests.keys()
        or summary["usage"] != usage or usage["usage_complete"] is not True
        or usage["stop_code"] is not None or usage["requests"] != len(requests)
    ):
        raise ValueError("incomplete or mismatched source")
    tokens = 0
    for row in records.values():
        if row["status"] not in ("parsed", "failed") or (
            (row["status"] == "failed") != (row["action"] == "error")
        ):
            raise ValueError("missing final decision")
        for name in ("input_tokens", "output_tokens"):
            count = row["usage"][name]
            if type(count) is not int or count < 0:
                raise ValueError("missing source usage")
            tokens += count
    if tokens != usage["reported_tokens"]:
        raise ValueError("inconsistent source usage")
    return records, summary


async def run(
    source: Path, output: Path, limits: list[int], split: Split = "development",
) -> int:
    config = GatewayConfig.from_env()
    if config.protocol != "ollama":
        raise ValueError("local Ollama selector required")
    budget = BatchBudget(config, *limits)
    with without_model_api_key():
        predictions, baseline = _load(source, split)
        report = await score_predictions(
            predictions, output, gateway=OpenAICompatibleGateway(config),
            budget=budget, split=split,
        )
        summary = {
            "split": split, "model_stage": "selection_only", "execution_provider": "compatible",
            "decision_mode": "select", "model": config.model, "protocol": config.protocol,
            "predictions_sha256": baseline["predictions_sha256"],
            "intent_usage": baseline["usage"], "fixture_summary": baseline["summary"],
            "usage": budget.snapshot(), "budget": budget.policy(), "summary": report["summary"],
        }
        write_json(output / "summary.json", summary)
        print(json.dumps(summary, indent=2))
        return 1 if budget.stop_code else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--split", choices=["development", "held_out"], default="development")
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--batch-budget", required=True, type=int, nargs=4,
                        metavar=("CALLS", "TOKENS", "MICRO_USD", "INPUT_RESERVE"))
    args = parser.parse_args()
    try:
        return asyncio.run(run(args.source, args.output, args.batch_budget, args.split))
    except GatewayError as exc:
        parser.error(exc.code)
    except (ValueError, OSError, KeyError, TypeError, RecursionError):
        parser.error("expected a complete source, fresh output and local Ollama configuration")


if __name__ == "__main__":
    raise SystemExit(main())
