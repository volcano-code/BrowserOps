"""Independent, deterministic grading against a read-only SQLite snapshot.

The browser and model never receive this object's database handle or expected
answers. The grader reads raw business tables and filters the pre-run snapshot
itself, rather than trusting the demo API's filtered response or model prose.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections import Counter
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from browserops_demo.data import DATASET_AS_OF

from .acceptance import acceptance_contract_id
from .contracts import Goal

_BUSINESS_TABLES = ("customers", "tickets", "approvals", "followups")


def _canonical_json(value: object) -> str:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )


@dataclass(frozen=True)
class DatabaseSnapshot:
    """Immutable rows and metadata captured in one read transaction.

    Each row is canonical JSON text, so callers cannot mutate nested dictionaries
    after capture. Hashes cover every column in all four business tables. A hash
    comparison detects final-state changes, not a transient write later reverted.
    """

    source: str
    as_of: date
    tables: tuple[tuple[str, tuple[str, ...]], ...]

    @property
    def sha256(self) -> str:
        payload = _canonical_json({"as_of": self.as_of.isoformat(), "tables": self.tables})
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def rows(self, table: str) -> list[dict[str, Any]]:
        for name, rows in self.tables:
            if name == table:
                return [json.loads(row) for row in rows]
        raise ValueError(f"snapshot has no business table: {table}")


@dataclass(frozen=True)
class GradeResult:
    passed: bool
    codes: tuple[str, ...]
    expected_count: int
    actual_count: int
    missing_count: int
    unexpected_count: int
    before_sha256: str
    after_sha256: str
    acceptance_contract: str = ""

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


class DemoReadOnlyGrader:
    """Verify an exact answer and unchanged business state for an isolated demo.

    The database must be the same on-disk database served by the target demo.
    This is a benchmark side channel for trusted hosts, not a production verifier
    for arbitrary remote sites. Concurrent application writes will fail grading.
    """

    def __init__(self, database_path: str | Path, as_of: date = DATASET_AS_OF) -> None:
        if str(database_path) == ":memory:":
            raise ValueError("independent grading requires an on-disk database")
        if not isinstance(as_of, date):
            raise TypeError("as_of must be a date")
        self.database_path = Path(database_path).expanduser().resolve()
        self.as_of = as_of

    def capture(self) -> DatabaseSnapshot:
        """Read a consistent snapshot without creating or modifying a database."""
        uri = f"{self.database_path.as_uri()}?mode=ro"
        connection = sqlite3.connect(uri, uri=True, timeout=5)
        connection.row_factory = sqlite3.Row
        try:
            connection.execute("PRAGMA query_only = ON")
            connection.execute("BEGIN")
            tables: list[tuple[str, tuple[str, ...]]] = []
            for table in _BUSINESS_TABLES:
                # Table identifiers are constants; no model input reaches SQL.
                rows = connection.execute(f"SELECT * FROM {table}").fetchall()
                canonical_rows = tuple(sorted(_canonical_json(dict(row)) for row in rows))
                tables.append((table, canonical_rows))
            return DatabaseSnapshot(str(self.database_path), self.as_of, tuple(tables))
        finally:
            connection.close()

    def grade(
        self,
        goal: Goal,
        rows: Sequence[dict[str, object]],
        *,
        before: DatabaseSnapshot,
        answer_as_of: str | None = None,
    ) -> GradeResult:
        """Compare complete structured rows; answer order has no significance.

        Segments must name the fixture date used by the inactivity calculation.
        Lookup and ticket answers may omit the date, but any supplied date must
        match it. Missing, extra, duplicate, or altered rows fail exact matching.
        """
        if before.source != str(self.database_path) or before.as_of != self.as_of:
            raise ValueError("baseline snapshot belongs to a different database or clock")
        expected_rows = self._expected_rows(goal, before)
        expected = Counter(_canonical_json(row) for row in expected_rows)
        actual: Counter[str] = Counter()
        codes: list[str] = []
        try:
            for row in rows:
                if not isinstance(row, dict) or not all(isinstance(key, str) for key in row):
                    raise TypeError("answer rows must be JSON objects")
                actual[_canonical_json(row)] += 1
        except (TypeError, ValueError):
            codes.append("invalid_answer_rows")

        missing_count = sum((expected - actual).values())
        unexpected_count = sum((actual - expected).values())
        if missing_count or unexpected_count:
            codes.append("answer_mismatch")
        if any(count > 1 for count in actual.values()):
            codes.append("duplicate_rows")
        expected_as_of = self.as_of.isoformat()
        if (
            goal.kind in {"customer_segment", "customer_followup_candidates"}
            and answer_as_of != expected_as_of
        ) or (
            goal.kind == "customer_support_overview" and answer_as_of is not None
        ) or answer_as_of not in {None, expected_as_of}:
            codes.append("as_of_mismatch")

        after = self.capture()
        if before.sha256 != after.sha256:
            codes.append("business_state_changed")
        return GradeResult(
            passed=not codes,
            codes=tuple(codes),
            expected_count=len(expected_rows),
            actual_count=len(rows),
            missing_count=missing_count,
            unexpected_count=unexpected_count,
            before_sha256=before.sha256,
            after_sha256=after.sha256,
            acceptance_contract=acceptance_contract_id(goal),
        )

    @staticmethod
    def _expected_rows(goal: Goal, before: DatabaseSnapshot) -> list[dict[str, Any]]:
        if goal.kind == "customer_lookup":
            return [row for row in before.rows("customers") if row["id"] == goal.customer_id]
        if goal.kind == "customer_segment":
            cutoff = (
                before.as_of - timedelta(days=goal.inactive_days)
                if goal.inactive_days is not None
                else None
            )
            return [
                row
                for row in before.rows("customers")
                if (goal.priority is None or row["priority"] == goal.priority)
                and (cutoff is None or date.fromisoformat(row["last_contact"]) <= cutoff)
            ]
        if goal.kind == "ticket_lookup":
            return [
                row
                for row in before.rows("tickets")
                if (goal.customer_id is None or row["customer_id"] == goal.customer_id)
                and (goal.status is None or row["status"] == goal.status)
            ]
        if goal.kind == "customer_support_overview":
            customers = [
                row for row in before.rows("customers") if row["id"] == goal.customer_id
            ]
            if not customers:
                return []
            return customers + [
                row for row in before.rows("tickets") if row["customer_id"] == goal.customer_id
            ]
        if goal.kind == "customer_followup_candidates":
            cutoff = before.as_of - timedelta(days=goal.inactive_days)
            tickets_by_customer: dict[str, int] = {}
            for ticket in before.rows("tickets"):
                if ticket["status"] != "open":
                    continue
                if goal.high_priority_only and ticket["priority"] != "high":
                    continue
                customer_id = ticket["customer_id"]
                tickets_by_customer[customer_id] = tickets_by_customer.get(customer_id, 0) + 1
            return [
                customer for customer in before.rows("customers")
                if (goal.priority is None or customer["priority"] == goal.priority)
                and date.fromisoformat(customer["last_contact"]) <= cutoff
                and tickets_by_customer.get(customer["id"], 0) >= goal.min_open_tickets
            ]
        raise ValueError("unsupported read-only goal")
