"""Batch reservations, uncertain provider usage and stop accounting without network calls."""

import asyncio
import json

import httpx
import pytest

from browserops_agent import __main__ as cli
from browserops_agent import evaluation
from browserops_agent.budget import BatchBudget
from browserops_agent.evaluation_data import prepare_evaluation_dataset
from browserops_agent.gateway import (
    GatewayConfig,
    GatewayError,
    ModelUsage,
    OpenAICompatibleGateway,
)
from browserops_demo.store import DemoStore


def config(**overrides):
    return GatewayConfig(
        base_url="http://127.0.0.1:9/v1", model="mock", api_key="test-only",
        input_price_per_million=1, output_price_per_million=2, **overrides,
    )


@pytest.mark.parametrize(("limits", "error"), [
    ((1, 10_000, 10_000, 100), "batch_request_limit"),
    ((10, 169, 10_000, 100), "batch_token_limit"),
    ((10, 10_000, 229, 100), "batch_cost_limit"),
])
def test_reserves_next_call_in_full_before_acceptance(limits, error):
    budget = BatchBudget(config(), *limits)
    budget.reserve(50)
    budget.settle(ModelUsage(input_tokens=10, output_tokens=10))
    with pytest.raises(GatewayError, match=error):
        budget.reserve(50)
    assert budget.requests == 1
    assert budget.snapshot()["estimated_microusd"] == 30
    with pytest.raises(GatewayError, match=error):
        budget.reserve(1)


def test_exact_boundary_and_reconciliation():
    budget = BatchBudget(config(), 2, 170, 230, 100)
    budget.reserve(50)
    budget.settle(ModelUsage(10, 10))
    budget.reserve(50)
    budget.settle(ModelUsage(100, 50))
    assert budget.snapshot()["estimated_microusd"] == 230
    assert budget.snapshot()["reported_tokens"] == 170


@pytest.mark.parametrize("usage", [ModelUsage(), ModelUsage(9, None), ModelUsage(None, 1)])
def test_missing_usage_keeps_cost_unknown_and_prevents_all_later_calls(usage):
    budget = BatchBudget(config(), 10, 10_000, 10_000, 100)
    budget.reserve(50)
    with pytest.raises(GatewayError, match="batch_usage_unknown"):
        budget.settle(usage)
    assert budget.snapshot()["estimated_microusd"] is None
    with pytest.raises(GatewayError, match="batch_usage_unknown"):
        budget.reserve(10)


@pytest.mark.parametrize("usage", [ModelUsage(101, 1), ModelUsage(1, 51)])
def test_provider_exceeds_reservation_stops_batch_and_keeps_usage(usage):
    budget = BatchBudget(config(), 10, 10_000, 10_000, 100)
    budget.reserve(50)
    with pytest.raises(GatewayError, match="batch_reservation_exceeded"):
        budget.settle(usage)
    assert budget.snapshot()["estimated_microusd"] is not None
    assert budget.requests == 1


@pytest.mark.parametrize("limits", [(0, 2, 1, 1), (1, -1, 1, 1), (1, 1, 0, 1), (1, 1, 1, 0)])
def test_budget_configuration_errors_before_any_execution(limits):
    with pytest.raises(GatewayError, match="batch_configuration"):
        BatchBudget(config(), *limits)


def test_prices_are_required_and_fixture_budget_is_rejected_before_creating_output(tmp_path):
    with pytest.raises(GatewayError, match="batch_configuration"):
        BatchBudget(GatewayConfig(base_url="http://127.0.0.1", model="mock"), 1, 1, 1, 1)
    assert cli.main(["eval", "--batch-budget", "1", "1", "1", "1",
                     "--output", str(tmp_path / "no")]) == 2
    assert not (tmp_path / "no").exists()


@pytest.mark.parametrize(("mode", "code", "requests"), [
    ("length", "batch_request_limit", 1),
    ("refusal", "batch_request_limit", 1),
    ("underfunded", "batch_token_limit", 0),
    ("missing", "batch_usage_unknown", 1),
    ("timeout", "batch_usage_unknown", 1),
    ("exhausted", "batch_request_limit", 1),
])
async def test_offline_batch_stops_and_retains_all_planned_cases(
    mode, code, requests, tmp_path, monkeypatch,
):
    class Session:
        def __init__(self, origins, directory):
            self.allowed_origins = origins
            self.blocked_requests = []

        def evidence_json(self):
            return "[]"

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

    received = []

    def respond(request):
        received.append(1)
        if mode == "timeout":
            raise httpx.ReadTimeout("private", request=request)
        return httpx.Response(200, json={
            "usage": None if mode == "missing" else {"prompt_tokens": 3, "completion_tokens": 2},
            "choices": [{"finish_reason": "length" if mode == "length" else "stop",
                         "message": {"content": "{}", "refusal": mode == "refusal"}}],
        })

    monkeypatch.setattr(evaluation, "ControlledBrowserSession", Session)
    database = tmp_path / "demo.sqlite"
    suite = evaluation.load_suite(cli._default_suite())
    DemoStore(database).close()
    prepare_evaluation_dataset(database, suite.dataset_id)
    gateway = OpenAICompatibleGateway(config(), transport=httpx.MockTransport(respond))
    output = tmp_path / "results"
    budget = BatchBudget(gateway.config, 1, 1 if mode == "underfunded" else 50_000, 50_000, 100)
    result = await asyncio.wait_for(evaluation.evaluate(
        suite, gateway, provider="compatible", origin="http://127.0.0.1:9",
        database_path=database, output=output, budget=budget,
    ), timeout=5)
    assert result["error_code"] == code
    if mode in ("length", "refusal"):
        assert result["batch_budget"]["reported_tokens"] == 5
        assert result["runs"][0]["input_tokens"] == 3
        assert result["runs"][0]["error_code"] == (
            "output_limit" if mode == "length" else "provider_refusal"
        )
    assert result["status"] == "failed"
    assert result["batch_budget"]["requests"] == len(received) == requests
    assert result["planned_runs"] == len(result["runs"]) == 30
    assert all(r["status"] == "not_run" for r in result["runs"][2:])
    assert all(r["tools_executed"] in (None, 0) for r in result["runs"])
    assert all("test-only" not in p.read_text() for p in output.rglob("*.json*"))
    assert json.loads((output / "report.json").read_text())["error_code"] == code


def test_budget_rounds_per_request_and_does_not_record_endpoint_or_credential():
    cfg = GatewayConfig(
        base_url="http://127.0.0.1:9/v1", model="mock", api_key="test-only",
        input_price_per_million=0.1, output_price_per_million=0.2,
    )
    budget = BatchBudget(cfg, 2, 10, 2, 1)
    for _ in range(2):
        budget.reserve(1)
        budget.settle(ModelUsage(1, 1))
    assert budget.snapshot()["estimated_microusd"] == 2
    serialized = json.dumps(budget.policy())
    assert "test-only" not in serialized and "127.0.0.1" not in serialized
    assert json.loads(serialized)["input_price_per_million"] == "0.1"


def test_unsettled_call_prevents_reuse():
    budget = BatchBudget(config(), 3, 1000, 2000, 100)
    budget.reserve(50)
    budget.close_attempt()
    with pytest.raises(GatewayError, match="batch_usage_unknown"):
        budget.reserve(10)
    assert budget.requests == 1
    assert budget.snapshot()["estimated_microusd"] is None
    assert budget.snapshot()["reported_tokens"] is None
