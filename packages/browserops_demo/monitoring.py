"""Administrator-authorized snapshots and bounded Prometheus exposition."""

from __future__ import annotations

import math
import os
import sqlite3
from pathlib import Path
from typing import Any

from .identity import IdentityStore
from .operational_store import EVIDENCE_STATES, QUEUE_STATES, OperationalError
from .workspaces import WorkspaceContext


def presence_interval_from_env() -> float:
    try:
        value = float(os.getenv("BROWSEROPS_WORKER_PRESENCE_INTERVAL_SECONDS", "5"))
    except ValueError:
        raise OperationalError("worker_presence_interval_invalid", 422) from None
    if not math.isfinite(value) or not 0.1 <= value <= 60:
        raise OperationalError("worker_presence_interval_invalid", 422)
    return value


class MonitoringService:
    """Identity -> workspace lock order, no network work under either lock."""

    def __init__(self, context: WorkspaceContext, identity: IdentityStore) -> None:
        expected = Path(identity.path).parent / "workspaces" / context.id / "data.sqlite3"
        if (
            identity.path == ":memory:"
            or context.database_path != expected.resolve()
            or Path(context.store.db_path).resolve() != context.database_path
        ):
            raise OperationalError("operations_binding_mismatch")
        self.context = context
        self.identity = identity

    def _probe_identity_write(self) -> None:
        connection = self.identity._connection
        before = connection.execute(
            "SELECT value FROM identity_probe WHERE singleton=1"
        ).fetchone()
        if before is None or type(before[0]) is not int or before[0] not in {0, 1}:
            raise OperationalError("operations_identity_probe_invalid")
        connection.execute("SAVEPOINT operations_identity_probe")
        try:
            if connection.execute(
                "UPDATE identity_probe SET value=1-value WHERE singleton=1"
            ).rowcount != 1:
                raise OperationalError("operations_identity_probe_invalid")
            if connection.execute(
                "SELECT value FROM identity_probe WHERE singleton=1"
            ).fetchone()[0] != 1 - before[0]:
                raise OperationalError("operations_identity_probe_invalid")
        finally:
            connection.execute("ROLLBACK TO operations_identity_probe")
            connection.execute("RELEASE operations_identity_probe")

    def snapshot(self, *, actor_id: str, session_token: str | None) -> dict[str, Any]:
        def validate() -> None:
            self.identity.assert_operation_actor(
                workspace_id=self.context.id,
                actor_id=actor_id,
                session_token=session_token,
                permission="audit.read",
            )

        try:
            with self.identity.operation_guard(
                workspace_id=self.context.id, actor_id=actor_id,
                session_token=session_token, permission="audit.read",
            ):
                self._probe_identity_write()
                snapshot = self.context.store.operational_snapshot(
                    workspace_id=self.context.id, data_binding=self.context.data_binding,
                    validate_request=validate,
                )
                validate()
                snapshot["checks"].update({
                    "api": "responding", "configuration": "validated",
                    "identity_database": "read_write",
                })
                return snapshot
        except sqlite3.Error:
            raise OperationalError("operations_identity_unavailable") from None


def prometheus_metrics(snapshot: dict[str, Any]) -> str:
    """Only fixed metric/label names and finite numeric values leave this renderer.

    Tenant selection remains in the authenticated HTTP request. Identifiers,
    task text, host paths, errors and credentials are never label values.
    All series are current gauges; no lifetime-counter or cross-restart claim.
    """
    lines: list[str] = []

    def family(name: str, help_text: str) -> str:
        full = "browserops_" + name
        lines.extend([f"# HELP {full} {help_text}", f"# TYPE {full} gauge"])
        return full

    def sample(name: str, value: int | float | bool, label: str = "") -> None:
        if isinstance(value, bool):
            value = int(value)
        if not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
            raise OperationalError("operations_snapshot_invalid")
        lines.append(f"{name}{label} {value:.12g}")

    sample(family("workspace_ready", "Writable databases and a fresh supervisor heartbeat."),
           snapshot["ready"])
    for key in ("identity_database", "workspace_database"):
        sample(family(key + "_writable", "Last local rolled-back UPDATE probe succeeded."),
               snapshot["checks"][key] == "read_write")
    sample(family("snapshot_timestamp_seconds", "Workspace database timestamp of this snapshot."),
           snapshot["observed_at"])
    name = family("worker_processes", "Retained supervisor registrations by presence state.")
    for state in ("fresh", "stale", "stopped"):
        sample(name, snapshot["workers"][state], '{state="' + state + '"}')
    age = snapshot["workers"]["latest_heartbeat_age_seconds"]
    if age is not None:
        sample(family("worker_latest_heartbeat_age_seconds",
                      "Age of the latest heartbeat, including stopped registrations."),
               age)
    name = family("queue_runs", "Current workspace task rows by terminal or queue state.")
    for state in QUEUE_STATES:
        sample(name, snapshot["queue"]["counts"][state], '{state="' + state + '"}')
    for key, help_text in (
        ("oldest_queued_age_seconds", "Age of the oldest queued task; zero for an empty queue."),
        ("expired_leases", "Running tasks with an expired lease at observation time."),
        ("unbound_runs", "Imported task rows without trusted workspace provenance."),
    ):
        sample(family("queue_" + key, help_text), snapshot["queue"][key])
    name = family("evidence_archives", "Current terminal attempts by evidence availability.")
    for state in EVIDENCE_STATES:
        sample(name, snapshot["evidence"]["counts"][state], '{state="' + state + '"}')
    for key, help_text in (
        ("retained_bytes", "Stored ZIP bytes, including expired but unpruned archives."),
        ("quota_bytes", "Workspace quota for retained ZIP bytes, not database file size."),
        ("retention_days", "Policy applied to future successful archive seals."),
    ):
        sample(family("evidence_" + key, help_text), snapshot["evidence"][key])
    return "\n".join(lines) + "\n"
