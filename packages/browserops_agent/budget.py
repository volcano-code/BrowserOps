"""Per-evaluation reservations. A single sequential batch owns this ledger."""

from __future__ import annotations

from decimal import ROUND_CEILING, Decimal
from typing import NoReturn

from .gateway import GatewayConfig, GatewayError, ModelUsage


class BatchBudget:
    """Reserve a declared input ceiling and the maximum requested output per call.

    The operator supplies a conservative input bound and prices. This local
    estimate cannot enforce a provider's billing terms or stop an in-flight call.
    """

    def __init__(
        self, config: GatewayConfig, max_requests: int, max_tokens: int,
        max_microusd: int, input_reserve: int,
    ) -> None:
        limits = (max_requests, max_tokens, max_microusd, input_reserve)
        local_zero = (config.protocol == "ollama" and config.input_price_per_million == 0
                      and config.output_price_per_million == 0)
        if (any(type(n) is not int or not 0 < n <= 10**12 for n in limits)
                or (not local_zero and (not config.input_price_per_million
                                        or not config.output_price_per_million))):
            raise GatewayError("batch_configuration")
        self._limits = {
            "max_requests": max_requests, "max_tokens": max_tokens,
            "max_microusd": max_microusd, "input_reserve": input_reserve,
        }
        self._input_price = Decimal(str(config.input_price_per_million))
        self._output_price = Decimal(str(config.output_price_per_million))
        self.requests = 0
        self._tokens = 0
        self._spent = 0
        self._outstanding: int | None = None
        self.stop_code: str | None = None

    def policy(self) -> dict[str, object]:
        return {
            **self._limits,
            "input_price_per_million": str(self._input_price),
            "output_price_per_million": str(self._output_price),
            "rounding": "ceiling_per_request_microusd",
        }

    def _cost(self, inputs: int, outputs: int) -> int:
        # USD per million tokens equals micro-USD per token. Round each call up.
        cost = inputs * self._input_price + outputs * self._output_price
        return int(cost.to_integral_value(rounding=ROUND_CEILING))

    def _stop(self, code: str) -> NoReturn:
        self.stop_code = self.stop_code or code
        raise GatewayError(self.stop_code)

    def reserve(self, outputs: int) -> None:
        if self.stop_code or self._outstanding is not None:
            self._stop("batch_usage_unknown")
        inputs = self._limits["input_reserve"]
        if self.requests >= self._limits["max_requests"]:
            self._stop("batch_request_limit")
        if self._tokens + inputs + outputs > self._limits["max_tokens"]:
            self._stop("batch_token_limit")
        if self._spent + self._cost(inputs, outputs) > self._limits["max_microusd"]:
            self._stop("batch_cost_limit")
        self.requests += 1
        self._outstanding = outputs

    def settle(self, usage: ModelUsage) -> None:
        inputs, outputs = usage.input_tokens, usage.output_tokens
        reserved = self._outstanding
        if inputs is None or outputs is None or reserved is None:
            self._stop("batch_usage_unknown")
        self._tokens += inputs + outputs
        self._spent += self._cost(inputs, outputs)
        self._outstanding = None
        if inputs > self._limits["input_reserve"] or outputs > reserved:
            self._stop("batch_reservation_exceeded")

    def close_attempt(self) -> None:
        if self._outstanding is not None:
            self.stop_code = "batch_usage_unknown"

    def snapshot(self) -> dict[str, object]:
        complete = self._outstanding is None
        return {
            "requests": self.requests, "stop_code": self.stop_code,
            "reported_tokens": self._tokens if complete else None,
            "estimated_microusd": self._spent if complete else None,
            "usage_complete": complete,
        }
