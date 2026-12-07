"""Business joins need both sources, complete answers, and independent grading."""

from __future__ import annotations

import copy
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest
from pydantic import ValidationError

from browserops_agent.completion import completion_error
from browserops_agent.context import build_request
from browserops_agent.contracts import (
    AgentAnswer,
    AgentTask,
    CustomerFollowupCandidatesGoal,
    CustomerSupportOverviewGoal,
    FindCustomers,
    FindTickets,
    Finish,
    GetCustomer,
    RunLimits,
    ToolAction,
)
from browserops_agent.fixture import FixtureGateway
from browserops_agent.grader import DemoReadOnlyGrader
from browserops_agent.runtime import parse_decision
from browserops_demo.store import DemoStore

AS_OF = "2026-11-30"


@pytest.fixture
def joined_store(tmp_path: Path) -> Iterator[DemoStore]:
    store = DemoStore(tmp_path / "joined.sqlite3")
    customers = [
        ("CUST-1001", "high", "2026-11-16"),  # Inclusive 14-day boundary.
        ("CUST-1002", "high", "2026-11-15"),
        ("CUST-1003", "medium", "2026-11-14"),
        ("CUST-1004", "high", "2026-11-17"),  # Too recent for the default goal.
        ("CUST-1005", "high", "2026-10-31"),  # No tickets.
        ("CUST-1006", "high", "2026-10-31"),  # Closed-only support history.
    ]
    tickets = [
        ("TKT-1001", "CUST-1001", "normal", "open"),
        ("TKT-1002", "CUST-1001", "high", "open"),
        ("TKT-1003", "CUST-1001", "high", "closed"),
        ("TKT-1004", "CUST-1002", "high", "open"),
        ("TKT-1005", "CUST-1002", "high", "open"),
        ("TKT-1006", "CUST-1003", "high", "open"),
        ("TKT-1007", "CUST-1004", "high", "open"),
        ("TKT-1008", "CUST-1004", "high", "open"),
        ("TKT-1009", "CUST-1006", "high", "closed"),
    ]
    with sqlite3.connect(store.db_path) as connection:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("DELETE FROM tickets")
        connection.execute("DELETE FROM customers")
        connection.executemany(
            "INSERT INTO customers VALUES (?, ?, ?, ?, 'active', 'case-owner', ?)",
            [(identifier, identifier, f"{identifier}@example.test", priority, contacted)
             for identifier, priority, contacted in customers],
        )
        connection.executemany(
            "INSERT INTO tickets VALUES (?, ?, 'Untrusted support title', ?, ?, '2026-11-29')",
            tickets,
        )
    try:
        yield store
    finally:
        store.close()


def _customers(store: DemoStore, *identifiers: str) -> list[dict]:
    records = {row["id"]: row for row in store.list_customers()}
    return [records[identifier] for identifier in identifiers]


def _broad_reads(store: DemoStore) -> list[tuple[ToolAction, dict[str, object]]]:
    return [
        (
            FindCustomers(name="crm.find_customers", priority=None, inactive_days=None),
            {"rows": store.list_customers(), "as_of": AS_OF},
        ),
        (
            FindTickets(name="support.find_tickets", customer_id=None, status=None),
            {"rows": store.list_tickets(), "as_of": None},
        ),
    ]


def _answer(rows: list[dict], as_of: str | None = AS_OF) -> AgentAnswer:
    return AgentAnswer.model_validate({"rows": rows, "as_of": as_of})


@pytest.mark.parametrize(
    ("parameters", "expected"),
    [
        ({}, ["CUST-1001", "CUST-1002", "CUST-1003"]),
        ({"priority": "high"}, ["CUST-1001", "CUST-1002"]),
        ({"min_open_tickets": 2}, ["CUST-1001", "CUST-1002"]),
        ({"min_open_tickets": 2, "high_priority_only": True}, ["CUST-1002"]),
        ({"inactive_days": 15, "priority": "high"}, ["CUST-1002"]),
        ({"inactive_days": 0}, ["CUST-1001", "CUST-1002", "CUST-1003", "CUST-1004"]),
        ({"priority": "medium", "high_priority_only": True}, ["CUST-1003"]),
        ({"min_open_tickets": 3}, []),
        ({"inactive_days": 365}, []),
    ],
)
def test_followup_candidates_join_priority_clock_and_open_ticket_threshold(
    joined_store: DemoStore, parameters: dict, expected: list[str]
) -> None:
    goal = CustomerFollowupCandidatesGoal.model_validate(parameters)
    rows = _customers(joined_store, *expected)
    grader = DemoReadOnlyGrader(joined_store.db_path)
    grade = grader.grade(goal, rows, before=grader.capture(), answer_as_of=AS_OF)
    assert grade.passed
    assert grade.expected_count == len(expected)
    assert grade.acceptance_contract == "browserops.customer_followup_candidates.v1"
    assert completion_error(goal, _answer(rows), _broad_reads(joined_store)) is None


@pytest.mark.parametrize(
    ("customer_id", "ticket_ids"),
    [
        ("CUST-1001", ["TKT-1001", "TKT-1002", "TKT-1003"]),
        ("CUST-1005", []),
        ("CUST-1006", ["TKT-1009"]),
        ("CUST-9999", []),
    ],
)
def test_overview_returns_complete_customer_and_all_status_support_history(
    joined_store: DemoStore, customer_id: str, ticket_ids: list[str]
) -> None:
    goal = CustomerSupportOverviewGoal(customer_id=customer_id)
    customers = _customers(joined_store, customer_id) if customer_id != "CUST-9999" else []
    all_tickets = {row["id"]: row for row in joined_store.list_tickets()}
    rows = customers + [all_tickets[identifier] for identifier in ticket_ids]
    grader = DemoReadOnlyGrader(joined_store.db_path)
    grade = grader.grade(goal, list(reversed(rows)), before=grader.capture())
    assert grade.passed
    assert grade.acceptance_contract == "browserops.customer_support_overview.v1"
    assert completion_error(goal, _answer(rows, None), _broad_reads(joined_store)) is None


@pytest.mark.parametrize("mutation", ["omitted", "duplicate", "foreign", "forged"])
def test_overview_rejects_incomplete_duplicate_foreign_and_altered_answers(
    joined_store: DemoStore, mutation: str
) -> None:
    goal = CustomerSupportOverviewGoal(customer_id="CUST-1001")
    rows = _customers(joined_store, "CUST-1001") + joined_store.list_tickets(
        customer_id="CUST-1001"
    )
    if mutation == "omitted":
        rows.pop()
    elif mutation == "duplicate":
        rows.append(dict(rows[0]))
    elif mutation == "foreign":
        rows += joined_store.list_tickets(customer_id="CUST-1002")
    else:
        rows[0]["owner"] = "invented-owner"
    grader = DemoReadOnlyGrader(joined_store.db_path)
    grade = grader.grade(goal, rows, before=grader.capture())
    assert not grade.passed
    assert "answer_mismatch" in grade.codes
    assert completion_error(goal, _answer(rows, None), _broad_reads(joined_store)) == (
        "answer_not_grounded"
    )


@pytest.mark.parametrize("mutation", ["empty", "missing", "recent", "closed", "duplicate"])
def test_followup_candidates_reject_omissions_and_nonqualifying_customers(
    joined_store: DemoStore, mutation: str
) -> None:
    goal = CustomerFollowupCandidatesGoal(priority="high", min_open_tickets=2)
    identifiers = ["CUST-1001", "CUST-1002"]
    if mutation == "empty":
        identifiers = []
    elif mutation == "missing":
        identifiers.pop()
    elif mutation == "recent":
        identifiers.append("CUST-1004")
    elif mutation == "closed":
        identifiers.append("CUST-1006")
    else:
        identifiers.append("CUST-1001")
    rows = _customers(joined_store, *identifiers)
    grader = DemoReadOnlyGrader(joined_store.db_path)
    grade = grader.grade(goal, rows, before=grader.capture(), answer_as_of=AS_OF)
    assert not grade.passed
    assert "answer_mismatch" in grade.codes
    assert completion_error(goal, _answer(rows), _broad_reads(joined_store)) == (
        "answer_not_grounded"
    )


@pytest.mark.parametrize("goal_kind", ["overview", "candidates"])
@pytest.mark.parametrize("omitted_domain", ["customers", "tickets", "both"])
def test_even_empty_join_answers_require_both_domain_reads(
    joined_store: DemoStore, goal_kind: str, omitted_domain: str
) -> None:
    goal = (
        CustomerSupportOverviewGoal(customer_id="CUST-9999")
        if goal_kind == "overview" else CustomerFollowupCandidatesGoal(inactive_days=365)
    )
    reads = _broad_reads(joined_store)
    if omitted_domain == "customers":
        reads = reads[1:]
    elif omitted_domain == "tickets":
        reads = reads[:1]
    else:
        reads = []
    answer = _answer([], None if goal_kind == "overview" else AS_OF)
    assert completion_error(goal, answer, reads) == "finish_without_relevant_observation"


@pytest.mark.parametrize(
    ("goal", "customer_action", "ticket_action"),
    [
        (
            CustomerSupportOverviewGoal(customer_id="CUST-9999"),
            GetCustomer(name="crm.get_customer", customer_id="CUST-1005"),
            FindTickets(name="support.find_tickets", customer_id="CUST-9999", status=None),
        ),
        (
            CustomerSupportOverviewGoal(customer_id="CUST-9999"),
            GetCustomer(name="crm.get_customer", customer_id="CUST-9999"),
            FindTickets(name="support.find_tickets", customer_id="CUST-9999", status="open"),
        ),
        (
            CustomerFollowupCandidatesGoal(priority=None, inactive_days=14),
            FindCustomers(name="crm.find_customers", priority="high", inactive_days=14),
            FindTickets(name="support.find_tickets", customer_id=None, status="open"),
        ),
        (
            CustomerFollowupCandidatesGoal(inactive_days=14),
            FindCustomers(name="crm.find_customers", priority=None, inactive_days=15),
            FindTickets(name="support.find_tickets", customer_id=None, status="open"),
        ),
        (
            CustomerFollowupCandidatesGoal(),
            FindCustomers(name="crm.find_customers", priority=None, inactive_days=14),
            FindTickets(name="support.find_tickets", customer_id="CUST-1001", status="open"),
        ),
    ],
)
def test_narrow_or_unrelated_reads_do_not_prove_join_completeness(
    goal, customer_action, ticket_action
) -> None:
    as_of = AS_OF if isinstance(customer_action, FindCustomers) else None
    reads = [
        (customer_action, {"rows": [], "as_of": as_of}),
        (ticket_action, {"rows": [], "as_of": None}),
    ]
    assert completion_error(goal, _answer([], as_of), reads) == (
        "finish_without_relevant_observation"
    )


@pytest.mark.parametrize(
    "corruption",
    ["duplicate", "wrong_type", "invalid_calendar", "invalid_as_of", "conflicting_record",
     "conflicting_clock", "missing_row_second_read", "outside_scope", "missing_as_of"],
)
def test_malformed_or_contradictory_join_observations_are_rejected(
    joined_store: DemoStore, corruption: str
) -> None:
    goal = CustomerFollowupCandidatesGoal(priority="high", min_open_tickets=2)
    reads = copy.deepcopy(_broad_reads(joined_store))
    customer_rows = reads[0][1]["rows"]
    assert isinstance(customer_rows, list)
    if corruption == "duplicate":
        customer_rows.append(dict(customer_rows[0]))
    elif corruption == "wrong_type":
        customer_rows[0]["owner"] = True
    elif corruption == "invalid_calendar":
        customer_rows[-1]["last_contact"] = "2026-02-31"
    elif corruption == "invalid_as_of":
        reads[0][1]["as_of"] = "2026-02-31"
    elif corruption in {"conflicting_record", "conflicting_clock", "missing_row_second_read"}:
        extra = copy.deepcopy(reads[0])
        extra_rows = extra[1]["rows"]
        assert isinstance(extra_rows, list)
        if corruption == "conflicting_record":
            extra_rows[0]["owner"] = "a different observed owner"
        elif corruption == "conflicting_clock":
            extra[1]["as_of"] = "2026-12-01"
        else:
            extra_rows.pop(0)
        reads.append(extra)
    elif corruption == "outside_scope":
        reads[1] = (
            FindTickets(name="support.find_tickets", customer_id=None, status="open"),
            reads[1][1],  # The supplied rows still contain closed tickets.
        )
    else:
        del reads[0][1]["as_of"]
    rows = _customers(joined_store, "CUST-1001", "CUST-1002")
    assert completion_error(goal, _answer(rows), reads) == "answer_not_grounded"


@pytest.mark.parametrize("answer_as_of", [None, "2026-12-01"])
def test_followup_date_is_mandatory_and_must_match_observed_clock(
    joined_store: DemoStore, answer_as_of: str | None
) -> None:
    goal = CustomerFollowupCandidatesGoal(priority="high")
    rows = _customers(joined_store, "CUST-1001", "CUST-1002")
    grader = DemoReadOnlyGrader(joined_store.db_path)
    grade = grader.grade(goal, rows, before=grader.capture(), answer_as_of=answer_as_of)
    assert grade.codes == ("as_of_mismatch",)
    assert completion_error(goal, _answer(rows, answer_as_of), _broad_reads(joined_store)) == (
        "answer_not_grounded"
    )


def test_overview_date_must_be_null_even_when_customer_list_supplies_clock(
    joined_store: DemoStore,
) -> None:
    goal = CustomerSupportOverviewGoal(customer_id="CUST-1005")
    rows = _customers(joined_store, "CUST-1005")
    grader = DemoReadOnlyGrader(joined_store.db_path)
    assert grader.grade(goal, rows, before=grader.capture(), answer_as_of=AS_OF).codes == (
        "as_of_mismatch",
    )
    assert completion_error(goal, _answer(rows, AS_OF), _broad_reads(joined_store)) == (
        "answer_not_grounded"
    )


def test_join_grader_recomputes_raw_tables_and_detects_business_mutation(
    joined_store: DemoStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    goal = CustomerFollowupCandidatesGoal(priority="high", min_open_tickets=2)
    rows = _customers(joined_store, "CUST-1001", "CUST-1002")
    grader = DemoReadOnlyGrader(joined_store.db_path)
    before = grader.capture()
    monkeypatch.setattr(DemoStore, "list_customers", lambda *_a, **_k: [])
    monkeypatch.setattr(DemoStore, "list_tickets", lambda *_a, **_k: [])
    assert grader.grade(goal, rows, before=before, answer_as_of=AS_OF).passed
    with sqlite3.connect(joined_store.db_path) as connection:
        connection.execute("UPDATE tickets SET status='closed' WHERE id='TKT-1001'")
    result = grader.grade(goal, rows, before=before, answer_as_of=AS_OF)
    assert result.codes == ("business_state_changed",)


@pytest.mark.parametrize(
    "goal",
    [
        CustomerSupportOverviewGoal(customer_id="CUST-1001"),
        CustomerSupportOverviewGoal(customer_id="CUST-9999"),
        CustomerFollowupCandidatesGoal(priority="high", min_open_tickets=2),
        CustomerFollowupCandidatesGoal(min_open_tickets=2, high_priority_only=True),
        CustomerFollowupCandidatesGoal(inactive_days=365),
    ],
)
async def test_fixture_joins_observations_then_screenshots_without_expected_row_access(
    joined_store: DemoStore, goal
) -> None:
    task = AgentTask(task_id="custom-business-task", instruction="Use this typed goal.", goal=goal)
    observations = []
    reads = []
    gateway = FixtureGateway()
    for call in range(4):
        request = build_request(task, observations, RunLimits(), remaining_output_tokens=8192)
        decision = parse_decision((await gateway.complete(request)).content)
        action = decision.action
        if isinstance(action, Finish):
            assert call == 3
            assert completion_error(goal, action.answer, reads) is None
            grader = DemoReadOnlyGrader(joined_store.db_path)
            assert grader.grade(
                goal, [row.model_dump(mode="json") for row in action.answer.rows],
                before=grader.capture(), answer_as_of=action.answer.as_of,
            ).passed
            break
        if isinstance(action, GetCustomer):
            row = joined_store.get_customer(action.customer_id)
            result = {"rows": [row] if row else [], "as_of": None}
        elif isinstance(action, FindCustomers):
            result = {
                "rows": joined_store.list_customers(action.priority, action.inactive_days),
                "as_of": AS_OF,
            }
        elif isinstance(action, FindTickets):
            result = {
                "rows": joined_store.list_tickets(
                    customer_id=action.customer_id, status=action.status
                ),
                "as_of": None,
            }
        else:
            assert action.name == "browser.screenshot"
            assert call == 2
            result = {"path": "synthetic-step.png"}
        observations.append({
            "observation_id": call + 1, "action": action.model_dump(mode="json"), "result": result
        })
        if action.name.startswith(("crm.", "support.")):
            reads.append((action, result))
    else:
        pytest.fail("fixture did not finish after two domain reads and a screenshot")


@pytest.mark.parametrize(
    "invalid",
    [{"inactive_days": None}, {"inactive_days": -1}, {"inactive_days": 366},
     {"min_open_tickets": 0}, {"min_open_tickets": 61}, {"min_open_tickets": True},
     {"high_priority_only": "true"}, {"priority": "urgent"}, {"write_followups": True}],
)
def test_followup_goal_rejects_unbounded_or_ambiguous_parameters(invalid: dict) -> None:
    with pytest.raises(ValidationError):
        CustomerFollowupCandidatesGoal.model_validate(invalid)
