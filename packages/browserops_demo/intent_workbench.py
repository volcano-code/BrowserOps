"""Short-lived, scoped intent previews for a single secure workbench process."""

from __future__ import annotations

import asyncio
import hashlib
import os
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from threading import Lock
from typing import TYPE_CHECKING, Annotated, Literal

from fastapi import HTTPException
from pydantic import Field, StringConstraints

from browserops_agent.contracts import AgentTask, StrictModel
from browserops_agent.gateway import GatewayConfig, GatewayError, OpenAICompatibleGateway

from .identity import IdentityStore
from .security import allows

if TYPE_CHECKING:
    from .app import Authority

Provider = Literal["fixture", "compatible"]
Input = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1500)]


class IntentPreview(StrictModel):
    instruction: Input
    provider: Provider = "fixture"


class IntentConfirmation(StrictModel):
    preview_id: str = Field(pattern="^[0-9a-f]{32}$")


class IntentClarification(IntentConfirmation):
    clarification: Input


@dataclass(frozen=True)
class _Scope:
    session_digest: bytes
    data_binding: str
    authority: dict[str, object]


@dataclass(frozen=True)
class _Pending:
    expires: float
    scope: _Scope
    instruction: str
    provider: Provider
    task: AgentTask | None


class IntentWorkbench:
    """Pending data is bounded, memory-only and never sent back as trusted input."""

    def __init__(self, identities: IdentityStore | None):
        self.identities = identities
        self._pending: dict[str, _Pending] = {}
        self._lock = Lock()

    def enabled(self, auth: Authority) -> bool:
        return (
            auth.mode == "secure" and allows(auth.role, "agent.submit")
            and os.getenv("BROWSEROPS_INTENT_ENABLED") == "1"
        )

    @contextmanager
    def _guard(self, auth: Authority) -> Iterator[_Scope]:
        if not self.enabled(auth) or self.identities is None or not auth.session_token:
            raise HTTPException(404, "intent preview unavailable")
        with self.identities.operation_guard(
            workspace_id=auth.workspace_id, actor_id=auth.user_id,
            session_token=auth.session_token, permission="agent.submit",
        ) as stamp:
            yield _Scope(
                hashlib.sha256(auth.session_token.encode()).digest(), auth.data_binding, stamp
            )

    def _lookup(self, token: str, scope: _Scope, *, clarify: bool) -> _Pending:
        with self._lock:
            entry = self._pending.get(token)
            if (entry is None or entry.scope != scope or entry.expires <= time.monotonic()
                    or (entry.task is None) != clarify):
                raise HTTPException(404, "请重新预览查询条件。")
            if clarify:
                # Consume before the model call, including failures and concurrent retries.
                del self._pending[token]
            return entry

    @contextmanager
    def confirmation(self, auth: Authority, token: str) -> Iterator[tuple[AgentTask, Provider]]:
        # Hold the identity guard through the existing idempotent queue transaction.
        with self._guard(auth) as scope:
            entry = self._lookup(token, scope, clarify=False)
            assert entry.task is not None
            yield entry.task, entry.provider

    def preview(
        self, auth: Authority, payload: IntentPreview | IntentClarification,
        allowed_providers: list[str],
    ) -> dict[str, object]:
        from browserops_agent.intent import parse_intent

        clarification = None
        with self._guard(auth) as scope:
            if isinstance(payload, IntentClarification):
                entry = self._lookup(payload.preview_id, scope, clarify=True)
                instruction, provider = entry.instruction, entry.provider
                clarification = payload.clarification
            else:
                instruction, provider = payload.instruction, payload.provider
            if provider not in allowed_providers:
                raise HTTPException(403, "compatible provider is not enabled")

        # Sync FastAPI endpoints run in a thread pool. No identity or workspace
        # guard is held while waiting for external inference.
        try:
            gateway = OpenAICompatibleGateway(GatewayConfig.from_env())
            decision = asyncio.run(parse_intent(instruction, gateway, clarification=clarification))
        except (GatewayError, ValueError, TimeoutError) as exc:
            raise HTTPException(503, "暂时无法解析，请改用下方表单。") from exc

        with self._guard(auth) as current:
            if current != scope:
                raise HTTPException(403, "workspace access changed")
            result: dict[str, object] = decision.model_dump(mode="json")
            if decision.action in {"refuse", "unsupported"}:
                return result
            if decision.action == "clarify" and clarification is not None:
                return {**result, "use_form": True}
            token = uuid.uuid4().hex
            task = None
            if decision.action == "execute":
                assert decision.goal is not None
                if clarification is not None:
                    instruction += "\n补充说明：" + clarification
                task = AgentTask(
                    task_id=f"QUERY-{uuid.uuid4().hex[:12]}", instruction=instruction,
                    goal=decision.goal,
                )
            with self._lock:
                now = time.monotonic()
                while self._pending:
                    first = next(iter(self._pending))
                    if len(self._pending) < 1024 and self._pending[first].expires > now:
                        break
                    del self._pending[first]
                self._pending[token] = _Pending(now + 300, scope, instruction, provider, task)
            return {**result, "preview_id": token, "provider": provider}
