"""Paired local evaluation. A and B share fixed read selection, B and C share intents."""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import re
import time
from collections import Counter
from dataclasses import replace
from pathlib import Path
from typing import Any

from browserops_agent.budget import BatchBudget
from browserops_agent.evaluation import _code_provenance
from browserops_agent.gateway import (
    GatewayConfig,
    GatewayError,
    OpenAICompatibleGateway,
    _unique_object,
    without_model_api_key,
)
from browserops_agent.intent import INTENT_PROMPT
from browserops_agent.selection import selector_prompt
from browserops_agent.trace import canonical_json, write_json

from .rules import parse_rules
from .runner import predict
from .scoring import _GOAL, DATASET, Split, _index, load_requests, score_population


def _sha(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _file(path: Path, digest: str) -> dict[str, dict[str, Any]]:
    raw = path.read_bytes()
    if _sha(raw) != digest:
        raise ValueError("changed population file")
    rows = {}
    for line in raw.splitlines():
        item = json.loads(line, object_pairs_hook=_unique_object)
        key = item.pop("id")
        if not re.fullmatch("[A-Z][0-9]{2}", key) or key in rows:
            raise ValueError("bad case identifier")
        rows[key] = item
    return rows


def load_population(
    split: Split, plan: Path | None, repeat: int = 0,
) -> tuple[dict[str, str], dict[str, dict], dict[str, Any]]:
    """Check the frozen local challenge before any calls, keeping labels off the wire."""
    if plan is None:
        if repeat != 0:
            raise ValueError("repeat selection requires a plan")
        return load_requests(split), _index("grader-key.zh.jsonl", split), {}
    if split != "held_out" or repeat not in (0, 1, 2) or not (plan / "plan.json").is_file():
        raise ValueError("invalid challenge configuration")
    spec = json.loads((plan / "plan.json").read_bytes(), object_pairs_hook=_unique_object)
    inputs = _file(plan / "requests.zh.jsonl", spec["requests_sha256"])
    labels = _file(plan / "grader-key.zh.jsonl", spec["labels_sha256"])
    repeats = spec["repeat_ids"]
    if (spec["dataset"] != DATASET or len(inputs) != 30 or inputs.keys() != labels.keys()
            or len(repeats) != 5 or len(set(repeats)) != 5 or not set(repeats) <= inputs.keys()):
        raise ValueError("invalid challenge population")
    requests = {}
    kinds: Counter[str] = Counter()
    actions: Counter[str] = Counter()
    for key, record in inputs.items():
        text = record.get("instruction")
        if set(record) != {"instruction"} or not isinstance(text, str) or not 0 < len(text) <= 4000:
            raise ValueError("invalid challenge text")
        requests[key] = text
        label = labels[key]
        action = label["expected_action"]
        actions[action] += 1
        if action == "execute":
            goal = _GOAL.validate_python(label["gold_goal"])
            if goal.model_fields_set != set(type(goal).model_fields):
                raise ValueError("implicit label parameters")
            kinds[goal.kind] += 1
        elif "gold_goal" in label or not label.get("rubric_zh"):
            raise ValueError("non-query needs a rubric and no goal")
    if (actions != {"execute": 20, "clarify": 5, "refuse": 3, "unsupported": 2}
            or len(kinds) != 5 or set(kinds.values()) != {4} or len(set(requests.values())) != 30):
        raise ValueError("unbalanced challenge")
    if repeat:
        requests = {k: requests[k] for k in repeats}
        labels = {k: labels[k] for k in repeats}
    return requests, labels, spec


async def run_comparison(
    gateway: OpenAICompatibleGateway, output: Path, split: Split,
    plan: Path | None, repeat: int = 0, *, selector: OpenAICompatibleGateway | None = None,
) -> dict[str, Any]:
    config = gateway.config
    selector = selector or gateway
    if (config.protocol != "ollama" or selector.config != replace(
        config, max_output_tokens=selector.config.max_output_tokens,
        response_format=selector.config.response_format,
    ) or config.input_price_per_million != 0 or config.output_price_per_million != 0):
        raise ValueError("one zero-priced local Ollama model required")
    requests, labels, spec = load_population(split, plan, repeat)
    output.mkdir(parents=True, exist_ok=False)
    n = len(requests)
    parsing = BatchBudget(config, n, n * 9216, 1, 8192)
    choosing = BatchBudget(selector.config, 4 * n, 4 * n * 4608, 1, 4096)
    prompt = selector_prompt(selector.config.response_format == "json_object")
    manifest = {
        "code": _code_provenance(), "split": split, "dataset": DATASET, "repeat": repeat,
        "plan": spec, "request_hash": _sha(canonical_json(requests).encode()),
        "label_hash": _sha(canonical_json(labels).encode()),
        "model": config.model, "intent_prompt": _sha(INTENT_PROMPT.encode()),
        "selector_prompt": _sha(prompt.encode()),
        "selector_format": selector.config.response_format,
        "intent_format": config.response_format,
        "budgets": {"intent": parsing.policy(), "selector": choosing.policy()},
    }
    write_json(output / "manifest.json", manifest)
    rules = {}
    for key, instruction in requests.items():
        start = time.monotonic()
        decision = parse_rules(instruction)
        rules[key] = {
            **decision.model_dump(mode="json"), "seconds": time.monotonic() - start,
        }
    write_json(output / "rules.json", rules)
    await predict(requests, gateway, parsing, output / "intent", split)
    frozen = (output / "intent/predictions.json").read_bytes()
    if parsing.stop_code:
        write_json(output / "stopped.json", {"phase": "intent", "usage": parsing.snapshot()})
        raise ValueError("incomplete intent metering")
    arms = {}
    for arm in "ABC":
        report = await score_population(
            rules if arm == "A" else json.loads(frozen), output / arm, requests, labels,
            split=split, gateway=selector if arm == "C" else None,
            budget=choosing if arm == "C" else None,
        )
        arms[arm] = report["summary"]
    usage = [parsing.snapshot(), choosing.snapshot()]
    summary = {
        "arms": arms, "predictions_sha256": _sha(frozen),
        "rules_sha256": _sha((output / "rules.json").read_bytes()),
        "intent": usage[0], "selection": usage[1],
        "calls": parsing.requests + choosing.requests,
        "tokens": sum(int(str(item["reported_tokens"])) for item in usage)
        if all(item["usage_complete"] for item in usage) else None,
        "day_adjustments": sum(
            r.get("day_adjustment") is not None for r in json.loads(frozen).values()
        ),
    }
    write_json(output / "summary.json", summary)
    if choosing.stop_code:
        raise ValueError("selector budget stopped")
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split", required=True, choices=["development", "held_out"])
    parser.add_argument("--plan", type=Path)
    parser.add_argument("--repeat", type=int, default=0, choices=[0, 1, 2])
    parser.add_argument("--selector-format", choices=["json_object", "json_schema"],
                        default="json_schema", help="Decoding for C only")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        config = GatewayConfig.from_env()
        with without_model_api_key():
            result = asyncio.run(run_comparison(
                OpenAICompatibleGateway(config), args.output, args.split, args.plan, args.repeat,
                selector=OpenAICompatibleGateway(replace(
                    config, max_output_tokens=min(512, config.max_output_tokens),
                    response_format=args.selector_format,
                )),
            ))
    except (OSError, KeyError, TypeError, ValueError, GatewayError):
        parser.error("check local model settings, plan, budget and fresh output directory")
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
