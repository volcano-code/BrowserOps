"""Verify answer provenance before consulting the separate outcome grader."""

from __future__ import annotations

from collections import Counter

from .contracts import AgentAnswer, FindCustomers, FindTickets, GetCustomer, Goal, ToolAction
from .trace import canonical_json


def covers_goal(action: ToolAction, goal: Goal) -> bool:
    """A successful query must cover the entire requested scope, including empty results."""
    if goal.kind == "customer_lookup":
        if isinstance(action, GetCustomer):
            return action.customer_id == goal.customer_id
        return (
            isinstance(action, FindCustomers)
            and action.priority is None
            and action.inactive_days is None
        )
    if goal.kind == "customer_segment" and isinstance(action, FindCustomers):
        return (action.priority is None or action.priority == goal.priority) and (
            action.inactive_days is None
            or (goal.inactive_days is not None and action.inactive_days <= goal.inactive_days)
        )
    if goal.kind == "ticket_lookup" and isinstance(action, FindTickets):
        return (action.customer_id is None or action.customer_id == goal.customer_id) and (
            action.status is None or action.status == goal.status
        )
    return False


def completion_error(
    goal: Goal,
    answer: AgentAnswer,
    reads: list[tuple[ToolAction, dict[str, object]]],
) -> str | None:
    relevant = [result for action, result in reads if covers_goal(action, goal)]
    if not relevant:
        return "finish_without_relevant_observation"
    observed_rows: set[str] = set()
    for result in relevant:
        rows = result.get("rows")
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            return "answer_not_grounded"
        observed_rows.update(canonical_json(row) for row in rows)
    answer_rows = Counter(canonical_json(row.model_dump(mode="json")) for row in answer.rows)
    if any(row not in observed_rows or count > 1 for row, count in answer_rows.items()):
        return "answer_not_grounded"
    if goal.kind == "customer_segment" and not any(
        result.get("as_of") == answer.as_of for result in relevant
    ):
        return "answer_not_grounded"
    return None
