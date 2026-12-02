"""SQLite-backed demo store with approval-bound and idempotent business writes."""

from __future__ import annotations

import os
import sqlite3
import uuid
from datetime import date, timedelta
from pathlib import Path
from threading import RLock
from typing import Any

from .data import CUSTOMERS, DATASET_AS_OF, TICKETS


class DemoStore:
    """A small persistent store for the demo SaaS and provider-free CI tests.

    SQLite is deliberately used for the first vertical slice. A shared production
    deployment should use PostgreSQL and authenticated tenant-scoped repositories.
    """

    def __init__(self, db_path: str | Path | None = None) -> None:
        configured_path = db_path or os.getenv(
            "BROWSEROPS_DEMO_DB_PATH", ".data/browserops-demo.sqlite3"
        )
        self.db_path = str(configured_path)
        if self.db_path != ":memory:":
            Path(self.db_path).expanduser().resolve().parent.mkdir(
                parents=True, exist_ok=True
            )
        self._lock = RLock()
        self._connection = sqlite3.connect(
            self.db_path, check_same_thread=False, timeout=10
        )
        self._connection.row_factory = sqlite3.Row
        self._connection.execute("PRAGMA foreign_keys = ON")
        if self.db_path != ":memory:":
            self._connection.execute("PRAGMA journal_mode = WAL")
        self._init_schema()
        self._seed_if_empty()

    @property
    def as_of_date(self) -> date:
        """Fixed fixture clock, so benchmark tasks are deterministic."""
        return DATASET_AS_OF

    def _init_schema(self) -> None:
        with self._lock, self._connection:
            self._connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS customers (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    email TEXT NOT NULL,
                    priority TEXT NOT NULL CHECK(priority IN ('low', 'medium', 'high')),
                    status TEXT NOT NULL CHECK(status IN ('active', 'inactive')),
                    owner TEXT NOT NULL,
                    last_contact TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS tickets (
                    id TEXT PRIMARY KEY,
                    customer_id TEXT NOT NULL REFERENCES customers(id),
                    title TEXT NOT NULL,
                    priority TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('open', 'closed')),
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS approvals (
                    id TEXT PRIMARY KEY,
                    customer_id TEXT NOT NULL REFERENCES customers(id),
                    title TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('pending', 'approved', 'rejected')),
                    idempotency_key TEXT NOT NULL UNIQUE,
                    created_by TEXT NOT NULL,
                    decided_by TEXT,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    decided_at TEXT,
                    followup_id TEXT
                );
                CREATE TABLE IF NOT EXISTS followups (
                    id TEXT PRIMARY KEY,
                    customer_id TEXT NOT NULL REFERENCES customers(id),
                    title TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('open', 'completed')),
                    approval_id TEXT NOT NULL UNIQUE REFERENCES approvals(id),
                    idempotency_key TEXT NOT NULL UNIQUE,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS agent_runs (
                    id TEXT PRIMARY KEY,
                    task_id TEXT NOT NULL,
                    task_json TEXT NOT NULL,
                    provider TEXT NOT NULL CHECK(provider IN ('fixture', 'compatible')),
                    status TEXT NOT NULL CHECK(status IN (
                        'queued', 'running', 'verified', 'completed_unverified', 'failed'
                    )),
                    idempotency_key TEXT NOT NULL UNIQUE,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    started_at TEXT,
                    finished_at TEXT,
                    result_json TEXT,
                    error_code TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_agent_runs_status_created
                    ON agent_runs(status, created_at);
                CREATE INDEX IF NOT EXISTS idx_customers_priority_contact
                    ON customers(priority, last_contact);
                CREATE INDEX IF NOT EXISTS idx_tickets_customer_status
                    ON tickets(customer_id, status);
                CREATE INDEX IF NOT EXISTS idx_approvals_status
                    ON approvals(status, created_at);
                """
            )

    def _seed_if_empty(self) -> None:
        with self._lock, self._connection:
            count = self._connection.execute(
                "SELECT COUNT(*) FROM customers"
            ).fetchone()[0]
            if count:
                return
            self._seed()

    def _seed(self) -> None:
        self._connection.executemany(
            """
            INSERT INTO customers
                (id, name, email, priority, status, owner, last_contact)
            VALUES (:id, :name, :email, :priority, :status, :owner, :last_contact)
            """,
            CUSTOMERS,
        )
        self._connection.executemany(
            """
            INSERT INTO tickets
                (id, customer_id, title, priority, status, created_at)
            VALUES (:id, :customer_id, :title, :priority, :status, :created_at)
            """,
            TICKETS,
        )

    def reset(self) -> None:
        """Reset deterministic demo data. This is a store operation, not a public API."""
        with self._lock, self._connection:
            self._connection.execute("DELETE FROM followups")
            self._connection.execute("DELETE FROM approvals")
            self._connection.execute("DELETE FROM tickets")
            self._connection.execute("DELETE FROM customers")
            self._seed()

    def close(self) -> None:
        with self._lock:
            self._connection.close()

    @staticmethod
    def _as_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
        return dict(row) if row is not None else None

    def list_customers(
        self, priority: str | None = None, inactive_days: int | None = None
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if priority:
            clauses.append("priority = ?")
            params.append(priority)
        if inactive_days is not None:
            cutoff = (self.as_of_date - timedelta(days=inactive_days)).isoformat()
            clauses.append("last_contact <= ?")
            params.append(cutoff)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._lock:
            rows = self._connection.execute(
                f"SELECT * FROM customers{where} ORDER BY id", params
            ).fetchall()
            return [dict(row) for row in rows]

    def get_customer(self, customer_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM customers WHERE id = ?", (customer_id,)
            ).fetchone()
            return self._as_dict(row)

    def list_tickets(
        self, status: str | None = None, customer_id: str | None = None
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if status:
            clauses.append("status = ?")
            params.append(status)
        if customer_id:
            clauses.append("customer_id = ?")
            params.append(customer_id)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._lock:
            rows = self._connection.execute(
                f"SELECT * FROM tickets{where} ORDER BY id", params
            ).fetchall()
            return [dict(row) for row in rows]

    def create_approval(
        self,
        customer_id: str,
        title: str,
        reason: str,
        idempotency_key: str,
        created_by: str = "demo-user",
    ) -> tuple[dict[str, Any], bool]:
        with self._lock, self._connection:
            customer = self._connection.execute(
                "SELECT id FROM customers WHERE id = ?", (customer_id,)
            ).fetchone()
            if customer is None:
                raise KeyError(customer_id)
            existing = self._connection.execute(
                "SELECT * FROM approvals WHERE idempotency_key = ?",
                (idempotency_key,),
            ).fetchone()
            if existing is not None:
                record = dict(existing)
                if (
                    record["customer_id"] != customer_id
                    or record["title"] != title
                    or record["reason"] != reason
                ):
                    raise ValueError(
                        "idempotency key was already used for a different proposal"
                    )
                return record, False
            approval_id = f"APR-{uuid.uuid4().hex[:12].upper()}"
            self._connection.execute(
                """
                INSERT INTO approvals
                    (id, customer_id, title, reason, status, idempotency_key, created_by)
                VALUES (?, ?, ?, ?, 'pending', ?, ?)
                """,
                (
                    approval_id,
                    customer_id,
                    title,
                    reason,
                    idempotency_key,
                    created_by,
                ),
            )
            row = self._connection.execute(
                "SELECT * FROM approvals WHERE id = ?", (approval_id,)
            ).fetchone()
            assert row is not None
            return dict(row), True

    def get_approval(self, approval_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM approvals WHERE id = ?", (approval_id,)
            ).fetchone()
            return self._as_dict(row)

    def list_approvals(
        self, status: str | None = None
    ) -> list[dict[str, Any]]:
        with self._lock:
            if status:
                rows = self._connection.execute(
                    "SELECT * FROM approvals WHERE status = ? ORDER BY created_at, id",
                    (status,),
                ).fetchall()
            else:
                rows = self._connection.execute(
                    "SELECT * FROM approvals ORDER BY created_at, id"
                ).fetchall()
            return [dict(row) for row in rows]

    def approve_approval(
        self, approval_id: str, approver: str
    ) -> tuple[dict[str, Any], dict[str, Any], bool]:
        with self._lock, self._connection:
            row = self._connection.execute(
                "SELECT * FROM approvals WHERE id = ?", (approval_id,)
            ).fetchone()
            if row is None:
                raise KeyError(approval_id)
            approval = dict(row)
            if approval["status"] == "rejected":
                raise ValueError("a rejected proposal cannot be approved")
            if approval["status"] == "approved":
                followup = self._connection.execute(
                    "SELECT * FROM followups WHERE approval_id = ?",
                    (approval_id,),
                ).fetchone()
                if followup is None:
                    raise RuntimeError("approved proposal is missing its follow-up")
                return approval, dict(followup), False

            followup_id = f"FUP-{uuid.uuid4().hex[:12].upper()}"
            operation_key = f"approval:{approval_id}"
            self._connection.execute(
                """
                INSERT INTO followups
                    (id, customer_id, title, status, approval_id, idempotency_key)
                VALUES (?, ?, ?, 'open', ?, ?)
                """,
                (
                    followup_id,
                    approval["customer_id"],
                    approval["title"],
                    approval_id,
                    operation_key,
                ),
            )
            self._connection.execute(
                """
                UPDATE approvals
                SET status = 'approved', decided_by = ?, decided_at = CURRENT_TIMESTAMP,
                    followup_id = ?
                WHERE id = ? AND status = 'pending'
                """,
                (approver, followup_id, approval_id),
            )
            updated = self._connection.execute(
                "SELECT * FROM approvals WHERE id = ?", (approval_id,)
            ).fetchone()
            followup = self._connection.execute(
                "SELECT * FROM followups WHERE id = ?", (followup_id,)
            ).fetchone()
            assert updated is not None and followup is not None
            return dict(updated), dict(followup), True

    def reject_approval(
        self, approval_id: str, approver: str
    ) -> tuple[dict[str, Any], bool]:
        with self._lock, self._connection:
            row = self._connection.execute(
                "SELECT * FROM approvals WHERE id = ?", (approval_id,)
            ).fetchone()
            if row is None:
                raise KeyError(approval_id)
            approval = dict(row)
            if approval["status"] == "approved":
                raise ValueError("an approved proposal cannot be rejected")
            if approval["status"] == "rejected":
                return approval, False
            self._connection.execute(
                """
                UPDATE approvals
                SET status = 'rejected', decided_by = ?, decided_at = CURRENT_TIMESTAMP
                WHERE id = ? AND status = 'pending'
                """,
                (approver, approval_id),
            )
            updated = self._connection.execute(
                "SELECT * FROM approvals WHERE id = ?", (approval_id,)
            ).fetchone()
            assert updated is not None
            return dict(updated), True

    def list_followups(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM followups ORDER BY created_at, id"
            ).fetchall()
            return [dict(row) for row in rows]

    def verify_followup(
        self, followup_id: str, customer_id: str, title: str
    ) -> bool:
        """Independent postcondition read against persisted business state."""
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM followups WHERE id = ?", (followup_id,)
            ).fetchone()
            return bool(
                row is not None
                and row["customer_id"] == customer_id
                and row["title"] == title
                and row["status"] == "open"
            )

    def create_agent_run(
        self,
        run_id: str,
        task_id: str,
        task_json: str,
        provider: str,
        idempotency_key: str,
    ) -> tuple[dict[str, Any], bool]:
        """Persist a validated read-only task request without executing it."""
        with self._lock, self._connection:
            existing = self._connection.execute(
                "SELECT * FROM agent_runs WHERE idempotency_key = ?",
                (idempotency_key,),
            ).fetchone()
            if existing is not None:
                record = dict(existing)
                if record["task_json"] != task_json or record["provider"] != provider:
                    raise ValueError("idempotency key was reused for a different task")
                return record, False
            self._connection.execute(
                """
                INSERT INTO agent_runs
                    (id, task_id, task_json, provider, status, idempotency_key)
                VALUES (?, ?, ?, ?, 'queued', ?)
                """,
                (run_id, task_id, task_json, provider, idempotency_key),
            )
            row = self._connection.execute(
                "SELECT * FROM agent_runs WHERE id = ?", (run_id,)
            ).fetchone()
            assert row is not None
            return dict(row), True

    def get_agent_run(self, run_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM agent_runs WHERE id = ?", (run_id,)
            ).fetchone()
            return self._as_dict(row)

    def list_agent_runs(self, limit: int = 50) -> list[dict[str, Any]]:
        if not 1 <= limit <= 100:
            raise ValueError("limit must be between 1 and 100")
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM agent_runs ORDER BY created_at DESC, id DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(row) for row in rows]

    def claim_next_agent_run(self, run_id: str | None = None) -> dict[str, Any] | None:
        """Atomically claim one queued run, optionally by ID; no duplicate claims."""
        with self._lock, self._connection:
            self._connection.execute("BEGIN IMMEDIATE")
            if run_id is None:
                row = self._connection.execute(
                    "SELECT * FROM agent_runs WHERE status = 'queued' "
                    "ORDER BY created_at, id LIMIT 1"
                ).fetchone()
            else:
                row = self._connection.execute(
                    "SELECT * FROM agent_runs WHERE id = ? AND status = 'queued'",
                    (run_id,),
                ).fetchone()
            if row is None:
                return None
            run_id = row["id"]
            changed = self._connection.execute(
                """
                UPDATE agent_runs SET status = 'running', started_at = CURRENT_TIMESTAMP
                WHERE id = ? AND status = 'queued'
                """,
                (run_id,),
            ).rowcount
            if changed != 1:
                return None
            claimed = self._connection.execute(
                "SELECT * FROM agent_runs WHERE id = ?", (run_id,)
            ).fetchone()
            assert claimed is not None
            return dict(claimed)

    def finish_agent_run(
        self,
        run_id: str,
        status: str,
        result_json: str | None,
        error_code: str | None = None,
    ) -> bool:
        if status not in {"verified", "completed_unverified", "failed"}:
            raise ValueError("invalid terminal agent-run status")
        with self._lock, self._connection:
            changed = self._connection.execute(
                """
                UPDATE agent_runs
                SET status = ?, result_json = ?, error_code = ?,
                    finished_at = CURRENT_TIMESTAMP
                WHERE id = ? AND status = 'running'
                """,
                (status, result_json, error_code, run_id),
            ).rowcount
            return changed == 1


store = DemoStore()
