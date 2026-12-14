"""The parser boundary must never see the evaluator's identifiers or answers."""
import json

import httpx
import pytest

from browserops_agent.budget import BatchBudget
from browserops_agent.gateway import GatewayConfig, OpenAICompatibleGateway
from evals.intent_zh.runner import predict


def fake(mode):
    seen = []

    def respond(request):
        data = json.loads(request.content)
        assert len(data["messages"]) == 2
        payload = json.loads(data["messages"][-1]["content"])
        assert set(payload) == {"instruction"}
        seen.append(payload["instruction"])
        if mode == "timeout":
            raise httpx.ReadTimeout("fake-secret", request=request)
        decision = {
            "action": "clarify", "goal": None, "missing_fields": ["customer_id"],
            "message": "请提供客户编号。",
        }
        if mode == "guess":
            decision = {
                "action": "execute",
                "goal": {"kind": "customer_lookup", "customer_id": "CUST-0293"},
                "message": "", "missing_fields": [],
            }
        content = json.dumps(decision) if mode != "invalid" else "bad:fake-secret"
        return httpx.Response(200, json={
            "choices": [{"finish_reason": "stop", "message": {"content": content}}],
            "usage": None if mode == "missing" else {"prompt_tokens": 5, "completion_tokens": 2},
        })

    cfg = GatewayConfig(base_url="http://localhost:9/v1", model="test", api_key="fake-secret",
                        input_price_per_million=2, output_price_per_million=4)
    return OpenAICompatibleGateway(cfg, transport=httpx.MockTransport(respond)), seen


@pytest.mark.parametrize(("mode", "expected", "requests"), [
    ("guess", "clarify", 2), ("ok", "clarify", 2), ("missing", "error", 1),
    ("invalid", "error", 2), ("timeout", "error", 1),
])
async def test_predictions_account_for_invalid_or_indeterminate_usage(tmp_path, mode, expected,
                                                                    requests):
    gateway, seen = fake(mode)
    budget = BatchBudget(gateway.config, 2, 10000, 50000, 2000)
    text = {"A01": "请查这位客户", "A02": "查他的信息"}
    out = tmp_path / "out"
    results = await predict(text, gateway, budget, out)
    assert seen == list(text.values())[:requests]
    assert set(results) == set(text)
    assert results["A01"]["action"] == expected
    if mode in ("ok", "guess"):
        assert results["A01"]["model_action"] == ("execute" if mode == "guess" else "clarify")
        assert results["A01"]["guard_reason"] == ("unbound_customer" if mode == "guess" else None)
    assert all("fake-secret" not in f.read_text() for f in out.glob("*.json"))
    assert json.loads((out / "predictions.json").read_text()) == results
    if requests == 1:
        assert results["A02"]["status"] == "not_run"
        assert budget.snapshot()["reported_tokens"] is None
    else:
        assert budget.snapshot()["reported_tokens"] == 14
    with pytest.raises(FileExistsError):
        await predict(text, gateway, budget, out)


async def test_local_log_distinguishes_proposed_and_applied_ticket_scope(tmp_path):
    goal = {"kind": "customer_followup_candidates", "priority": "high", "inactive_days": 21,
            "min_open_tickets": 2, "high_priority_only": True}

    def reply(request):
        data = {"action": "execute", "goal": goal, "message": "", "missing_fields": []}
        return httpx.Response(200, json={
            "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(data)}}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 14},
        })

    cfg = GatewayConfig(base_url="http://localhost:9/v1", model="test",
                        input_price_per_million=2, output_price_per_million=4)
    gateway = OpenAICompatibleGateway(cfg, transport=httpx.MockTransport(reply))
    requests = {"A01": "查至少两张未结工单的高优先级客户，普通工单也算。"}
    budget = BatchBudget(cfg, 1, 9000, 50000, 2000)
    result = await predict(requests, gateway, budget, tmp_path / "run")
    assert result["A01"]["model_goal"] == goal
    assert result["A01"]["goal"] == {**goal, "high_priority_only": False}
    assert result["A01"]["ticket_adjustment"] == "include_all_priorities"
