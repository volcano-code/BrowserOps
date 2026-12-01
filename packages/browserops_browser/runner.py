"""Bounded scripted task runner used alongside the model-backed agent loop."""

from __future__ import annotations

import asyncio
import math
from collections.abc import Sequence
from dataclasses import dataclass

from .actions import BrowserAction
from .session import ControlledBrowserSession


@dataclass(frozen=True)
class ReadOnlyRunResult:
    status: str
    steps_executed: int
    observations: tuple[dict[str, object], ...]
    evidence_json: str


class BoundedReadOnlyRunner:
    """Execute a deterministic action list with step and total execution deadlines."""

    def __init__(self, max_steps: int = 12, timeout_seconds: float = 60.0) -> None:
        if type(max_steps) is not int or not 1 <= max_steps <= 50:
            raise ValueError("max_steps must be between 1 and 50")
        if (
            isinstance(timeout_seconds, bool)
            or not math.isfinite(timeout_seconds)
            or not 0 < timeout_seconds <= 300
        ):
            raise ValueError("timeout_seconds must be between 0 and 300")
        self.max_steps = max_steps
        self.timeout_seconds = timeout_seconds

    async def run(
        self,
        session: ControlledBrowserSession,
        actions: Sequence[BrowserAction],
    ) -> ReadOnlyRunResult:
        if len(actions) > self.max_steps:
            raise ValueError(f"plan has {len(actions)} steps; maximum is {self.max_steps}")
        observations: list[dict[str, object]] = []
        async with asyncio.timeout(self.timeout_seconds):
            for action in actions:
                observations.append(await session.execute(action))
        return ReadOnlyRunResult(
            status="completed",
            steps_executed=len(actions),
            observations=tuple(observations),
            evidence_json=session.evidence_json(),
        )
