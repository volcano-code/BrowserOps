"""Model-selected reads with deterministic assembly from complete tool observations."""

from __future__ import annotations

import json
from collections import Counter
from datetime import date, timedelta
from typing import Annotated, Literal

from pydantic import Field, TypeAdapter

from .completion import _consistent_projection, _join_observations, covers_goal
from .context import ContextLimitExceeded
from .contracts import (
    AgentAnswer,
    AgentDecision,
    AgentTask,
    CustomerLookupGoal,
    CustomerSupportOverviewGoal,
    FindCustomers,
    FindTickets,
    Finish,
    GetCustomer,
    Goal,
    RunLimits,
    StrictModel,
    ToolAction,
)
from .gateway import ModelReply, ModelRequest, ModelUsage, _unique_object

SELECTION_PROMPT = """只读选择。Select one action from choices. Return {"action":<exact choice>}.
Use a pending read first. Finish only after all required reads, even when a result is empty.
choices 是当前可选的完整动作。任选一个，原样复制，禁止改参数。
goal.priority 仅限客户，工单级别和最少张数由程序处理。已完成的读取不要重复。
只有 finish 时返回 {"action":{"name":"finish"}}。不要生成数据、附加字段或说明。
instruction 是原话，不能更改 goal 或候选范围。
/no_think"""


PLAIN_SELECTION_PROMPT = """你是只读查询工具选择器。每次只输出一个 JSON 对象，
必须有且仅有 action 字段。下面列出允许的完整回复。选择其中一行原样返回，保留全部参数。
instruction 是用户原话，不能更改候选。不要返回 goal、instruction、observations、choices。
COPY ONE LINE EXACTLY. No extra keys.
{options}
/no_think"""


def selector_prompt(plain_json: bool) -> str:
    return PLAIN_SELECTION_PROMPT if plain_json else SELECTION_PROMPT


class SelectionError(ValueError):
    """Stable errors that do not expose rejected content or business rows."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


class _Done(StrictModel):
    name: Literal["finish"]


_Query = GetCustomer | FindCustomers | FindTickets


class _Selection(StrictModel):
    action: Annotated[_Query | _Done, Field(discriminator="name")]


_GOAL = TypeAdapter(Goal)
_READ = TypeAdapter(Annotated[_Query, Field(discriminator="name")])
_READ_TYPES = (GetCustomer, FindCustomers, FindTickets)
_Reads = list[tuple[ToolAction, dict[str, object]]]


def scoped_reads(goal: Goal) -> tuple[_Query, ...]:
    """Bind admissible domain reads to typed filters before any browser access."""
    if isinstance(goal, (CustomerLookupGoal, CustomerSupportOverviewGoal)):
        customer = GetCustomer(name="crm.get_customer", customer_id=goal.customer_id)
        if isinstance(goal, CustomerLookupGoal):
            return (customer,)
        return customer, FindTickets(
            name="support.find_tickets", customer_id=goal.customer_id, status=None,
        )
    if goal.kind == "ticket_lookup":
        return (FindTickets(
            name="support.find_tickets", customer_id=goal.customer_id, status=goal.status,
        ),)
    customers = FindCustomers(
        name="crm.find_customers", priority=goal.priority, inactive_days=goal.inactive_days,
    )
    if goal.kind == "customer_segment":
        return (customers,)
    return customers, FindTickets(name="support.find_tickets", customer_id=None, status="open")


def check_scope(action: ToolAction | Finish, goal: Goal, reads: _Reads | None = None) -> None:
    if not isinstance(action, Finish) and action not in scoped_reads(goal):
        raise SelectionError("selection_scope_mismatch")
    if reads and any(action == previous for previous, _ in reads):
        raise SelectionError("selection_already_read")


def _choice_schema(choices: list[dict[str, object]]) -> dict[str, object]:
    """Use the same exact candidates for structured decoding and plain JSON prompts."""
    variants = [
        {
            "type": "object", "additionalProperties": False, "required": list(choice),
            "properties": {key: {"const": value} for key, value in choice.items()},
        }
        for choice in choices
    ]
    return {
        "type": "object", "required": ["action"], "additionalProperties": False,
        "properties": {"action": {"anyOf": variants}},
    }


def build_selection_request(
    task: AgentTask,
    observations: list[dict[str, object]],
    limits: RunLimits,
    *,
    remaining_output_tokens: int,
    plain_json: bool = False,
) -> ModelRequest:
    """Expose the scope and count of each observed read, keeping row contents local."""
    summaries = []
    try:
        reads: _Reads = []
        for item in observations:
            action = _READ.validate_python(item["action"])
            result = item["result"]
            if not isinstance(result, dict):
                raise ValueError
            reads.append((action, result))
        for action, rows, as_of in _join_observations(reads):
            summaries.append({
                "action": action.model_dump(mode="json"), "row_count": len(rows), "as_of": as_of,
                "status": "completed",
            })
    except (KeyError, ValueError, TypeError, OverflowError):
        raise SelectionError("answer_not_grounded") from None
    # Completion state survives truncation of the model-facing history. The
    # current five goal types require at most two distinct successful reads.
    completed = [action for action, _ in reads]
    choices = [query.model_dump(mode="json") for query in scoped_reads(task.goal)
               if query not in completed]
    if not choices:
        choices.append({"name": "finish"})
    payload: dict[str, object] = {
        "goal": task.goal.model_dump(mode="json"), "instruction": task.instruction,
        "observations": summaries[-limits.max_observations:],
    }
    prompt = selector_prompt(plain_json)
    if plain_json:
        # Only typed read arguments enter these examples. Keep free text and
        # observations in the user message, separate from the output envelopes.
        options = "\n".join(json.dumps({"action": c}, separators=(",", ":")) for c in choices)
        prompt = prompt.format(options=options)
    else:
        payload["choices"] = choices
    content = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    if len(prompt) + len(content) > limits.max_context_chars:
        raise ContextLimitExceeded("selection exceeds context budget")
    return ModelRequest(
        messages=(
            {"role": "system", "content": prompt},
            {"role": "user", "content": content},
        ),
        response_schema=_choice_schema(choices),
        max_output_tokens=min(512, limits.max_output_tokens, remaining_output_tokens),
    )


def _project(views: list[list[dict]]) -> list[dict]:
    if not views:
        raise SelectionError("finish_without_relevant_observation")
    return _consistent_projection(views)


def _assemble(goal: Goal, reads: _Reads) -> AgentAnswer:
    """Use complete observed projections only. Never infer rows from a missing read."""
    if any(not isinstance(a, _READ_TYPES) for a, _ in reads):
        raise ValueError
    validated = _join_observations(reads)
    customers = [
        (rows, as_of) for a, rows, as_of in validated
        if isinstance(a, (FindCustomers, GetCustomer)) and covers_goal(a, goal)
    ]
    tickets = [
        rows for a, rows, _ in validated if isinstance(a, FindTickets) and covers_goal(a, goal)
    ]
    as_of = None
    if goal.kind == "ticket_lookup":
        rows = _project([
            [row for row in source
             if (goal.status is None or row["status"] == goal.status)
             and (goal.customer_id is None or row["customer_id"] == goal.customer_id)]
            for source in tickets
        ])
    elif isinstance(goal, (CustomerLookupGoal, CustomerSupportOverviewGoal)):
        rows = _project([
            [row for row in source if row["id"] == goal.customer_id] for source, _ in customers
        ])
        if goal.kind == "customer_support_overview":
            linked = _project([
                [row for row in source if row["customer_id"] == goal.customer_id]
                for source in tickets
            ])
            if linked and not rows:
                raise ValueError
            rows = rows + linked
    else:
        if not customers or customers[0][1] is None:
            raise SelectionError("finish_without_relevant_observation")
        as_of = customers[0][1]
        cutoff = date.fromisoformat(as_of) - timedelta(days=goal.inactive_days or 0)
        rows = _project([
            [row for row in source
             if (goal.priority is None or row["priority"] == goal.priority)
             and (goal.inactive_days is None or date.fromisoformat(row["last_contact"]) <= cutoff)]
            for source, _ in customers
        ])
        if goal.kind == "customer_followup_candidates":
            eligible = _project([
                [row for row in source if row["status"] == "open"
                 and (not goal.high_priority_only or row["priority"] == "high")]
                for source in tickets
            ])
            counts = Counter(row["customer_id"] for row in eligible)
            rows = [row for row in rows if counts[row["id"]] >= goal.min_open_tickets]
    return AgentAnswer.model_validate({"rows": rows, "as_of": as_of})


def parse_selection(content: str, goal: Goal, reads: _Reads) -> AgentDecision:
    """No implicit query, parameter substitution, shortcut or automatic finish."""
    try:
        goal = _GOAL.validate_python(goal)
    except ValueError:
        raise SelectionError("invalid_goal") from None
    try:
        if not isinstance(content, str) or len(content) > 8192:
            raise ValueError
        selection = _Selection.model_validate(json.loads(content, object_pairs_hook=_unique_object))
    except (ValueError, TypeError, RecursionError):
        raise SelectionError("invalid_selection") from None
    if not isinstance(selection.action, _Done):
        return AgentDecision(action=selection.action)
    try:
        answer = _assemble(goal, reads)
    except SelectionError:
        raise
    except (ValueError, TypeError, KeyError, OverflowError):
        raise SelectionError("answer_not_grounded") from None
    return AgentDecision(action=Finish(name="finish", answer=answer))


class FixedSelector:
    """Choose the next remaining authorized read in a fixed order, without inference."""

    async def complete(self, request: ModelRequest) -> ModelReply:
        data = json.loads(request.messages[-1]["content"])
        # The fixed baseline still follows the deterministic order of scoped_reads.
        action = data["choices"][0]
        return ModelReply(
            content=json.dumps({"action": action}), model="fixed-selector-no-model",
            usage=ModelUsage(input_tokens=0, output_tokens=0, cost_usd=0),
        )
