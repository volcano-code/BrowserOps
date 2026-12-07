"""Fixture facts and scenario usefulness, checked without the agent or grader."""

from __future__ import annotations

import json
import sqlite3
from collections import Counter
from collections.abc import Iterator
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest

from browserops_agent.evaluation_data import assert_evaluation_dataset, prepare_evaluation_dataset
from browserops_agent.grader import DemoReadOnlyGrader
from browserops_demo.data import CUSTOMERS, DATASET_AS_OF, TICKETS
from browserops_demo.store import DemoStore

SUITE = Path(__file__).parents[1] / "evals" / "opsbench" / "tasks.readonly.v2.json"


@pytest.fixture
def fresh_database(tmp_path: Path) -> Iterator[Path]:
    path = tmp_path / "demo.sqlite3"
    store = DemoStore(path)
    store.close()
    yield path


def _rows(connection: sqlite3.Connection, table: str) -> list[dict[str, object]]:
    return [dict(row) for row in connection.execute(f"SELECT * FROM {table} ORDER BY id")]


def _connect(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    return connection


def test_baseline_profile_preserves_original_rows(fresh_database: Path) -> None:
    prepare_evaluation_dataset(fresh_database, "crm-baseline-v1")
    with _connect(fresh_database) as connection:
        assert _rows(connection, "customers") == CUSTOMERS
        assert _rows(connection, "tickets") == TICKETS


def test_support_profile_adds_needed_relationships_without_changing_baseline(
    fresh_database: Path,
) -> None:
    prepare_evaluation_dataset(fresh_database, "crm-support-v2")
    with _connect(fresh_database) as connection:
        assert _rows(connection, "customers") == CUSTOMERS
        tickets = _rows(connection, "tickets")
        assert tickets[:60] == TICKETS
        assert len(tickets) == 70
        assert Counter(ticket["status"] for ticket in tickets) == {"open": 47, "closed": 23}
        assert sum(
            ticket["priority"] == "high" and ticket["status"] == "open" for ticket in tickets
        ) == 6
        assert list(connection.execute("PRAGMA foreign_key_check")) == []
        assert all(
            connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
            for table in ("approvals", "followups", "agent_runs", "approval_operations")
        )


@pytest.mark.parametrize("profile", ["crm-support-v3", "", "CRM-SUPPORT-V2"])
def test_unknown_profile_does_not_create_a_database(tmp_path: Path, profile: str) -> None:
    path = tmp_path / "missing.sqlite3"
    with pytest.raises(ValueError, match="unsupported"):
        prepare_evaluation_dataset(path, profile)
    assert not path.exists()


def test_missing_database_is_not_created(tmp_path: Path) -> None:
    path = tmp_path / "missing.sqlite3"
    with pytest.raises(FileNotFoundError):
        prepare_evaluation_dataset(path, "crm-support-v2")
    assert not path.exists()


@pytest.mark.parametrize(
    "mutation",
    [
        "UPDATE customers SET owner='changed' WHERE id='CUST-0005'",
        "UPDATE tickets SET status='closed' WHERE id='TKT-0005'",
        "DELETE FROM tickets WHERE id='TKT-0005'",
        "ALTER TABLE tickets ADD COLUMN unexpected TEXT",
    ],
)
def test_modified_fixture_is_rejected_without_seeding(
    fresh_database: Path, mutation: str,
) -> None:
    with sqlite3.connect(fresh_database) as connection:
        connection.execute(mutation)
    with pytest.raises(ValueError, match="pristine"):
        prepare_evaluation_dataset(fresh_database, "crm-support-v2")
    with sqlite3.connect(fresh_database) as connection:
        assert connection.execute("SELECT COUNT(*) FROM tickets WHERE id >= 'TKT-0101'").fetchone()[
            0
        ] == 0


def test_existing_business_activity_is_rejected(fresh_database: Path) -> None:
    store = DemoStore(fresh_database)
    try:
        store.create_approval(
            customer_id="CUST-0005", title="Existing activity", reason="Fixture guard",
            idempotency_key="evaluation-existing-activity",
        )
    finally:
        store.close()
    with pytest.raises(ValueError, match="without activity"):
        prepare_evaluation_dataset(fresh_database, "crm-support-v2")
    with sqlite3.connect(fresh_database) as connection:
        assert connection.execute("SELECT COUNT(*) FROM approvals").fetchone()[0] == 1
        assert connection.execute("SELECT COUNT(*) FROM tickets").fetchone()[0] == 60


def test_reapplying_support_profile_is_rejected_without_duplicate_rows(
    fresh_database: Path,
) -> None:
    prepare_evaluation_dataset(fresh_database, "crm-support-v2")
    with pytest.raises(ValueError, match="pristine"):
        prepare_evaluation_dataset(fresh_database, "crm-support-v2")
    with sqlite3.connect(fresh_database) as connection:
        assert connection.execute("SELECT COUNT(*) FROM tickets").fetchone()[0] == 70


def test_seed_insert_failure_rolls_back_the_entire_profile(fresh_database: Path) -> None:
    with sqlite3.connect(fresh_database) as connection:
        connection.execute(
            """CREATE TRIGGER stop_second_support_ticket BEFORE INSERT ON tickets
               WHEN NEW.id='TKT-0102' BEGIN SELECT RAISE(ABORT, 'fixture interruption'); END"""
        )
    with pytest.raises(sqlite3.IntegrityError, match="fixture interruption"):
        prepare_evaluation_dataset(fresh_database, "crm-support-v2")
    with _connect(fresh_database) as connection:
        assert _rows(connection, "tickets") == TICKETS


@pytest.mark.parametrize("dataset_id", ["crm-baseline-v1", "crm-support-v2"])
def test_snapshot_matches_only_its_exact_declared_profile(
    fresh_database: Path, dataset_id: str,
) -> None:
    prepare_evaluation_dataset(fresh_database, dataset_id)
    snapshot = DemoReadOnlyGrader(fresh_database).capture()
    assert_evaluation_dataset(snapshot, dataset_id)
    wrong_profile = "crm-support-v2" if dataset_id == "crm-baseline-v1" else "crm-baseline-v1"
    with pytest.raises(ValueError, match="declared dataset"):
        assert_evaluation_dataset(snapshot, wrong_profile)
    with pytest.raises(ValueError, match="unsupported"):
        assert_evaluation_dataset(snapshot, "crm-support-v3")


@pytest.mark.parametrize(
    "change", ["date", "customer", "ticket", "approval", "followup", "missing_table", "duplicate"],
)
def test_snapshot_profile_checks_more_than_row_counts(
    fresh_database: Path, change: str,
) -> None:
    prepare_evaluation_dataset(fresh_database, "crm-support-v2")
    snapshot = DemoReadOnlyGrader(fresh_database).capture()
    if change == "date":
        snapshot = replace(snapshot, as_of=snapshot.as_of + timedelta(days=1))
    elif change == "missing_table":
        snapshot = replace(snapshot, tables=snapshot.tables[:-1])
    elif change == "duplicate":
        snapshot = replace(snapshot, tables=(*snapshot.tables[:-1], snapshot.tables[0]))
    else:
        target = {"customer": "customers", "ticket": "tickets",
                  "approval": "approvals", "followup": "followups"}[change]
        changed_tables = []
        for name, rows in snapshot.tables:
            if name == target:
                if rows:
                    row = json.loads(rows[0])
                    row["id"] = "altered-record"
                    rows = (json.dumps(row), *rows[1:])
                else:
                    rows = ('{"id":"existing-activity"}',)
            changed_tables.append((name, rows))
        snapshot = replace(snapshot, tables=tuple(changed_tables))
    with pytest.raises(ValueError, match="declared dataset"):
        assert_evaluation_dataset(snapshot, "crm-support-v2")


def test_public_v2_suite_retains_old_tasks_and_adds_two_business_families() -> None:
    suite = json.loads(SUITE.read_text(encoding="utf-8"))
    legacy = json.loads(SUITE.with_name("tasks.readonly.v1.json").read_text(encoding="utf-8"))
    assert suite["schema_version"] == 2
    assert suite["suite_id"] == "opsbench-readonly-v2"
    assert suite["dataset_id"] == "crm-support-v2"
    assert len(suite["cases"]) == 30
    assert [case["task"] for case in suite["cases"][:12]] == [
        case["task"] for case in legacy["cases"]
    ]
    assert Counter(case["task"]["goal"]["kind"] for case in suite["cases"]) == {
        "customer_lookup": 3,
        "customer_segment": 5,
        "ticket_lookup": 4,
        "customer_support_overview": 6,
        "customer_followup_candidates": 12,
    }
    assert Counter(case["split"] for case in suite["cases"]) == {
        "development": 5, "held_out": 25,
    }
    assert len({case["task"]["task_id"] for case in suite["cases"]}) == 30
    for case in suite["cases"]:
        assert case["acceptance_contract"] == f"browserops.{case['task']['goal']['kind']}.v1"
        assert "public_fixture" in case["tags"]
        assert set(case["task"]) == {"task_id", "instruction", "goal"}
        assert "expected" not in case


def test_overview_cases_exercise_missing_empty_and_multiple_relationships(
    fresh_database: Path,
) -> None:
    prepare_evaluation_dataset(fresh_database, "crm-support-v2")
    suite = json.loads(SUITE.read_text(encoding="utf-8"))
    expected_counts = {
        "R11-OVERVIEW-MULTI": 5,
        "R11-OVERVIEW-CLOSED": 3,
        "R11-OVERVIEW-NO-TICKETS": 1,
        "R11-OVERVIEW-MISSING": 0,
        "R11-OVERVIEW-LAST-CUSTOMER": 2,
        "R11-OVERVIEW-MIXED-PRIORITY": 3,
    }
    with sqlite3.connect(fresh_database) as connection:
        for case in suite["cases"]:
            task = case["task"]
            if task["goal"]["kind"] != "customer_support_overview":
                continue
            customer_id = task["goal"]["customer_id"]
            customer_count = connection.execute(
                "SELECT COUNT(*) FROM customers WHERE id=?", (customer_id,),
            ).fetchone()[0]
            ticket_count = connection.execute(
                "SELECT COUNT(*) FROM tickets WHERE customer_id=?", (customer_id,),
            ).fetchone()[0]
            assert customer_count + ticket_count == expected_counts[task["task_id"]]


def test_followup_cases_have_distinct_useful_boundaries_in_raw_sql(
    fresh_database: Path,
) -> None:
    prepare_evaluation_dataset(fresh_database, "crm-support-v2")
    suite = json.loads(SUITE.read_text(encoding="utf-8"))
    expected_ids = {
        "R11-FOLLOWUP-HIGH14": [5, 10, 20, 30, 35, 40, 45, 55],
        "R11-FOLLOWUP-TWO": [5, 10],
        "R11-FOLLOWUP-THREE": [5],
        "R11-FOLLOWUP-HIGH-TWO": [5],
        "R11-FOLLOWUP-HIGH-OPEN": [5, 10, 16, 45],
        "R11-FOLLOWUP-BOUNDARY15": [5, 10, 20, 30, 35, 40, 45, 55],
        "R11-FOLLOWUP-BOUNDARY16": [10, 20, 35, 40, 45],
        "R11-FOLLOWUP-MEDIUM-TWO": [16],
        "R11-FOLLOWUP-EMPTY90": [],
        "R11-FOLLOWUP-MAX-COUNT": [],
        "R11-FOLLOWUP-INSUFFICIENT": [],
    }
    with sqlite3.connect(fresh_database) as connection:
        for case in suite["cases"]:
            task = case["task"]
            goal = task["goal"]
            if goal["kind"] != "customer_followup_candidates":
                continue
            cutoff = (DATASET_AS_OF - timedelta(days=goal["inactive_days"])).isoformat()
            ids = [row[0] for row in connection.execute(
                """SELECT c.id FROM customers c JOIN tickets t ON t.customer_id=c.id
                   WHERE (? IS NULL OR c.priority=?) AND c.last_contact<=?
                     AND t.status='open' AND (?=0 OR t.priority='high')
                   GROUP BY c.id HAVING COUNT(*)>=? ORDER BY c.id""",
                (goal["priority"], goal["priority"], cutoff,
                 int(goal["high_priority_only"]), goal["min_open_tickets"]),
            )]
            if task["task_id"] == "R11-FOLLOWUP-ALL-OPEN":
                assert len(ids) == 43
                assert {"CUST-0005", "CUST-0030", "CUST-0045", "CUST-0100"} <= set(ids)
                assert {"CUST-0003", "CUST-0015", "CUST-0075"}.isdisjoint(ids)
            else:
                assert ids == [f"CUST-{number:04d}" for number in expected_ids[task["task_id"]]]
