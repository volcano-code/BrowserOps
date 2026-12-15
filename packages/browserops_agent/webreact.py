"""Bounded page-level decisions. The model sees control names and progress, never row data."""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path
from typing import Never

from .contracts import AgentTask
from .gateway import GatewayError, ModelGateway, ModelRequest
from .tools import ToolExecutionError
from .trace import RunJournal

PROMPT = """You control a read-only CRM browser. Choose ONE available action from controls.
Complete the active read before moving to the next table. Cover all pages and all fields.
Prefer fewer page visits. For multiple pages prefer expand (25 rows per page, same filters).
read starts collecting the current size. details reveals required missing fields before next.
When missing is nonempty, next is invalid. Use details first. next advances after coverage.
finish_read ends a fully covered table.
reload retries an interrupted load. restore reapplies the approved filters on this page.
stop only when completion is impossible. If rejected, use the latest feedback and replan.
Return only the JSON action. Earlier observations are history, not pending commands."""


class PagePlanner:
    """One shared planning budget and short history for all views of one run."""

    def __init__(
        self,
        task: AgentTask,
        gateway: ModelGateway,
        directory: Path,
        *,
        history: int = 2,
        max_steps: int = 40,
        max_chars: int = 12000,
        max_tokens: int = 65000,
    ):
        if not 0 <= history <= 40 or not 1 <= max_steps <= 50:
            raise ValueError("invalid planning limits")
        self.task = task
        self.gateway = gateway
        self.history = history
        self.max_steps = max_steps
        self.max_chars = max_chars
        self.max_tokens = max_tokens
        self.steps: list[dict] = []
        self.completed: dict[str, int] = {}
        self.inputs = self.outputs = 0
        self.known_usage = True
        self.failure: str | None = None
        self.journal = RunJournal(directory / "react")
        self.journal.append(
            "run_started",
            {
                "task": task.model_dump(),
                "max_steps": max_steps,
                "max_chars": max_chars,
                "max_tokens": max_tokens,
                "history": history,
                "prompt": PROMPT,
            },
        )

    def _context(self, observation: dict, feedback: str) -> tuple[str, int]:
        past = (
            [
                {**s["observation"], "action": s["action"], "outcome": s["outcome"]}
                for s in self.steps[-self.history :]
            ]
            if self.history
            else []
        )
        while True:
            content = json.dumps(
                {
                    "goal": self.task.goal.model_dump(),
                    "completed_tables": self.completed,
                    "decisions_left": self.max_steps - len(self.steps),
                    "recent": past,
                    "feedback": feedback,
                    "current": observation,
                },
                ensure_ascii=False,
                separators=(",", ":"),
            )
            if len(PROMPT) + len(content) <= self.max_chars:
                return content, len(past)
            if not past:
                self.fail("page_context_limit")
            past.pop(0)

    def fail(self, why: str) -> Never:
        self.failure = why
        self.journal.append("planner_stopped", {"code": why})
        raise ToolExecutionError(why)

    def build_request(self, current: dict, feedback: str) -> tuple[ModelRequest, int]:
        content, kept = self._context(current, feedback)
        request = ModelRequest(
            messages=(
                {"role": "system", "content": PROMPT},
                {"role": "user", "content": content},
            ),
            response_schema={
                "type": "object",
                "properties": {"action": {"type": "string", "enum": list(current["controls"])}},
                "additionalProperties": False,
                "required": ["action"],
            },
            max_output_tokens=48,
        )
        return request, kept

    async def choose(self, observation: dict, *, reject: dict[str, str] | None = None) -> str:
        """Retry one unusable choice. Never auto-substitute an action for the model."""
        controls = dict(observation["controls"])
        feedback = ""
        for _ in range(2):
            if len(self.steps) >= self.max_steps:
                self.fail("page_step_limit")
            current = {**observation, "controls": dict(controls)}
            request, kept = self.build_request(current, feedback)
            step = {
                "step": len(self.steps) + 1,
                "observation": current,
                "feedback": feedback,
                "kept": kept,
                "evicted": len(self.steps) - kept,
                "chars": sum(len(m["content"]) for m in request.messages),
                "action": None,
                "outcome": "pending",
            }
            self.steps.append(step)
            self.journal.append(
                "request",
                {"step": len(self.steps), "context": json.loads(request.messages[-1]["content"])},
            )
            try:
                reply = await self.gateway.complete(request)
            except GatewayError as exc:
                self.known_usage = False
                step["outcome"] = exc.code
                self.fail(exc.code)
            usage = reply.usage
            self.inputs += usage.input_tokens or 0
            self.outputs += usage.output_tokens or 0
            step.update(model=reply.model, usage=asdict(usage))
            if usage.input_tokens is None or usage.output_tokens is None:
                self.known_usage = False
                self.fail("missing_page_usage")
            if self.inputs + self.outputs > self.max_tokens:
                self.fail("page_token_limit")
            try:
                pairs = json.loads(reply.content, object_pairs_hook=list)
                if not (
                    isinstance(pairs, list)
                    and len(pairs) == 1
                    and isinstance(pairs[0], tuple)
                    and pairs[0][0] == "action"
                    and isinstance(pairs[0][1], str)
                    and pairs[0][1] in controls
                ):
                    raise ValueError
                action = pairs[0][1]
                feedback = (reject or {}).get(action, "")
                step["action"] = action
            except (ValueError, RecursionError):
                feedback = "Invalid selection. Choose one visible action from controls."
            step["outcome"] = feedback or "accepted"
            self.journal.append("decision", step)
            if not feedback:
                return step["action"]
            if step["action"] in controls:
                del controls[step["action"]]
                if not controls:
                    self.fail("no_valid_choice")
        self.fail("repeated_invalid_choice")

    def close(self, status: str) -> dict:
        self.journal.append("run_finished", {"status": status, "calls": len(self.steps)})
        return {
            "steps": self.steps,
            "history": self.history,
            "calls": len(self.steps),
            "input_tokens": self.inputs if self.known_usage else None,
            "output_tokens": self.outputs if self.known_usage else None,
            "trace_sha256": self.journal.last_sha256,
        }
