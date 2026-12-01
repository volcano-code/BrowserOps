"""Bounded scripted task runner used before adding an LLM planner."""

from __future__ import annotations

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
    """Execute a preplanned read-only action list with strict step and time budgets.

    This is a deterministic harness for cloud tests, not an autonomous LLM agent.
    A model-backed planner can later implement the same action contract.
    """

    def __init__(self, max_steps: int = 12) -> None:
        if max_steps < 1 or max_steps > 50:
            raise ValueError("max_steps must be between 1 and 50")
        self.max_steps = max_steps

    async def run(
        self,
        session: ControlledBrowserSession,
        actions: Sequence[BrowserAction],
    ) -> ReadOnlyRunResult:
        if len(actions) > self.max_steps:
            raise ValueError(
                f"plan has {len(actions)} steps; maximum is {self.max_steps}"
            )
        observations: list[dict[str, object]] = []
        for action in actions:
            observations.append(await session.execute(action))
        return ReadOnlyRunResult(
            status="completed",
            steps_executed=len(actions),
            observations=tuple(observations),
            evidence_json=session.evidence_json(),
        )
