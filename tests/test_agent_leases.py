"""Durable queue acceptance tests using separate connections and a controlled clock."""

from __future__ import annotations

import json
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from browserops_demo.store import DemoStore


class QueueClock:
    def __init__(self) -> None:
        self.now = 1_000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> QueueClock:
    return QueueClock()


@pytest.fixture
def queue(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clock: QueueClock):
    instance = DemoStore(tmp_path / "leases.sqlite3")
    monkeypatch.setattr(instance, "_queue_now", clock)
    try:
        yield instance
    finally:
        instance.close()


def _task(task_id: str = "LEASE-CUSTOMER-001") -> str:
    return json.dumps({
        "task_id": task_id,
        "instruction": "Find customer CUST-0005 and return its complete record.",
        "goal": {"kind": "customer_lookup", "customer_id": "CUST-0005"},
    })


def _enqueue(
    queue: DemoStore, *, run_id: str = "RUN-0000000000000001", max_attempts: int = 3
) -> dict[str, Any]:
    row, created = queue.create_agent_run(
        run_id=run_id,
        task_id="LEASE-CUSTOMER-001",
        task_json=_task(),
        provider="fixture",
        idempotency_key=f"lease-key-{run_id}",
        max_attempts=max_attempts,
    )
    assert created is True
    return row


def _claim(queue: DemoStore, worker: str = "worker-a") -> dict[str, Any]:
    row = queue.claim_next_agent_run(worker_id=worker, lease_seconds=10.0)
    assert row is not None
    return row


def _saved(queue: DemoStore, run_id: str) -> dict[str, Any]:
    row = queue.get_agent_run(run_id)
    assert row is not None
    return row


def _finish(queue: DemoStore, attempt: dict[str, Any]) -> bool:
    return queue.finish_agent_run(
        attempt["id"], "verified", '{"status":"verified"}',
        worker_id=attempt["worker_id"], lease_token=attempt["lease_token"],
    )


def test_round5_schema_upgrade_preserves_events_results_and_missing_provenance(
    tmp_path: Path,
) -> None:
    path = tmp_path / "round5.sqlite3"
    old = DemoStore(path)
    try:
        _enqueue(old, run_id="RUN-FINISHED")
        attempt = _claim(old)
        assert _finish(old, attempt)
        _enqueue(old, run_id="RUN-PENDING")
        before = old.list_agent_runs()
        events = old.list_agent_run_events("RUN-FINISHED")
    finally:
        old.close()
    # Restore the exact Round 5 column set and metadata to exercise the additive
    # migration rather than simply reopening a freshly created Round 6 database.
    with sqlite3.connect(path) as connection:
        connection.execute("ALTER TABLE agent_runs DROP COLUMN read_path")
        connection.execute("ALTER TABLE agent_runs DROP COLUMN submitted_by")
        connection.execute("ALTER TABLE agent_runs DROP COLUMN workspace_id")
        connection.execute(
            "UPDATE browserops_schema_meta SET version=2 WHERE name='agent_queue'"
        )
    upgraded = DemoStore(path)
    try:
        assert upgraded.list_agent_runs() == before
        assert upgraded.list_agent_run_events("RUN-FINISHED") == events
        assert all(row["submitted_by"] is None for row in upgraded.list_agent_runs())
        assert all(row["workspace_id"] is None for row in upgraded.list_agent_runs())
        with sqlite3.connect(path) as connection:
            assert connection.execute(
                "SELECT version FROM browserops_schema_meta WHERE name='agent_queue'"
            ).fetchone()[0] == 4
    finally:
        upgraded.close()


@pytest.mark.parametrize("changes", [
    {"submitted_by": "USR-other"}, {"workspace_id": "beta"},
    {"submitted_by": None, "workspace_id": None},
])
def test_submission_provenance_is_immutable_under_idempotent_replay(
    queue: DemoStore, changes: dict[str, Any],
) -> None:
    args = {
        "run_id": "RUN-IDENTITY", "task_id": "LEASE-CUSTOMER-001", "task_json": _task(),
        "provider": "fixture", "idempotency_key": "provenance-replay-key",
        "submitted_by": "USR-actor", "workspace_id": "alpha",
    }
    first, created = queue.create_agent_run(**args)
    assert created
    repeated, created = queue.create_agent_run(**args)
    assert not created and repeated == first
    with pytest.raises(ValueError, match="idempotency"):
        queue.create_agent_run(**{**args, **changes})
    assert queue.get_agent_run(first["id"]) == first


def test_independent_connections_cannot_claim_the_same_task(
    queue: DemoStore, clock: QueueClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = _enqueue(queue)
    other = DemoStore(queue.db_path)
    monkeypatch.setattr(other, "_queue_now", clock)
    barrier = threading.Barrier(2)

    def claim(instance: DemoStore, worker: str):
        barrier.wait(timeout=5)
        return instance.claim_next_agent_run(worker_id=worker, lease_seconds=10.0)

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(claim, queue, "worker-a")
            second = pool.submit(claim, other, "worker-b")
            results = [first.result(timeout=10), second.result(timeout=10)]
        winners = [result for result in results if result is not None]
        assert len(winners) == 1
        assert winners[0]["id"] == run["id"]
        assert _saved(queue, run["id"])["attempt_count"] == 1
    finally:
        other.close()


def test_concurrent_idempotent_submissions_have_one_created_row(
    queue: DemoStore, clock: QueueClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = DemoStore(queue.db_path)
    monkeypatch.setattr(other, "_queue_now", clock)
    barrier = threading.Barrier(2)

    def submit(instance: DemoStore, run_id: str):
        barrier.wait(timeout=5)
        return instance.create_agent_run(
            run_id=run_id, task_id="LEASE-CUSTOMER-001", task_json=_task(),
            provider="fixture", idempotency_key="shared-submit-key", max_attempts=3,
        )

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(submit, queue, "RUN-0000000000000001")
            second = pool.submit(submit, other, "RUN-0000000000000002")
            results = [first.result(timeout=10), second.result(timeout=10)]
        assert sorted(created for _, created in results) == [False, True]
        assert results[0][0]["id"] == results[1][0]["id"]
        assert len(queue.list_agent_runs()) == 1
    finally:
        other.close()


def test_idempotency_cannot_change_retry_budget(queue: DemoStore) -> None:
    run = _enqueue(queue, max_attempts=2)
    with pytest.raises(ValueError):
        queue.create_agent_run(
            run_id="RUN-0000000000000002", task_id="LEASE-CUSTOMER-001",
            task_json=_task(), provider="fixture",
            idempotency_key=f"lease-key-{run['id']}", max_attempts=3,
        )
    assert _saved(queue, run["id"])["max_attempts"] == 2
    assert len(queue.list_agent_runs()) == 1


def test_expired_attempt_cannot_heartbeat_or_finish_before_recovery(
    queue: DemoStore, clock: QueueClock
) -> None:
    _enqueue(queue)
    attempt = _claim(queue)
    clock.now = attempt["lease_expires_at"]

    assert queue.heartbeat_agent_run(
        attempt["id"], worker_id=attempt["worker_id"],
        lease_token=attempt["lease_token"], lease_seconds=10.0,
    ) is None
    assert _finish(queue, attempt) is False
    assert _saved(queue, attempt["id"])["result_json"] is None


def test_heartbeat_extends_lease_and_prevents_early_recovery(
    queue: DemoStore, clock: QueueClock
) -> None:
    _enqueue(queue)
    attempt = _claim(queue)
    old_expiry = attempt["lease_expires_at"]
    clock.now += 5.0
    renewed = queue.heartbeat_agent_run(
        attempt["id"], worker_id=attempt["worker_id"],
        lease_token=attempt["lease_token"], lease_seconds=10.0,
    )
    assert renewed is not None
    assert renewed["lease_token"] == attempt["lease_token"]
    assert renewed["lease_expires_at"] == clock.now + 10.0
    clock.now = old_expiry
    assert queue.recover_expired_agent_runs() == 0
    assert _saved(queue, attempt["id"])["status"] == "running"


def test_new_attempt_fences_every_old_worker_mutation(
    queue: DemoStore, clock: QueueClock
) -> None:
    _enqueue(queue)
    old = _claim(queue)
    assert queue.set_agent_run_artifact_dir(
        old["id"], "attempts/first", worker_id=old["worker_id"],
        lease_token=old["lease_token"],
    )
    clock.now = old["lease_expires_at"]
    new = _claim(queue, "worker-b")  # Claim must perform expiry recovery itself.
    assert new["id"] == old["id"]
    assert new["attempt_count"] == 2
    assert new["lease_token"] != old["lease_token"]
    assert queue.set_agent_run_artifact_dir(
        new["id"], "attempts/second", worker_id=new["worker_id"],
        lease_token=new["lease_token"],
    )

    assert queue.heartbeat_agent_run(
        old["id"], worker_id=old["worker_id"], lease_token=old["lease_token"],
        lease_seconds=10.0,
    ) is None
    assert _finish(queue, old) is False
    assert queue.finish_agent_run(
        old["id"], "failed", None, "old_worker_error",
        worker_id=old["worker_id"], lease_token=old["lease_token"],
    ) is False
    assert queue.set_agent_run_artifact_dir(
        old["id"], "attempts/stale", worker_id=old["worker_id"],
        lease_token=old["lease_token"],
    ) is False
    current = _saved(queue, new["id"])
    assert current["status"] == "running"
    assert current["artifact_dir"] == "attempts/second"
    assert _finish(queue, new) is True
    assert _saved(queue, new["id"])["status"] == "verified"


def test_owner_and_token_are_both_required(queue: DemoStore) -> None:
    _enqueue(queue)
    attempt = _claim(queue)
    for worker_id, token in (
        ("different-worker", attempt["lease_token"]),
        (attempt["worker_id"], "different-token"),
    ):
        assert queue.heartbeat_agent_run(
            attempt["id"], worker_id=worker_id, lease_token=token, lease_seconds=10.0
        ) is None
        assert queue.finish_agent_run(
            attempt["id"], "verified", '{"status":"verified"}',
            worker_id=worker_id, lease_token=token,
        ) is False
    assert _saved(queue, attempt["id"])["status"] == "running"


def test_attempt_budget_stops_crash_recovery(queue: DemoStore, clock: QueueClock) -> None:
    run = _enqueue(queue, max_attempts=2)
    for expected_attempt in (1, 2):
        attempt = _claim(queue)
        assert attempt["attempt_count"] == expected_attempt
        clock.now = attempt["lease_expires_at"]
        assert queue.recover_expired_agent_runs() == 1
        expected_status = "queued" if expected_attempt == 1 else "failed"
        assert _saved(queue, run["id"])["status"] == expected_status
    assert queue.claim_next_agent_run(worker_id="worker-b") is None
    final = _saved(queue, run["id"])
    assert final["attempt_count"] == final["max_attempts"] == 2
    assert final["finished_at"] is not None
    assert final["error_code"]
    assert queue.recover_expired_agent_runs() == 0


def test_unsupported_persisted_task_is_not_automatically_retried(
    queue: DemoStore, clock: QueueClock
) -> None:
    _enqueue(queue)
    attempt = _claim(queue)
    # Simulate a future or corrupted persisted write task. Recovery must validate
    # eligibility again instead of trusting that every stored task is read-only.
    unsupported = json.loads(_task())
    unsupported["goal"] = {"kind": "delete_customer", "customer_id": "CUST-0005"}
    with sqlite3.connect(queue.db_path) as connection:
        connection.execute(
            "UPDATE agent_runs SET task_json = ? WHERE id = ?",
            (json.dumps(unsupported), attempt["id"]),
        )
    clock.now = attempt["lease_expires_at"]
    assert queue.recover_expired_agent_runs() == 1
    final = _saved(queue, attempt["id"])
    assert final["status"] == "failed"
    assert final["attempt_count"] == 1
    assert queue.claim_next_agent_run(worker_id="worker-b") is None


def test_queued_cancellation_is_immediate_and_idempotent(queue: DemoStore) -> None:
    run = _enqueue(queue)
    cancelled = queue.request_agent_run_cancel(run["id"])
    assert cancelled is not None
    assert cancelled["status"] == "cancelled"
    assert cancelled["attempt_count"] == 0
    assert cancelled["finished_at"] is not None
    assert queue.claim_next_agent_run(worker_id="worker-a") is None
    events = queue.list_agent_run_events(run["id"])
    assert queue.request_agent_run_cancel(run["id"]) == cancelled
    assert queue.list_agent_run_events(run["id"]) == events
    assert queue.request_agent_run_cancel("RUN-DOES-NOT-EXIST") is None


def test_committed_cancel_request_overrides_successful_completion(queue: DemoStore) -> None:
    _enqueue(queue)
    attempt = _claim(queue)
    pending = queue.request_agent_run_cancel(attempt["id"])
    assert pending is not None
    assert pending["cancel_requested_at"] is not None
    assert _finish(queue, attempt) is True
    cancelled = _saved(queue, attempt["id"])
    assert cancelled["status"] == "cancelled"
    assert cancelled["result_json"] is None
    assert cancelled["error_code"] == "cancelled"
    assert _finish(queue, attempt) is False


def test_cancel_after_completion_does_not_rewrite_result(queue: DemoStore) -> None:
    _enqueue(queue)
    attempt = _claim(queue)
    assert _finish(queue, attempt)
    terminal = _saved(queue, attempt["id"])
    events = queue.list_agent_run_events(attempt["id"])
    assert queue.request_agent_run_cancel(attempt["id"]) == terminal
    assert _saved(queue, attempt["id"]) == terminal
    assert queue.list_agent_run_events(attempt["id"]) == events


def test_expired_cancelled_attempt_is_never_retried(
    queue: DemoStore, clock: QueueClock
) -> None:
    _enqueue(queue)
    attempt = _claim(queue)
    queue.request_agent_run_cancel(attempt["id"])
    clock.now = attempt["lease_expires_at"]
    assert queue.recover_expired_agent_runs() == 1
    final = _saved(queue, attempt["id"])
    assert final["status"] == "cancelled"
    assert final["attempt_count"] == 1
    assert queue.claim_next_agent_run(worker_id="worker-b") is None


def test_cancel_and_finish_race_has_one_immutable_terminal_result(
    queue: DemoStore, clock: QueueClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    _enqueue(queue)
    attempt = _claim(queue)
    other = DemoStore(queue.db_path)
    monkeypatch.setattr(other, "_queue_now", clock)
    barrier = threading.Barrier(2)

    def finish():
        barrier.wait(timeout=5)
        return _finish(queue, attempt)

    def cancel():
        barrier.wait(timeout=5)
        return other.request_agent_run_cancel(attempt["id"])

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            completed = pool.submit(finish)
            cancelled = pool.submit(cancel)
            assert completed.result(timeout=10) is True
            assert cancelled.result(timeout=10) is not None
        final = _saved(queue, attempt["id"])
        assert final["status"] in {"verified", "cancelled"}
        if final["status"] == "verified":
            assert json.loads(final["result_json"])["status"] == "verified"
            assert final["cancel_requested_at"] is None
        else:
            assert final["result_json"] is None
            assert final["cancel_requested_at"] is not None
        assert _finish(queue, attempt) is False
        assert queue.request_agent_run_cancel(attempt["id"]) == final
    finally:
        other.close()


@pytest.mark.parametrize("lease_seconds", [0.0, -1.0, 3_601.0, float("nan"), float("inf")])
def test_invalid_lease_never_consumes_a_task(queue: DemoStore, lease_seconds: float) -> None:
    run = _enqueue(queue)
    with pytest.raises(ValueError):
        queue.claim_next_agent_run(worker_id="worker-a", lease_seconds=lease_seconds)
    saved = _saved(queue, run["id"])
    assert saved["status"] == "queued"
    assert saved["attempt_count"] == 0


def test_terminal_history_and_artifact_location_survive_reopen(
    queue: DemoStore, clock: QueueClock
) -> None:
    _enqueue(queue)
    first = _claim(queue)
    clock.now = first["lease_expires_at"]
    second = _claim(queue, "worker-b")
    assert queue.set_agent_run_artifact_dir(
        second["id"], "attempts/second", worker_id=second["worker_id"],
        lease_token=second["lease_token"],
    )
    assert _finish(queue, second)
    before = _saved(queue, second["id"])
    history = queue.list_agent_run_events(second["id"])
    assert len(history) >= 5  # Submission, two claims, expiry recovery, terminal outcome.
    assert [event["id"] for event in history] == sorted(event["id"] for event in history)
    assert {event["attempt_count"] for event in history} >= {0, 1, 2}
    other = DemoStore(queue.db_path)
    try:
        assert _saved(other, second["id"]) == before
        assert other.list_agent_run_events(second["id"]) == history
        assert other.claim_next_agent_run(worker_id="worker-c") is None
        assert _saved(other, second["id"])["artifact_dir"] == "attempts/second"
    finally:
        other.close()


def _legacy_database(path: Path) -> None:
    """Build the real Round4 queue schema, plus a business row migration must preserve."""
    with sqlite3.connect(path) as connection:
        connection.executescript("""
            CREATE TABLE customers (
                id TEXT PRIMARY KEY, name TEXT NOT NULL, email TEXT NOT NULL,
                priority TEXT NOT NULL, status TEXT NOT NULL, owner TEXT NOT NULL,
                last_contact TEXT NOT NULL
            );
            INSERT INTO customers VALUES (
                'CUST-0005', 'Existing customer', 'existing@example.test',
                'high', 'active', 'sales-1', '2026-11-15'
            );
            CREATE TABLE agent_runs (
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
            CREATE INDEX idx_agent_runs_status_created ON agent_runs(status, created_at);
        """)
        for status in ("queued", "running", "verified", "completed_unverified", "failed"):
            terminal = status not in {"queued", "running"}
            connection.execute(
                "INSERT INTO agent_runs (id, task_id, task_json, provider, status, "
                "idempotency_key, created_at, started_at, finished_at, result_json, error_code) "
                "VALUES (?, ?, ?, 'fixture', ?, ?, ?, ?, ?, ?, ?)",
                (
                    f"RUN-LEGACY-{status}", "LEASE-CUSTOMER-001", _task(), status,
                    f"legacy-key-{status}", "2026-12-02 07:00:00",
                    "2026-12-02 07:00:01" if status != "queued" else None,
                    "2026-12-02 07:00:02" if terminal else None,
                    json.dumps({"status": status, "sentinel": "original-result"})
                    if terminal else None,
                    "original_failure" if status == "failed" else None,
                ),
            )


def test_round4_migration_preserves_history_and_fails_unowned_legacy_run(tmp_path: Path) -> None:
    path = tmp_path / "legacy.sqlite3"
    _legacy_database(path)
    migrated = DemoStore(path)
    try:
        assert len(migrated.list_agent_runs()) == 5
        for status in ("queued", "verified", "completed_unverified", "failed"):
            row = _saved(migrated, f"RUN-LEGACY-{status}")
            assert row["status"] == status
            assert row["task_json"] == _task()
            if status != "queued":
                assert json.loads(row["result_json"])["sentinel"] == "original-result"
        failed = _saved(migrated, "RUN-LEGACY-running")
        assert failed["status"] == "failed"
        assert failed["error_code"] == "legacy_worker_interrupted"
        assert failed["finished_at"] is not None
        assert migrated.get_customer("CUST-0005")["name"] == "Existing customer"
        before = migrated.list_agent_runs()
        events = migrated.list_agent_run_events("RUN-LEGACY-running")
    finally:
        migrated.close()
    reopened = DemoStore(path)
    try:
        assert reopened.list_agent_runs() == before
        assert reopened.list_agent_run_events("RUN-LEGACY-running") == events
        assert reopened.request_agent_run_cancel("RUN-LEGACY-queued")["status"] == "cancelled"
    finally:
        reopened.close()


def test_concurrent_open_of_round4_database_migrates_once(tmp_path: Path) -> None:
    path = tmp_path / "parallel-migration.sqlite3"
    _legacy_database(path)
    barrier = threading.Barrier(2)

    def open_store():
        barrier.wait(timeout=5)
        instance = DemoStore(path)
        try:
            return (
                instance.list_agent_runs(), instance.list_agent_run_events("RUN-LEGACY-running")
            )
        finally:
            instance.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(open_store)
        second = pool.submit(open_store)
        first_rows, first_events = first.result(timeout=15)
        second_rows, second_events = second.result(timeout=15)
    assert first_rows == second_rows
    assert first_events == second_events
    assert len(first_rows) == 5
    assert sum(row["error_code"] == "legacy_worker_interrupted" for row in first_rows) == 1


def test_failed_migration_rolls_back_old_schema_and_rows(tmp_path: Path) -> None:
    path = tmp_path / "failed-migration.sqlite3"
    _legacy_database(path)
    # Model a damaged old file. Rebuilding into the new validated table must fail
    # without leaving a half-renamed table, lost rows, or a falsely advanced schema.
    with sqlite3.connect(path) as connection:
        connection.execute("PRAGMA ignore_check_constraints = ON")
        connection.execute(
            "UPDATE agent_runs SET status = 'damaged-status' WHERE id = 'RUN-LEGACY-queued'"
        )
        original_schema = connection.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'agent_runs'"
        ).fetchone()[0]
    with pytest.raises(sqlite3.IntegrityError):
        DemoStore(path)
    with sqlite3.connect(path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM agent_runs").fetchone()[0] == 5
        assert connection.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'agent_runs'"
        ).fetchone()[0] == original_schema
        assert connection.execute(
            "SELECT status FROM agent_runs WHERE id = 'RUN-LEGACY-queued'"
        ).fetchone()[0] == "damaged-status"
        connection.execute(
            "UPDATE agent_runs SET status = 'queued' WHERE id = 'RUN-LEGACY-queued'"
        )
    repaired = DemoStore(path)
    try:
        assert len(repaired.list_agent_runs()) == 5
        assert _saved(repaired, "RUN-LEGACY-queued")["status"] == "queued"
        assert _saved(repaired, "RUN-LEGACY-running")["status"] == "failed"
    finally:
        repaired.close()
