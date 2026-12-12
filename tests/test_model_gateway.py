"""Offline contract and failure tests for the optional model HTTP adapter."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from dataclasses import replace

import httpx
import pytest

from browserops_agent.gateway import (
    GatewayConfig,
    GatewayError,
    ModelRequest,
    OpenAICompatibleGateway,
)


def config(**changes) -> GatewayConfig:
    return GatewayConfig(base_url="https://model.example.test/v1", model="test-model", **changes)


def request(**changes) -> ModelRequest:
    values = {
        "messages": (
            {"role": "system", "content": "Return exactly one JSON object."},
            {"role": "user", "content": "Find the requested customer."},
        ),
        "response_schema": {
            "type": "object",
            "properties": {"action": {"type": "string"}},
            "required": ["action"],
            "additionalProperties": False,
        },
    }
    values.update(changes)
    return ModelRequest(**values)


def completion(**changes) -> dict:
    values = {
        "model": "served-test-model",
        "choices": [
            {"message": {"content": '{"action":"observe"}'}, "finish_reason": "stop"}
        ],
    }
    values.update(changes)
    return values


def test_config_requires_explicit_model_and_endpoint() -> None:
    with pytest.raises(GatewayError, match="configuration_error"):
        GatewayConfig.from_env({"OPENAI_API_KEY": "unrelated-secret"})
    cfg = GatewayConfig.from_env(
        {
            "BROWSEROPS_MODEL_BASE_URL": "http://127.0.0.1:8000/v1/",
            "BROWSEROPS_MODEL_NAME": "local-test-model",
            "BROWSEROPS_MODEL_API_KEY": "private-secret",
            "BROWSEROPS_MODEL_TOKEN_PARAMETER": "max_tokens",
        }
    )
    assert cfg.endpoint == "http://127.0.0.1:8000/v1/chat/completions"
    assert cfg.response_format == "json_object"
    assert cfg.token_parameter == "max_tokens"
    assert "private-secret" not in repr(cfg)


@pytest.mark.parametrize(
    "url",
    [
        "http://model.example.test/v1",
        "http://localhost.example.test/v1",
        "http://127.0.0.1.example.test/v1",
        "https://name:secret@example.test/v1",
        "https://example.test/v1?key=secret",
        "https://example.test/v1#fragment",
        "https://example.test:0/v1",
        "https://example.test:99999/v1",
        "https://example.test:abc/v1",
        "https://[invalid]/v1",
        "https://example.test/\nvalue",
        "https://example.test\\@other.test/v1",
        "file:///tmp/model",
        "/v1",
        "",
    ],
)
def test_unacceptable_endpoints_are_redacted(url: str) -> None:
    with pytest.raises(GatewayError) as error:
        GatewayConfig(base_url=url, model="test")
    assert str(error.value) == "configuration_error"
    assert "secret" not in repr(error.value)


@pytest.mark.parametrize("url", ["http://localhost:8000/v1", "http://[::1]:8000/v1"])
def test_explicit_local_http_endpoints_are_supported(url: str) -> None:
    assert GatewayConfig(base_url=url, model="test").endpoint.endswith("/chat/completions")


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("TIMEOUT_SECONDS", "nan"),
        ("TIMEOUT_SECONDS", "inf"),
        ("TIMEOUT_SECONDS", "0"),
        ("MAX_OUTPUT_TOKENS", "-1"),
        ("MAX_OUTPUT_TOKENS", "1000000000"),
        ("MAX_RESPONSE_BYTES", "bad"),
        ("RESPONSE_FORMAT", "automatic"),
        ("TOKEN_PARAMETER", "unknown"),
        ("INPUT_PRICE_PER_MILLION", "-1"),
        ("NAME", " "),
    ],
)
def test_invalid_environment_configuration_fails_without_network(key: str, value: str) -> None:
    env = {
        "BROWSEROPS_MODEL_BASE_URL": "https://model.example.test/v1",
        "BROWSEROPS_MODEL_NAME": "test",
        "BROWSEROPS_MODEL_" + key: value,
    }
    with pytest.raises(GatewayError, match="configuration_error"):
        GatewayConfig.from_env(env)


@pytest.mark.parametrize(
    "changes",
    [
        {"timeout_seconds": True},
        {"max_output_tokens": True},
        {"max_response_bytes": False},
        {"input_price_per_million": 1},
        {"input_price_per_million": float("nan"), "output_price_per_million": 1},
        {"api_key": "secret\nheader"},
        {"api_key": "secret-密钥"},
    ],
)
def test_direct_configuration_is_strict(changes: dict) -> None:
    with pytest.raises(GatewayError, match="configuration_error"):
        config(**changes)


async def test_json_request_is_bounded_explicit_and_has_unknown_cost_without_prices() -> None:
    requests: list[httpx.Request] = []

    def handle(req: httpx.Request) -> httpx.Response:
        requests.append(req)
        return httpx.Response(
            200,
            json=completion(usage={"prompt_tokens": 120, "completion_tokens": 17}),
        )

    gateway = OpenAICompatibleGateway(
        config(api_key="private-secret"), transport=httpx.MockTransport(handle)
    )
    reply = await gateway.complete(request(max_output_tokens=256))
    assert reply.content == '{"action":"observe"}'
    assert reply.model == "served-test-model"
    assert reply.usage.input_tokens == 120
    assert reply.usage.output_tokens == 17
    assert reply.usage.cost_usd is None
    sent = requests[0]
    assert len(requests) == 1
    assert str(sent.url) == "https://model.example.test/v1/chat/completions"
    assert sent.headers["Authorization"] == "Bearer private-secret"
    assert sent.headers["Accept-Encoding"] == "identity"
    payload = json.loads(sent.content)
    assert payload["model"] == "test-model"
    assert payload["max_completion_tokens"] == 256
    assert payload["stream"] is False
    assert payload["response_format"] == {"type": "json_object"}


async def test_opt_in_schema_mode_preserves_local_schema_and_legacy_token_option() -> None:
    sent: list[dict] = []
    schema = {
        "type": "object",
        "properties": {
            "action": {
                "oneOf": [{"$ref": "#/$defs/Observe"}],
                "discriminator": {"propertyName": "type"},
            }
        },
        "$defs": {"Observe": {"type": "object", "additionalProperties": False}},
        "required": ["action"],
        "additionalProperties": False,
    }

    def handle(req: httpx.Request) -> httpx.Response:
        sent.append(json.loads(req.content))
        return httpx.Response(200, json=completion())

    gateway = OpenAICompatibleGateway(
        config(response_format="json_schema", token_parameter="max_tokens"),
        transport=httpx.MockTransport(handle),
    )
    await gateway.complete(request(response_schema=schema, max_output_tokens=64))
    payload = sent[0]
    assert payload["max_tokens"] == 64
    assert "max_completion_tokens" not in payload
    exported = payload["response_format"]["json_schema"]
    assert exported["strict"] is True
    assert exported["schema"]["properties"]["action"] == {
        "anyOf": [{"$ref": "#/$defs/Observe"}]
    }
    assert "oneOf" in schema["properties"]["action"]
    assert "discriminator" in schema["properties"]["action"]


@pytest.mark.parametrize(
    ("usage", "expected"),
    [
        (None, (None, None, None)),
        ({}, (None, None, None)),
        ({"prompt_tokens": 10}, (10, None, None)),
        ({"prompt_tokens": 0, "completion_tokens": 0}, (0, 0, 0.0)),
        ({"prompt_tokens": 1000, "completion_tokens": 200}, (1000, 200, 0.004)),
    ],
)
async def test_usage_and_configured_cost_are_honest(usage: dict | None, expected: tuple) -> None:
    gateway = OpenAICompatibleGateway(
        config(input_price_per_million=2, output_price_per_million=10),
        transport=httpx.MockTransport(
            lambda _: httpx.Response(200, json=completion(usage=usage))
        ),
    )
    reply = await gateway.complete(request())
    assert (reply.usage.input_tokens, reply.usage.output_tokens, reply.usage.cost_usd) == expected


@pytest.mark.parametrize("usage", [{"prompt_tokens": -1}, {"completion_tokens": True}, "bad"])
async def test_invalid_usage_is_not_reported_as_zero(usage: object) -> None:
    gateway = OpenAICompatibleGateway(
        config(),
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=completion(usage=usage))),
    )
    with pytest.raises(GatewayError, match="invalid_usage"):
        await gateway.complete(request())


@pytest.mark.parametrize("status", [301, 302, 307, 308, 400, 401, 429, 500, 503])
async def test_redirects_and_http_errors_never_retry_or_disclose_response(status: int) -> None:
    calls = 0

    def handle(_req: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            status,
            headers={"Location": "https://other.example.test/collect"},
            text="provider-echoed-secret",
        )

    gateway = OpenAICompatibleGateway(config(), transport=httpx.MockTransport(handle))
    with pytest.raises(GatewayError) as error:
        await gateway.complete(request())
    assert error.value.code == ("redirect_blocked" if status < 400 else "provider_http_error")
    assert error.value.status_code == status
    assert "secret" not in str(error.value)
    assert calls == 1


@pytest.mark.parametrize(
    ("body", "expected_error"),
    [
        ({"choices": []}, "invalid_response"),
        ({"choices": "bad"}, "invalid_response"),
        ({"choices": [{"message": None, "finish_reason": "stop"}]}, "invalid_response"),
        (
            {"choices": [{"message": {"content": ["not text"]}, "finish_reason": "stop"}]},
            "invalid_response",
        ),
        (
            {"choices": [{"message": {"content": "{}"}, "finish_reason": "length"}]},
            "output_limit",
        ),
        (
            {"choices": [{"message": {"refusal": "secret"}, "finish_reason": "stop"}]},
            "provider_refusal",
        ),
        (
            {"choices": [{"message": {"content": "{}"}, "finish_reason": "tool_calls"}]},
            "invalid_response",
        ),
    ],
)
async def test_invalid_and_incomplete_provider_envelopes_fail(
    body: dict, expected_error: str
) -> None:
    gateway = OpenAICompatibleGateway(
        config(), transport=httpx.MockTransport(lambda _: httpx.Response(200, json=body))
    )
    with pytest.raises(GatewayError, match=expected_error):
        await gateway.complete(request())


@pytest.mark.parametrize("body", [b"not JSON", b"\xff", b"[]", b'{"choices":[],"choices":[]}'])
async def test_malformed_response_body_is_not_exposed(body: bytes) -> None:
    gateway = OpenAICompatibleGateway(
        config(), transport=httpx.MockTransport(lambda _: httpx.Response(200, content=body))
    )
    with pytest.raises(GatewayError, match="invalid_response"):
        await gateway.complete(request())


class ChunkedResponse(httpx.AsyncByteStream):
    def __init__(self, chunks: tuple[bytes, ...], delay: float = 0) -> None:
        self.chunks = chunks
        self.delay = delay
        self.closed = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for chunk in self.chunks:
            if self.delay:
                await asyncio.sleep(self.delay)
            yield chunk

    async def aclose(self) -> None:
        self.closed = True


async def test_body_limit_catches_chunked_response_and_closes_stream() -> None:
    stream = ChunkedResponse((b"x" * 80, b"x" * 80))
    gateway = OpenAICompatibleGateway(
        config(max_response_bytes=100),
        transport=httpx.MockTransport(lambda _: httpx.Response(200, stream=stream)),
    )
    with pytest.raises(GatewayError, match="response_too_large"):
        await gateway.complete(request())
    assert stream.closed


async def test_advertised_body_limit_is_checked_before_reading() -> None:
    stream = ChunkedResponse((b"not read",), delay=2)
    gateway = OpenAICompatibleGateway(
        config(max_response_bytes=100, timeout_seconds=0.2),
        transport=httpx.MockTransport(
            lambda _: httpx.Response(200, stream=stream, headers={"Content-Length": "200"})
        ),
    )
    with pytest.raises(GatewayError, match="response_too_large"):
        await gateway.complete(request())
    assert stream.closed


async def test_total_timeout_catches_slow_trickle_and_closes_stream() -> None:
    stream = ChunkedResponse((b"x",) * 50, delay=0.01)
    gateway = OpenAICompatibleGateway(
        config(timeout_seconds=0.03),
        transport=httpx.MockTransport(lambda _: httpx.Response(200, stream=stream)),
    )
    with pytest.raises(GatewayError, match="timeout"):
        await gateway.complete(request())
    assert stream.closed


async def test_parent_cancellation_propagates_and_closes_stream() -> None:
    stream = ChunkedResponse((b"x",) * 50, delay=0.01)
    gateway = OpenAICompatibleGateway(
        config(), transport=httpx.MockTransport(lambda _: httpx.Response(200, stream=stream))
    )
    task = asyncio.create_task(gateway.complete(request()))
    await asyncio.sleep(0.02)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert stream.closed


@pytest.mark.parametrize(
    ("changes", "expected_error"),
    [
        ({"max_output_tokens": 9000}, "invalid_request"),
        ({"max_output_tokens": True}, "invalid_request"),
        ({"messages": ()}, "invalid_request"),
        ({"messages": ({"role": "user", "content": "x" * 300000},)}, "request_too_large"),
        ({"messages": ({"role": "tool", "content": "unknown"},)}, "invalid_request"),
    ],
)
async def test_bad_requests_never_reach_transport(changes: dict, expected_error: str) -> None:
    calls = 0

    def handle(_req: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, json=completion())

    gateway = OpenAICompatibleGateway(config(), transport=httpx.MockTransport(handle))
    with pytest.raises(GatewayError, match=expected_error):
        await gateway.complete(replace(request(), **changes))
    assert calls == 0


async def test_transport_failures_do_not_include_remote_error_details() -> None:
    def handle(_req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("credential-in-server-error")

    gateway = OpenAICompatibleGateway(config(), transport=httpx.MockTransport(handle))
    with pytest.raises(GatewayError) as error:
        await gateway.complete(request())
    assert error.value.code == "transport_error"
    assert "credential" not in str(error.value)


async def test_proxy_environment_is_not_used(monkeypatch: pytest.MonkeyPatch) -> None:
    # Use an actual loopback connection: a supplied MockTransport itself bypasses
    # environment proxies, so it would not exercise this production boundary.
    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            headers = await reader.readuntil(b"\r\n\r\n")
            length = next(
                int(line.partition(b":")[2])
                for line in headers.split(b"\r\n")
                if line.lower().startswith(b"content-length:")
            )
            await reader.readexactly(length)
            body = json.dumps(completion()).encode()
            writer.write(
                b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: "
                + str(len(body)).encode()
                + b"\r\nConnection: close\r\n\r\n"
                + body
            )
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    monkeypatch.setenv("HTTP_PROXY", "invalid-proxy-scheme://not-a-valid-proxy")
    monkeypatch.setenv("HTTPS_PROXY", "invalid-proxy-scheme://not-a-valid-proxy")
    monkeypatch.setenv("ALL_PROXY", "invalid-proxy-scheme://not-a-valid-proxy")
    monkeypatch.setenv("NO_PROXY", "")
    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    async with server:
        port = server.sockets[0].getsockname()[1]
        gateway = OpenAICompatibleGateway(
            GatewayConfig(base_url=f"http://127.0.0.1:{port}/v1", model="local-model")
        )
        assert (await gateway.complete(request())).content == '{"action":"observe"}'


@pytest.mark.parametrize("field", ["model", "content"])
async def test_echoed_key_is_not_forwarded_to_logs_or_predictions(field):
    secret = "demo-private-key"
    body = completion()
    if field == "model":
        body["model"] = "served-" + secret
    else:
        body["choices"][0]["message"]["content"] = json.dumps({"message": secret})
    gateway = OpenAICompatibleGateway(
        config(api_key=secret), transport=httpx.MockTransport(lambda req: httpx.Response(
            200, json=body,
        )),
    )
    with pytest.raises(GatewayError, match="invalid_response") as exc:
        await gateway.complete(request())
    assert secret not in str(exc.value)
