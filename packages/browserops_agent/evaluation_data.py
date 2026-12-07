"""Versioned synthetic data preparation for fresh, privately owned evaluations.

This module is a trusted harness fixture. It is never imported by a model
gateway, browser tool, or outcome grader. The default demo fixtures remain
unchanged; the expanded support profile is opt-in before the demo is served.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import TYPE_CHECKING

from browserops_demo.data import CUSTOMERS, DATASET_AS_OF, TICKETS

if TYPE_CHECKING:
    from .grader import DatabaseSnapshot

EVALUATION_DATASET_IDS = ("crm-baseline-v1", "crm-support-v2")

# The baseline has at most one ticket per customer and no high-priority open
# tickets. These additions make joins, count thresholds and status selection
# observable without changing existing customer or ticket records.
_SUPPORT_TICKETS: tuple[tuple[str, str, str, str, str, str], ...] = (
    ("TKT-0101", "CUST-0005", "Billing export interrupted", "high", "open", "2026-11-29"),
    ("TKT-0102", "CUST-0005", "Account invitation blocked", "high", "open", "2026-11-28"),
    ("TKT-0103", "CUST-0005", "Invoice format question resolved", "normal", "closed", "2026-11-27"),
    ("TKT-0104", "CUST-0010", "Scheduled export delayed", "high", "open", "2026-11-26"),
    ("TKT-0105", "CUST-0015", "Resolved integration outage", "high", "closed", "2026-11-25"),
    ("TKT-0106", "CUST-0016", "Report delivery unavailable", "high", "open", "2026-11-24"),
    ("TKT-0107", "CUST-0100", "New account access issue", "high", "open", "2026-11-30"),
    ("TKT-0108", "CUST-0003", "Resolved sign-in incident", "high", "closed", "2026-11-23"),
    ("TKT-0109", "CUST-0030", "Follow-up configuration question", "normal", "open", "2026-11-22"),
    ("TKT-0110", "CUST-0045", "Webhook delivery failing", "high", "open", "2026-11-21"),
)


def _canonical_rows(rows: list[dict[str, object]]) -> list[str]:
    return sorted(
        json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        for row in rows
    )


def assert_evaluation_dataset(snapshot: DatabaseSnapshot, dataset_id: str) -> None:
    """Bind a claimed suite profile to the exact, unchanged business snapshot.

    The trusted harness supplies this profile assertion, separately from the
    grader's outcome calculation. It checks whole rows in all four business
    tables and the date, rather than accepting a matching record count alone.
    """
    if dataset_id not in EVALUATION_DATASET_IDS:
        raise ValueError("unsupported evaluation dataset")
    expected_tickets = list(TICKETS)
    if dataset_id == "crm-support-v2":
        fields = ("id", "customer_id", "title", "priority", "status", "created_at")
        expected_tickets.extend(dict(zip(fields, row, strict=True)) for row in _SUPPORT_TICKETS)
    expected_tables = {
        "customers": CUSTOMERS,
        "tickets": expected_tickets,
        "approvals": [],
        "followups": [],
    }
    names = [name for name, _ in snapshot.tables]
    if (
        snapshot.as_of != DATASET_AS_OF
        or len(names) != len(expected_tables)
        or set(names) != set(expected_tables)
        or any(
            _canonical_rows(snapshot.rows(table)) != _canonical_rows(expected_rows)
            for table, expected_rows in expected_tables.items()
        )
    ):
        raise ValueError("evaluation snapshot does not match its declared dataset profile")


def _require_pristine_fixture(connection: sqlite3.Connection) -> None:
    for table, fixture in (("customers", CUSTOMERS), ("tickets", TICKETS)):
        rows = [dict(row) for row in connection.execute(f"SELECT * FROM {table}").fetchall()]
        if _canonical_rows(rows) != _canonical_rows(fixture):
            raise ValueError("evaluation dataset requires pristine demo fixture rows")
    for table in (
        "approvals", "followups", "approval_operations", "operation_events",
        "agent_runs", "agent_run_events",
    ):
        if connection.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone() is not None:
            raise ValueError("evaluation dataset requires a fresh demo without activity")


def prepare_evaluation_dataset(database_path: Path, dataset_id: str) -> None:
    """Validate a newly seeded demo, then atomically apply a known data profile.

    Unknown profiles, missing databases, edited rows, or prior operations are
    rejected. This deliberately is not an idempotent migration: applying the
    support profile twice is a configuration error. No table is cleared and no
    existing record is updated. Call before starting the private demo server.
    """
    if dataset_id not in EVALUATION_DATASET_IDS:
        raise ValueError("unsupported evaluation dataset")
    path = database_path.expanduser().resolve(strict=True)
    connection = sqlite3.connect(f"{path.as_uri()}?mode=rw", uri=True, timeout=5)
    connection.row_factory = sqlite3.Row
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        with connection:
            connection.execute("BEGIN IMMEDIATE")
            _require_pristine_fixture(connection)
            if dataset_id == "crm-support-v2":
                connection.executemany(
                    """INSERT INTO tickets
                       (id, customer_id, title, priority, status, created_at)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    _SUPPORT_TICKETS,
                )
    finally:
        connection.close()
