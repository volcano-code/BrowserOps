"""Observe/decide/act loop with finite budgets and independent completion grading."""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Protocol

from pydantic import ValidationError

from .acceptance import acceptance_contract_id, acceptance_contract_sha256
from .budget import BatchBudget
from .completion import completion_error
from .context import ContextLimitExceeded, build_request
from .contracts import AgentAnswer, AgentDecision, AgentTask, Finish, RunLimits, ToolAction
from .gateway import GatewayError, ModelGateway, ModelUsage, OpenAICompatibleGateway
from .grader import DemoReadOnlyGrader, GradeResult
from .selection import SelectionError, build_selection_request, check_scope, parse_selection
from .tools import ToolExecutionError
from .trace import RunJournal, write_json


@dataclass(frozen=True)
class AgentRunResult:
    task_id: str
    status: str
    error_code: str | None
    model_calls: int
    tools_executed: int
    elapsed_seconds: float
    input_tokens: int | None
    output_tokens: int | None
    cost_usd: float | None
    usage_complete: bool
    answer: AgentAnswer | None
    grade: GradeResult | None
    trace_sha256: str

    def to_dict(self) -> dict[str, Any]:
        result = asdict(self)
        result["answer"] = self.answer.model_dump(mode="json") if self.answer else None
        result["grade"] = self.grade.to_dict() if self.grade else None
        return result


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    value: dict[str, object] = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("duplicate JSON key")
        value[key] = item
    return value


def parse_decision(content: str) -> AgentDecision:
    if len(content) > 100_000:
        raise ValueError("model decision exceeds size limit")
    value = json.loads(content, object_pairs_hook=_unique_object)
    return AgentDecision.model_validate(value)


class ExecutionEvidence(Protocol):
    @property
    def blocked_requests(self) -> list[dict[str, str]]: ...

    def evidence_json(self) -> str: ...


class ReadTools(Protocol):
    @property
    def session(self) -> ExecutionEvidence: ...

    async def execute(self, action: ToolAction) -> dict[str, object]: ...


class ReadOnlyAgent:
    def __init__(
        self, gateway: ModelGateway, limits: RunLimits | None = None,
        budget: BatchBudget | None = None, decision_mode: str = "direct",
    ) -> None:
        if decision_mode not in ("direct", "select"):
            raise ValueError("unsupported decision mode")
        self.decision_mode = decision_mode
        self.budget = budget
        self.gateway = gateway
        self.limits = limits or RunLimits()

    async def run(
        self,
        task: AgentTask,
        tools: ReadTools,
        *,
        artifact_dir: str | Path,
        grader: DemoReadOnlyGrader | None = None,
    ) -> AgentRunResult:
        directory = Path(artifact_dir)
        journal = RunJournal(directory)
        started = time.monotonic()
        journal.append("run_started", {
            "task": task.model_dump(mode="json"),
            "acceptance_contract": acceptance_contract_id(task.goal),
            "acceptance_contract_sha256": acceptance_contract_sha256(task.goal),
            "limits": self.limits.model_dump(mode="json"),
            "verification_enabled": grader is not None,
            **({"decision_mode": "select"} if self.decision_mode == "select" else {}),
        })
        observations: list[dict[str, object]] = []
        usages: list[ModelUsage] = []
        calls = 0
        status = "step_limit"
        error_code: str | None = None
        answer: AgentAnswer | None = None
        grade: GradeResult | None = None
        reported_tokens = 0
        domain_reads: list[tuple[ToolAction, dict[str, object]]] = []
        repeated_action: str | None = None
        repetitions = 0
        try:
            async with asyncio.timeout(self.limits.timeout_seconds):
                before = await asyncio.to_thread(grader.capture) if grader else None
                for _ in range(self.limits.max_steps):
                    remaining = self.limits.max_reported_tokens - reported_tokens
                    if remaining < 128:
                        status = "token_limit"
                        break
                    if isinstance(self.gateway, OpenAICompatibleGateway):
                        remaining = min(remaining, self.gateway.config.max_output_tokens)
                    if self.decision_mode == "select":
                        plain = (isinstance(self.gateway, OpenAICompatibleGateway)
                                 and self.gateway.config.response_format == "json_object")
                        request = build_selection_request(
                            task, observations, self.limits, remaining_output_tokens=remaining,
                            plain_json=plain,
                        )
                    else:
                        request = build_request(
                            task, observations, self.limits, remaining_output_tokens=remaining,
                        )
                    if self.budget is not None:
                        self.budget.reserve(request.max_output_tokens)
                    calls += 1
                    journal.append("model_requested", {"call": calls})
                    try:
                        reply = await self.gateway.complete(request)
                    except GatewayError as exc:
                        if exc.usage is not None:
                            usages.append(exc.usage)
                            journal.append("model_usage", {
                                "call": calls, "model": "unavailable", "usage": asdict(exc.usage),
                            })
                            if self.budget is not None:
                                self.budget.settle(exc.usage)
                        raise
                    usages.append(reply.usage)
                    reported_tokens += (reply.usage.input_tokens or 0) + (
                        reply.usage.output_tokens or 0
                    )
                    journal.append("model_usage", {
                        "call": calls, "model": reply.model, "usage": asdict(reply.usage)
                    })
                    if self.budget is not None:
                        self.budget.settle(reply.usage)
                    if reported_tokens > self.limits.max_reported_tokens:
                        status = "token_limit"
                        break
                    if self.decision_mode == "select":
                        decision = parse_selection(reply.content, task.goal, domain_reads)
                        check_scope(decision.action, task.goal, domain_reads)
                        # Persist only the validated model choice. The verifier independently
                        # rebuilds the final answer from the journal's observed rows.
                        journal.append("decision", json.loads(reply.content))
                    else:
                        decision = parse_decision(reply.content)
                        journal.append("decision", decision.model_dump(mode="json"))
                    action = decision.action
                    if isinstance(action, Finish):
                        error_code = completion_error(task.goal, action.answer, domain_reads)
                        if error_code is not None:
                            status = "invalid_completion"
                            break
                        answer = action.answer
                        if grader is not None and before is not None:
                            grade = await asyncio.to_thread(
                                grader.grade,
                                task.goal,
                                [row.model_dump(mode="json") for row in answer.rows],
                                before=before,
                                answer_as_of=answer.as_of,
                            )
                            journal.append("verification", grade.to_dict())
                            status = "verified" if grade.passed else "verification_failed"
                        else:
                            status = "completed_unverified"
                        break
                    fingerprint = action.model_dump_json()
                    repetitions = repetitions + 1 if fingerprint == repeated_action else 1
                    repeated_action = fingerprint
                    if repetitions >= 3:
                        status = "stalled"
                        error_code = "repeated_identical_action"
                        break
                    result = await tools.execute(action)
                    observation: dict[str, object] = {
                        "observation_id": len(observations) + 1,
                        "action": action.model_dump(mode="json"),
                        "result": result,
                    }
                    observations.append(observation)
                    journal.append("observation", observation)
                    if action.name.startswith(("crm.", "support.")):
                        domain_reads.append((action, result))
        except TimeoutError:
            status, error_code = "time_limit", "run_deadline_exceeded"
        except GatewayError as exc:
            status, error_code = "provider_error", exc.code
        except SelectionError as exc:
            error_code = exc.code
            status = {
                "invalid_selection": "invalid_response",
                "selection_scope_mismatch": "policy_blocked",
                "selection_already_read": "policy_blocked",
            }.get(error_code, "invalid_completion")
        except ContextLimitExceeded:
            status, error_code = "context_limit", "context_budget_exceeded"
        except PermissionError:
            status, error_code = "policy_blocked", "read_policy_denied"
        except ToolExecutionError:
            status, error_code = "tool_error", "invalid_domain_observation"
        except (ValidationError, ValueError):
            status, error_code = "invalid_response", "invalid_model_or_tool_payload"
        except asyncio.CancelledError:
            status, error_code = "cancelled", "caller_cancelled"
            raise
        except Exception:
            # Error bodies can include credentials or untrusted provider/page text.
            # The stable code is logged; exception text and model raw output are not.
            status, error_code = "execution_error", "execution_failed"
        finally:
            if self.budget is not None:
                self.budget.close_attempt()
            usage_complete = len(usages) == calls and all(
                usage.input_tokens is not None and usage.output_tokens is not None
                for usage in usages
            )
            input_tokens = (
                sum(usage.input_tokens or 0 for usage in usages) if usage_complete else None
            )
            output_tokens = (
                sum(usage.output_tokens or 0 for usage in usages) if usage_complete else None
            )
            cost_usd = (
                sum(usage.cost_usd or 0.0 for usage in usages)
                if len(usages) == calls and all(usage.cost_usd is not None for usage in usages)
                else None
            )
            journal.append("run_finished", {"status": status, "error_code": error_code})
            result_record = AgentRunResult(
                task_id=task.task_id,
                status=status,
                error_code=error_code,
                model_calls=calls,
                tools_executed=len(observations),
                elapsed_seconds=round(time.monotonic() - started, 6),
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                cost_usd=cost_usd,
                usage_complete=usage_complete,
                answer=answer,
                grade=grade,
                trace_sha256=journal.last_sha256,
            )
            write_json(directory / "run.json", result_record.to_dict())
            write_json(
                directory / "browser-evidence.json", json.loads(tools.session.evidence_json())
            )
            write_json(directory / "blocked-requests.json", tools.session.blocked_requests)
        return result_record
