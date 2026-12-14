"""Use one immutable intent population and the same browser adapter for all arms."""
import json

import pytest

from evals.intent_zh import scoring
from evals.intent_zh.compare import load_population, run_comparison


def test_external_plan_validation_precedes_any_inference(tmp_path):
    for name in ("requests.zh.jsonl", "grader-key.zh.jsonl"):
        (tmp_path / name).write_bytes((scoring.DATA / name).read_bytes())
    with pytest.raises(ValueError):
        load_population("held_out", tmp_path)


@pytest.mark.browser
async def test_shared_intents_and_fixed_assembly_against_mock_ollama(tmp_path, monkeypatch):
    from dataclasses import replace

    import httpx

    from browserops_agent.gateway import GatewayConfig, OpenAICompatibleGateway

    seen = []

    def handle(request):
        body = json.loads(request.content)
        data = json.loads(body["messages"][-1]["content"])
        assert not any(k in data for k in ("id", "gold_goal", "expected_action"))
        seen.append(data)
        if "goal" in data:
            assert isinstance(body["format"], dict)
            assert body["format"]["properties"]["action"]["anyOf"]
            if data["observations"]:
                answer = {"action": {"name": "finish"}}
            else:
                answer = {"action": {"name": "crm.get_customer", "customer_id": "CUST-0016"}}
        elif data["instruction"] == scoring.load_requests()["J38"]:
            assert body["format"] == "json"
            answer = {"action": "execute", "message": "", "missing_fields": [],
                      "goal": {"kind": "customer_lookup", "customer_id": "CUST-0016"}}
        else:
            answer = {"action": "refuse", "goal": None, "message": "只读。", "missing_fields": []}
        return httpx.Response(200, json={
            "model": "offline", "done": True, "done_reason": "stop",
            "prompt_eval_count": 5, "eval_count": 3,
            "message": {"role": "assistant", "content": json.dumps(answer)},
        })

    config = GatewayConfig(base_url="http://127.0.0.1:9", model="offline", protocol="ollama",
                           max_output_tokens=512, input_price_per_million=0,
                           output_price_per_million=0)
    gateway = OpenAICompatibleGateway(config, transport=httpx.MockTransport(handle))
    dest = tmp_path / "abc"
    selector = OpenAICompatibleGateway(
        replace(config, response_format="json_schema"), transport=httpx.MockTransport(handle),
    )
    summary = await run_comparison(gateway, dest, "development", None, selector=selector)
    assert len(seen) == 22
    assert summary["calls"] == 22 and summary["tokens"] == 176
    assert summary["arms"]["B"]["end_to_end_verified"] == 1
    assert summary["arms"]["C"]["end_to_end_verified"] == 1
    assert summary["arms"]["A"]["expected_queries"] == 14
    for arm in "ABC":
        run = json.loads((dest / arm / "execution/report.json").read_text())
        assert run["decision_mode"] == "select" and run["dataset_integrity"]["passed"]
        assert run["provider"] == ("compatible" if arm == "C" else "fixture")
    with pytest.raises(FileExistsError):
        await run_comparison(gateway, dest, "development", None)
    assert len(seen) == 22
