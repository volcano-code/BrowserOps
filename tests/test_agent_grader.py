"""Business outcomes are checked independently of browser/model claims."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from datetime import date
from pathlib import Path

import pytest

from browserops_agent.contracts import (
    CustomerLookupGoal,
    CustomerSegmentGoal,
    TicketLookupGoal,
)
from browserops_agent.grader import DemoReadOnlyGrader
from browserops_demo.store import DemoStore


@pytest.fixture
def isolated_store(tmp_path: Path) -> Iterator[DemoStore]:
    store = DemoStore(tmp_path / "grading.sqlite3")
    try:
        yield store
    finally:
        store.close()


def test_lookup_is_checked_against_raw_snapshot_not_application_filter(
    isolated_store: DemoStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    grader = DemoReadOnlyGrader(isolated_store.db_path)
    before = grader.capture()
    customer = isolated_store.get_customer("CUST-0005")
    assert customer is not None
    monkeypatch.setattr(DemoStore, "get_customer", lambda *_args, **_kwargs: None)
    goal = CustomerLookupGoal(kind="customer_lookup", customer_id="CUST-0005")

    result = grader.grade(goal, [customer], before=before)

    assert result.passed
    assert result.expected_count == result.actual_count == 1
    assert result.before_sha256 == result.after_sha256
    assert result.to_dict()["passed"] is True
    forged = {**customer, "owner": "hallucinated-owner"}
    failure = grader.grade(goal, [forged], before=before)
    assert not failure.passed
    assert failure.missing_count == failure.unexpected_count == 1


@pytest.mark.parametrize("change", ["missing", "duplicate", "extra_column", "wrong_type"])
def test_exact_matching_rejects_incomplete_duplicate_and_forged_rows(
    isolated_store: DemoStore, change: str
) -> None:
    grader = DemoReadOnlyGrader(isolated_store.db_path)
    before = grader.capture()
    goal = CustomerSegmentGoal(kind="customer_segment", priority="high", inactive_days=14)
    rows = isolated_store.list_customers(priority="high", inactive_days=14)
    if change == "missing":
        rows.pop()
    elif change == "duplicate":
        rows.append(dict(rows[0]))
    elif change == "extra_column":
        rows[0]["confidence"] = "high"
    elif change == "wrong_type":
        rows[0]["priority"] = True

    result = grader.grade(goal, rows, before=before, answer_as_of="2026-11-30")

    assert not result.passed
    assert "answer_mismatch" in result.codes
    if change == "duplicate":
        assert "duplicate_rows" in result.codes


def test_full_segment_accepts_different_order_and_fixed_date_boundary(
    isolated_store: DemoStore,
) -> None:
    grader = DemoReadOnlyGrader(isolated_store.db_path)
    before = grader.capture()
    goal = CustomerSegmentGoal(kind="customer_segment", priority="high", inactive_days=15)
    rows = isolated_store.list_customers(priority="high", inactive_days=15)
    assert len(rows) == 16
    assert any(row["id"] == "CUST-0005" for row in rows)
    result = grader.grade(goal, list(reversed(rows)), before=before, answer_as_of="2026-11-30")
    assert result.passed

    stricter = CustomerSegmentGoal(kind="customer_segment", priority="high", inactive_days=16)
    failure = grader.grade(stricter, rows, before=before, answer_as_of="2026-11-30")
    assert not failure.passed
    assert failure.expected_count == 12


@pytest.mark.parametrize("answer_as_of", [None, "2026-12-01", "not-a-date"])
def test_inactivity_answer_must_declare_fixture_clock(
    isolated_store: DemoStore, answer_as_of: str | None
) -> None:
    grader = DemoReadOnlyGrader(isolated_store.db_path)
    goal = CustomerSegmentGoal(kind="customer_segment", priority="low", inactive_days=30)
    result = grader.grade(
        goal,
        isolated_store.list_customers(priority="low", inactive_days=30),
        before=grader.capture(),
        answer_as_of=answer_as_of,
    )
    assert result.codes == ("as_of_mismatch",)


def test_ticket_answer_requires_complete_filtered_set(isolated_store: DemoStore) -> None:
    grader = DemoReadOnlyGrader(isolated_store.db_path)
    before = grader.capture()
    goal = TicketLookupGoal(kind="ticket_lookup", status="open")
    rows = isolated_store.list_tickets(status="open")
    assert len(rows) == 40
    assert grader.grade(goal, rows, before=before).passed
    assert not grader.grade(goal, rows[:1], before=before).passed
    assert not grader.grade(goal, [], before=before).passed


def test_empty_answer_succeeds_only_for_a_truly_empty_query(isolated_store: DemoStore) -> None:
    grader = DemoReadOnlyGrader(isolated_store.db_path)
    before = grader.capture()
    no_tickets = TicketLookupGoal(kind="ticket_lookup", customer_id="CUST-0100", status="open")
    unknown_customer = CustomerLookupGoal(kind="customer_lookup", customer_id="CUST-9999")
    assert grader.grade(no_tickets, [], before=before).passed
    assert grader.grade(unknown_customer, [], before=before).passed
    assert not grader.grade(
        CustomerLookupGoal(kind="customer_lookup", customer_id="CUST-0005"),
        [],
        before=before,
    ).passed


@pytest.mark.parametrize(
    ("table", "column"),
    [("customers", "owner"), ("tickets", "title"), ("approvals", "reason"), ("followups", "title")],
)
def test_state_hash_covers_every_business_table_even_without_count_changes(
    isolated_store: DemoStore, table: str, column: str
) -> None:
    approval, _ = isolated_store.create_approval(
        customer_id="CUST-0005",
        title="A pre-existing followup",
        reason="Grader fixture",
        idempotency_key="grader-fixture-idempotency",
    )
    isolated_store.approve_approval(approval["id"], "fixture-approver")
    grader = DemoReadOnlyGrader(isolated_store.db_path)
    before = grader.capture()
    rows = [row for row in before.rows("customers") if row["id"] == "CUST-0005"]
    with sqlite3.connect(isolated_store.db_path) as connection:
        # Identifiers come only from the literal parametrization above.
        connection.execute(f"UPDATE {table} SET {column} = ?", ("Unexpected change",))

    result = grader.grade(
        CustomerLookupGoal(kind="customer_lookup", customer_id="CUST-0005"),
        rows,
        before=before,
    )

    assert result.codes == ("business_state_changed",)
    assert result.before_sha256 != result.after_sha256


def test_snapshot_rows_cannot_be_modified_through_returned_dicts(isolated_store: DemoStore) -> None:
    snapshot = DemoReadOnlyGrader(isolated_store.db_path).capture()
    original_digest = snapshot.sha256
    copied_rows = snapshot.rows("customers")
    copied_rows[0]["owner"] = "changed"
    assert snapshot.sha256 == original_digest
    assert snapshot.rows("customers")[0]["owner"] != "changed"


def test_independent_reader_does_not_create_missing_database(tmp_path: Path) -> None:
    missing = tmp_path / "missing.sqlite3"
    grader = DemoReadOnlyGrader(missing)
    with pytest.raises(sqlite3.OperationalError):
        grader.capture()
    assert not missing.exists()
    with pytest.raises(ValueError, match="on-disk"):
        DemoReadOnlyGrader(":memory:")


def test_snapshot_from_different_clock_is_rejected(isolated_store: DemoStore) -> None:
    grader = DemoReadOnlyGrader(isolated_store.db_path)
    wrong_clock = DemoReadOnlyGrader(isolated_store.db_path, as_of=date(2027, 1, 1)).capture()
    with pytest.raises(ValueError, match="different database or clock"):
        grader.grade(
            CustomerLookupGoal(kind="customer_lookup", customer_id="CUST-9999"),
            [],
            before=wrong_clock,
        )


def test_non_json_answer_is_rejected_without_crashing(isolated_store: DemoStore) -> None:
    grader = DemoReadOnlyGrader(isolated_store.db_path)
    result = grader.grade(
        CustomerLookupGoal(kind="customer_lookup", customer_id="CUST-9999"),
        [{"id": float("nan")}],
        before=grader.capture(),
    )
    assert not result.passed
    assert "invalid_answer_rows" in result.codes
