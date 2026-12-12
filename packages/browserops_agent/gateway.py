"""Explicit, bounded access to an OpenAI-compatible Chat Completions endpoint.

The gateway transports untrusted model text. The agent must validate that text
against its local decision contract before it can become a tool call. Constructing
a gateway never makes a request, and no endpoint or model is selected implicitly.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import math
import os
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Literal, Protocol, cast
from urllib.parse import urlsplit

import httpx


@contextmanager
def without_model_api_key() -> Iterator[None]:
    """Hide the key after gateway setup, before Playwright starts its driver.

    Environment changes are process-wide. Use only in a dedicated CLI process
    or a single worker attempt, never in a concurrent server or supervisor.
    """
    keys = [name for name in os.environ if name.endswith("_API_KEY")]
    credentials = {name: os.environ.pop(name) for name in keys}
    try:
        yield
    finally:
        os.environ.update(credentials)


class GatewayError(RuntimeError):
    """A stable error code without response bodies, credentials, or endpoint URLs."""

    def __init__(
        self, code: str, *, status_code: int | None = None, usage: ModelUsage | None = None,
    ) -> None:
        self.usage = usage
        self.code = code
        self.status_code = status_code
        super().__init__(code)


@dataclass(frozen=True)
class ModelRequest:
    messages: tuple[dict[str, str], ...]
    response_schema: dict[str, object]
    max_output_tokens: int = 2048


@dataclass(frozen=True)
class ModelUsage:
    """Provider-reported tokens; unknown usage and unconfigured prices stay null.

    ``cost_usd`` is an estimate using configured per-million-token prices. It is
    not an invoice and does not account for caching discounts or provider tiers.
    """

    input_tokens: int | None = None
    output_tokens: int | None = None
    cost_usd: float | None = None


@dataclass(frozen=True)
class ModelReply:
    content: str
    model: str
    usage: ModelUsage = field(default_factory=ModelUsage)


class ModelGateway(Protocol):
    async def complete(self, request: ModelRequest) -> ModelReply: ...


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _valid_positive_int(value: object, maximum: int) -> bool:
    return type(value) is int and 1 <= value <= maximum


@dataclass(frozen=True)
class GatewayConfig:
    """Endpoint configuration, deliberately independent of model-generated input.

    JSON object mode is the compatibility default. JSON schema mode is opt-in:
    endpoint/model support for the provider's schema subset must be checked by
    the operator. HTTPS is required except for an explicit loopback endpoint.
    """

    base_url: str
    model: str
    api_key: str | None = field(default=None, repr=False)
    timeout_seconds: float = 30.0
    max_response_bytes: int = 262_144
    max_request_bytes: int = 262_144
    response_format: Literal["json_object", "json_schema"] = "json_object"
    token_parameter: Literal["max_completion_tokens", "max_tokens"] = "max_completion_tokens"
    max_output_tokens: int = 8192
    input_price_per_million: float | None = None
    output_price_per_million: float | None = None
    protocol: Literal["openai", "ollama"] = "openai"
    context_tokens: int = 16_384

    def __post_init__(self) -> None:
        try:
            parsed = urlsplit(self.base_url)
            port = parsed.port
        except (ValueError, TypeError):
            raise GatewayError("configuration_error") from None
        if (
            not isinstance(self.base_url, str)
            or any(char.isspace() or ord(char) < 32 for char in self.base_url)
            or "\\" in self.base_url
            or parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
            or port == 0
            or (parsed.scheme == "http" and not _is_loopback(parsed.hostname.lower()))
        ):
            raise GatewayError("configuration_error")
        if (
            not isinstance(self.model, str)
            or not self.model.strip()
            or self.model != self.model.strip()
            or len(self.model) > 200
            or any(ord(char) < 32 for char in self.model)
        ):
            raise GatewayError("configuration_error")
        if self.protocol not in ("openai", "ollama"):
            raise GatewayError("configuration_error")
        if self.protocol == "ollama" and (
            not _is_loopback(parsed.hostname.lower())
            or parsed.path not in ("", "/") or self.api_key is not None
            or self.model.lower().endswith((":cloud", "-cloud"))
            or not _valid_positive_int(self.context_tokens, 131_072)
            or self.context_tokens < 2048 or self.context_tokens <= self.max_output_tokens
        ):
            raise GatewayError("configuration_error")
        if self.api_key is not None and (
            not isinstance(self.api_key, str)
            or not self.api_key
            or len(self.api_key) > 8192
            or any(not 33 <= ord(char) <= 126 for char in self.api_key)
        ):
            raise GatewayError("configuration_error")
        if (
            type(self.timeout_seconds) not in {int, float}
            or not math.isfinite(self.timeout_seconds)
            or not 0 < self.timeout_seconds <= 300
            or not _valid_positive_int(self.max_response_bytes, 4_194_304)
            or not _valid_positive_int(self.max_request_bytes, 4_194_304)
            or not _valid_positive_int(self.max_output_tokens, 32_768)
            or self.response_format not in {"json_object", "json_schema"}
            or self.token_parameter not in {"max_completion_tokens", "max_tokens"}
        ):
            raise GatewayError("configuration_error")
        prices = (self.input_price_per_million, self.output_price_per_million)
        if (prices[0] is None) != (prices[1] is None):
            raise GatewayError("configuration_error")
        for price in prices:
            if price is not None and (
                type(price) not in {int, float}
                or not math.isfinite(price)
                or not 0 <= price <= 1_000_000
            ):
                raise GatewayError("configuration_error")

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> GatewayConfig:
        """Read only BrowserOps-prefixed variables; never fall back to another key."""
        env = os.environ if environ is None else environ
        prefix = "BROWSEROPS_MODEL_"
        try:
            input_price = env.get(prefix + "INPUT_PRICE_PER_MILLION")
            output_price = env.get(prefix + "OUTPUT_PRICE_PER_MILLION")
            return cls(
                base_url=env[prefix + "BASE_URL"],
                model=env[prefix + "NAME"],
                api_key=env.get(prefix + "API_KEY") or None,
                protocol=cast(Literal["openai", "ollama"], env.get(prefix + "PROTOCOL", "openai")),
                context_tokens=int(env.get(prefix + "CONTEXT_TOKENS", "16384")),
                timeout_seconds=float(env.get(prefix + "TIMEOUT_SECONDS", "30")),
                max_response_bytes=int(env.get(prefix + "MAX_RESPONSE_BYTES", "262144")),
                max_request_bytes=int(env.get(prefix + "MAX_REQUEST_BYTES", "262144")),
                response_format=cast(
                    Literal["json_object", "json_schema"],
                    env.get(prefix + "RESPONSE_FORMAT", "json_object"),
                ),
                token_parameter=cast(
                    Literal["max_completion_tokens", "max_tokens"],
                    env.get(prefix + "TOKEN_PARAMETER", "max_completion_tokens"),
                ),
                max_output_tokens=int(env.get(prefix + "MAX_OUTPUT_TOKENS", "8192")),
                input_price_per_million=float(input_price) if input_price is not None else None,
                output_price_per_million=float(output_price) if output_price is not None else None,
            )
        except (KeyError, TypeError, ValueError, OverflowError):
            raise GatewayError("configuration_error") from None

    @property
    def endpoint(self) -> str:
        path = "/api/chat" if self.protocol == "ollama" else "/chat/completions"
        return self.base_url.rstrip("/") + path


def _provider_schema(value: object) -> object:
    """Translate Pydantic tagged-union syntax, without claiming full compatibility.

    Runtime validation remains authoritative: removing discriminator metadata and
    using anyOf only accommodates the common Structured Outputs schema subset.
    """
    if isinstance(value, dict):
        return {
            "anyOf" if key == "oneOf" else key: _provider_schema(item)
            for key, item in value.items()
            if key != "discriminator"
        }
    if isinstance(value, list):
        return [_provider_schema(item) for item in value]
    return value


def _reject_constant(_value: str) -> None:
    raise ValueError("non-finite JSON constant")


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    value: dict[str, object] = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("duplicate JSON key")
        value[key] = item
    return value


class OpenAICompatibleGateway:
    """One non-streaming Chat Completions request per call, without retries.

    A client is closed on every call, including cancellation and errors. Supplying
    a transport is a dependency-injection hook for offline tests. Production uses
    HTTPX's default transport with retries disabled and environment proxies off.
    """

    def __init__(
        self,
        config: GatewayConfig,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.config = config
        self._transport = transport

    def _request_body(self, request: ModelRequest) -> bytes:
        if (
            not _valid_positive_int(request.max_output_tokens, self.config.max_output_tokens)
            or not 1 <= len(request.messages) <= 128
            or not isinstance(request.response_schema, dict)
            or not request.response_schema
        ):
            raise GatewayError("invalid_request")
        for message in request.messages:
            if (
                not isinstance(message, dict)
                or set(message) != {"role", "content"}
                or message["role"] not in {"system", "user", "assistant"}
                or not isinstance(message["content"], str)
            ):
                raise GatewayError("invalid_request")
        response_format: dict[str, object] = {"type": self.config.response_format}
        if self.config.response_format == "json_schema":
            response_format["json_schema"] = {
                "name": "browserops_decision",
                "strict": True,
                "schema": _provider_schema(request.response_schema),
            }
        payload = {
            "model": self.config.model,
            "messages": list(request.messages),
            "response_format": response_format,
            "stream": False,
            self.config.token_parameter: request.max_output_tokens,
        }
        if self.config.protocol == "ollama":
            payload = {
                "model": self.config.model,
                "messages": list(request.messages),
                "stream": False,
                "think": False,
                "format": ("json" if self.config.response_format == "json_object"
                           else _provider_schema(request.response_schema)),
                "options": {
                    "temperature": 0, "num_ctx": self.config.context_tokens,
                    "num_predict": request.max_output_tokens,
                },
            }
        try:
            data = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        except (TypeError, ValueError, UnicodeError, RecursionError):
            raise GatewayError("invalid_request") from None
        if len(data) > self.config.max_request_bytes:
            raise GatewayError("request_too_large")
        return data

    async def complete(self, request: ModelRequest) -> ModelReply:
        body = self._request_body(request)
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Accept-Encoding": "identity",
        }
        if self.config.api_key:
            headers["Authorization"] = "Bearer " + self.config.api_key
        try:
            async with (
                asyncio.timeout(self.config.timeout_seconds),
                httpx.AsyncClient(
                    timeout=httpx.Timeout(self.config.timeout_seconds),
                    follow_redirects=False,
                    trust_env=False,
                    transport=self._transport,
                ) as client,
                client.stream(
                    "POST", self.config.endpoint, headers=headers, content=body
                ) as response,
            ):
                if 300 <= response.status_code < 400:
                    raise GatewayError("redirect_blocked", status_code=response.status_code)
                if not 200 <= response.status_code < 300:
                    raise GatewayError("provider_http_error", status_code=response.status_code)
                if response.headers.get("content-encoding", "identity").lower() != "identity":
                    raise GatewayError("unsupported_content_encoding")
                length = response.headers.get("content-length")
                if length is not None:
                    try:
                        declared_length = int(length)
                    except ValueError:
                        raise GatewayError("invalid_response") from None
                    if declared_length < 0:
                        raise GatewayError("invalid_response")
                    if declared_length > self.config.max_response_bytes:
                        raise GatewayError("response_too_large")
                result = bytearray()
                async for chunk in response.aiter_bytes(chunk_size=4096):
                    if len(result) + len(chunk) > self.config.max_response_bytes:
                        raise GatewayError("response_too_large")
                    result.extend(chunk)
                return self._parse_response(bytes(result))
        except (TimeoutError, httpx.TimeoutException):
            raise GatewayError("timeout") from None
        except httpx.HTTPError:
            raise GatewayError("transport_error") from None

    def _parse_response(self, data: bytes) -> ModelReply:
        try:
            response = json.loads(
                data.decode("utf-8"),
                object_pairs_hook=_unique_object,
                parse_constant=_reject_constant,
            )
        except (ValueError, UnicodeError, RecursionError):
            raise GatewayError("invalid_response") from None
        if not isinstance(response, dict):
            raise GatewayError("invalid_response")
        if self.config.protocol == "ollama":
            message = response.get("message")
            if response.get("done_reason") == "length":
                raise GatewayError("output_limit", usage=self._parse_usage({
                    "prompt_tokens": response.get("prompt_eval_count"),
                    "completion_tokens": response.get("eval_count"),
                }))
            if (
                response.get("done") is not True or response.get("done_reason") != "stop"
                or response.get("model") != self.config.model or response.get("error")
                or not isinstance(message, dict) or message.get("role") != "assistant"
            ):
                raise GatewayError("invalid_response")
            response = {
                "model": response["model"],
                "choices": [{"message": message, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": response.get("prompt_eval_count"),
                          "completion_tokens": response.get("eval_count")},
            }
        choices = response.get("choices")
        if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
            raise GatewayError("invalid_response")
        choice = choices[0]
        if choice.get("finish_reason") == "length":
            raise GatewayError("output_limit", usage=self._parse_usage(response.get("usage")))
        if choice.get("finish_reason") != "stop":
            raise GatewayError("invalid_response")
        message = choice.get("message")
        if not isinstance(message, dict):
            raise GatewayError("invalid_response")
        if message.get("refusal"):
            raise GatewayError(
                "provider_refusal", usage=self._parse_usage(response.get("usage"))
            )
        content = message.get("content")
        if not isinstance(content, str) or not content.strip() or message.get("tool_calls"):
            raise GatewayError("invalid_response")
        model = response.get("model", self.config.model)
        if not isinstance(model, str) or not model.strip() or len(model) > 200:
            raise GatewayError("invalid_response")
        # Never persist an exact credential reflected by a compatible endpoint.
        key = self.config.api_key
        if key and (key in model or key in content):
            raise GatewayError(
                "invalid_response", usage=self._parse_usage(response.get("usage"))
            )
        return ModelReply(
            content=content, model=model, usage=self._parse_usage(response.get("usage"))
        )

    def _parse_usage(self, value: object) -> ModelUsage:
        if value is None:
            return ModelUsage()
        if not isinstance(value, dict):
            raise GatewayError("invalid_usage")
        counts: list[int | None] = []
        for key in ("prompt_tokens", "completion_tokens"):
            count = value.get(key)
            if count is not None and (type(count) is not int or not 0 <= count <= 1_000_000_000):
                raise GatewayError("invalid_usage")
            counts.append(count)
        input_tokens, output_tokens = counts
        cost = None
        if (
            input_tokens is not None
            and output_tokens is not None
            and self.config.input_price_per_million is not None
            and self.config.output_price_per_million is not None
        ):
            cost = (
                input_tokens * self.config.input_price_per_million
                + output_tokens * self.config.output_price_per_million
            ) / 1_000_000
        return ModelUsage(input_tokens=input_tokens, output_tokens=output_tokens, cost_usd=cost)
