"""Shared bounded observation helpers for the benchmark controller."""

from __future__ import annotations

import asyncio
import math
from collections.abc import Callable

TERMINAL = frozenset({"verified", "completed_unverified", "failed", "cancelled"})


class BenchmarkFailure(RuntimeError):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


async def wait_until[T](
    predicate: Callable[[], T], *, timeout_seconds: float, poll_seconds: float, code: str
) -> T:
    if any(
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value <= 0
        for value in (timeout_seconds, poll_seconds)
    ):
        raise ValueError("observation timeout and polling interval must be finite and positive")
    deadline = asyncio.get_running_loop().time() + timeout_seconds
    while True:
        result = predicate()
        if result:
            return result
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            raise BenchmarkFailure(code)
        await asyncio.sleep(min(poll_seconds, remaining))
