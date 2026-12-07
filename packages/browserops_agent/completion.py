"""Verify answer provenance before consulting the separate outcome grader."""

from __future__ import annotations

from collections import Counter
from datetime import date, timedelta

from .contracts import (
    AgentAnswer,
    CustomerFollowupCandidatesGoal,
    CustomerLookupGoal,
    CustomerRow,
    CustomerSegmentGoal,
    CustomerSupportOverviewGoal,
    FindCustomers,
    FindTickets,
    GetCustomer,
    Goal,
    TicketRow,
    ToolAction,
)
from .trace import canonical_json


def covers_goal(action: ToolAction, goal: Goal) -> bool:
    """A successful query must cover the entire requested scope, including empty results."""
    if isinstance(goal, (CustomerLookupGoal, CustomerSupportOverviewGoal)):
        if isinstance(action, GetCustomer):
            return action.customer_id == goal.customer_id
        if goal.kind == "customer_support_overview" and isinstance(action, FindTickets):
            return action.status is None and action.customer_id in {None, goal.customer_id}
        return (
            isinstance(action, FindCustomers)
            and action.priority is None
            and action.inactive_days is None
        )
    if isinstance(goal, (CustomerSegmentGoal, CustomerFollowupCandidatesGoal)) and isinstance(
        action, FindCustomers
    ):
        return (action.priority is None or action.priority == goal.priority) and (
            action.inactive_days is None
            or (goal.inactive_days is not None and action.inactive_days <= goal.inactive_days)
        )
    if goal.kind == "ticket_lookup" and isinstance(action, FindTickets):
        return (action.customer_id is None or action.customer_id == goal.customer_id) and (
            action.status is None or action.status == goal.status
        )
    if goal.kind == "customer_followup_candidates" and isinstance(action, FindTickets):
        return action.customer_id is None and action.status in {None, "open"}
    return False


def _join_observations(
    reads: list[tuple[ToolAction, dict[str, object]]],
) -> list[tuple[ToolAction, list[dict], str | None]]:
    """Validate source domains and reject conflicting observations of a record.

    The narrow tools normally enforce these shapes. The completion boundary also
    checks them so replayed/mutated observations cannot turn malformed data into
    an independently unverified join. Dates are observations, never host time.
    """
    validated = []
    seen: dict[str, str] = {}
    customer_dates: set[str] = set()
    for action, result in reads:
        if not isinstance(action, (GetCustomer, FindCustomers, FindTickets)):
            continue
        if set(result) != {"rows", "as_of"} or not isinstance(result["rows"], list):
            raise ValueError("invalid joined observation")
        rows = result["rows"]
        as_of = result["as_of"]
        if isinstance(action, FindCustomers):
            if not isinstance(as_of, str) or date.fromisoformat(as_of).isoformat() != as_of:
                raise ValueError("invalid customer-list date")
            customer_dates.add(as_of)
        elif as_of is not None:
            raise ValueError("unexpected lookup date")
        if len(customer_dates) > 1:
            raise ValueError("conflicting customer-list dates")
        if isinstance(action, GetCustomer) and len(rows) > 1:
            raise ValueError("ambiguous customer lookup")
        typed_rows: list[dict] = []
        identifiers: set[str] = set()
        for row in rows:
            if isinstance(action, FindTickets):
                ticket = TicketRow.model_validate(row)
                date.fromisoformat(ticket.created_at)
                if (
                    action.customer_id is not None and ticket.customer_id != action.customer_id
                ) or (action.status is not None and ticket.status != action.status):
                    raise ValueError("ticket outside query scope")
                record = ticket.model_dump(mode="json")
            else:
                customer = CustomerRow.model_validate(row)
                contacted = date.fromisoformat(customer.last_contact)
                if isinstance(action, GetCustomer):
                    if customer.id != action.customer_id:
                        raise ValueError("customer outside lookup scope")
                elif (
                    action.priority is not None and customer.priority != action.priority
                ) or (
                    action.inactive_days is not None
                    and contacted > date.fromisoformat(str(as_of)) - timedelta(
                        days=action.inactive_days
                    )
                ):
                    raise ValueError("customer outside filter scope")
                record = customer.model_dump(mode="json")
            identifier = str(record["id"])
            serialized = canonical_json(record)
            if identifier in identifiers or seen.get(identifier, serialized) != serialized:
                raise ValueError("duplicate or contradictory observed record")
            identifiers.add(identifier)
            seen[identifier] = serialized
            typed_rows.append(record)
        validated.append((action, typed_rows, as_of))
    return validated


def _consistent_projection(projections: list[list[dict]]) -> list[dict]:
    first = Counter(canonical_json(row) for row in projections[0])
    if any(Counter(canonical_json(row) for row in rows) != first for rows in projections[1:]):
        raise ValueError("covering observations disagree on requested rows")
    return projections[0]


def _joined_completion_error(
    goal: CustomerSupportOverviewGoal | CustomerFollowupCandidatesGoal,
    answer: AgentAnswer,
    reads: list[tuple[ToolAction, dict[str, object]]],
) -> str | None:
    try:
        validated = _join_observations(reads)
        customer_reads = [
            (rows, as_of) for action, rows, as_of in validated
            if isinstance(action, (GetCustomer, FindCustomers)) and covers_goal(action, goal)
        ]
        ticket_reads = [
            rows for action, rows, _ in validated
            if isinstance(action, FindTickets) and covers_goal(action, goal)
        ]
        # An empty answer still needs successful, complete reads of both domains.
        if not customer_reads or not ticket_reads:
            return "finish_without_relevant_observation"
        if goal.kind == "customer_support_overview":
            customers = _consistent_projection([
                [row for row in rows if row["id"] == goal.customer_id]
                for rows, _ in customer_reads
            ])
            tickets = _consistent_projection([
                [row for row in rows if row["customer_id"] == goal.customer_id]
                for rows in ticket_reads
            ])
            if not customers and tickets:
                return "answer_not_grounded"
            expected = customers + tickets
            if answer.as_of is not None:
                return "answer_not_grounded"
        else:
            observed_date = customer_reads[0][1]
            if observed_date is None or answer.as_of != observed_date:
                return "answer_not_grounded"
            cutoff = date.fromisoformat(observed_date) - timedelta(days=goal.inactive_days)
            customers = _consistent_projection([
                [
                    row for row in rows
                    if (goal.priority is None or row["priority"] == goal.priority)
                    and date.fromisoformat(row["last_contact"]) <= cutoff
                ]
                for rows, _ in customer_reads
            ])
            tickets = _consistent_projection([
                [
                    row for row in rows
                    if row["status"] == "open"
                    and (not goal.high_priority_only or row["priority"] == "high")
                ]
                for rows in ticket_reads
            ])
            counts = Counter(row["customer_id"] for row in tickets)
            expected = [row for row in customers if counts[row["id"]] >= goal.min_open_tickets]
        if Counter(canonical_json(row) for row in expected) != Counter(
            canonical_json(row.model_dump(mode="json")) for row in answer.rows
        ):
            return "answer_not_grounded"
    except (TypeError, ValueError, KeyError):
        return "answer_not_grounded"
    return None


def completion_error(
    goal: Goal,
    answer: AgentAnswer,
    reads: list[tuple[ToolAction, dict[str, object]]],
) -> str | None:
    if isinstance(goal, (CustomerSupportOverviewGoal, CustomerFollowupCandidatesGoal)):
        return _joined_completion_error(goal, answer, reads)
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
