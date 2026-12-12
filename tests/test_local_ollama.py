"""Local native provider. These tests never contact an actual model server."""

import json

import httpx
import pytest

from browserops_agent.budget import BatchBudget
from browserops_agent.gateway import (
    GatewayConfig,
    GatewayError,
    ModelRequest,
    OpenAICompatibleGateway,
    without_model_api_key,
)


def local(**overrides):
    settings = {
        "PROTOCOL": "ollama", "BASE_URL": "http://127.0.0.1:11434",
        "NAME": "qwen3:8b-q4_K_M", "CONTEXT_TOKENS": "16384",
        "INPUT_PRICE_PER_MILLION": "0", "OUTPUT_PRICE_PER_MILLION": "0",
    }
    settings.update(overrides)
    return GatewayConfig.from_env({"BROWSEROPS_MODEL_" + k: v for k, v in settings.items()})


def request():
    return ModelRequest(
        messages=({"role": "user", "content": "Return JSON."},),
        response_schema={"type": "object"}, max_output_tokens=128,
    )


def reply():
    return {
        "model": "qwen3:8b-q4_K_M", "done": True, "done_reason": "stop",
        "message": {"role": "assistant", "content": '{"ok":true}'},
        "prompt_eval_count": 84, "eval_count": 11,
    }


@pytest.mark.parametrize("mode", ["json_object", "json_schema"])
async def test_loopback_chat_protocol_and_usage(mode):
    def handle(r):
        assert str(r.url) == "http://127.0.0.1:11434/api/chat"
        assert "authorization" not in r.headers
        payload = json.loads(r.content)
        assert payload["format"] == ("json" if mode == "json_object" else {"type": "object"})
        assert payload["think"] is False and payload["stream"] is False
        assert payload["options"] == {"num_ctx": 16384, "num_predict": 128, "temperature": 0}
        assert payload["messages"] == list(request().messages)
        return httpx.Response(200, json=reply())

    cfg = local(RESPONSE_FORMAT=mode)
    assert cfg.protocol == "ollama"
    budget = BatchBudget(cfg, 2, 1000, 1, 300)
    gateway = OpenAICompatibleGateway(cfg, transport=httpx.MockTransport(handle))
    budget.reserve(128)
    data = await gateway.complete(request())
    assert data.content == '{"ok":true}' and data.model == cfg.model
    assert (data.usage.input_tokens, data.usage.output_tokens, data.usage.cost_usd) == (84, 11, 0)
    budget.settle(data.usage)
    assert budget.snapshot()["reported_tokens"] == 95


@pytest.mark.parametrize("values", [
    {"BASE_URL": "https://external.example"}, {"BASE_URL": "http://localhost:11434/v1"},
    {"API_KEY": "fake-secret"}, {"CONTEXT_TOKENS": "1"}, {"CONTEXT_TOKENS": "131073"},
    {"NAME": "model:cloud"}, {"NAME": "model:8b-cloud"}, {"PROTOCOL": "typo"},
])
def test_local_mode_rejects_remote_keyed_and_ambiguous_settings(values):
    with pytest.raises(GatewayError, match="configuration_error"):
        local(**values)


@pytest.mark.parametrize(("fields", "error"), [
    ({"done_reason": "length"}, "output_limit"),
    ({"done": False}, "invalid_response"),
    ({"model": "other"}, "invalid_response"),
    ({"message": {"role": "user", "content": "secret"}}, "invalid_response"),
    ({"message": {"role": "assistant", "content": "{}", "tool_calls": [1]}}, "invalid_response"),
    ({"eval_count": -1}, "invalid_usage"),
])
def test_local_invalid_result_is_redacted(fields, error):
    gateway = OpenAICompatibleGateway(local())
    with pytest.raises(GatewayError, match=error) as caught:
        gateway._parse_response(json.dumps(reply() | fields).encode())
    assert "secret" not in str(caught.value)
    if error == "output_limit":
        assert caught.value.usage.input_tokens == 84 and caught.value.usage.output_tokens == 11


def test_key_mask_covers_inherited_model_provider_variables_and_restores(monkeypatch):
    import os

    names = ["DEEPSEEK_API_KEY", "OPENAI_API_KEY", "DASHSCOPE_API_KEY", "BROWSEROPS_MODEL_API_KEY"]
    for key in names:
        monkeypatch.setenv(key, "test-sentinel")
    with without_model_api_key():
        assert all(k not in os.environ for k in names)
    assert all(os.environ[k] == "test-sentinel" for k in names)
