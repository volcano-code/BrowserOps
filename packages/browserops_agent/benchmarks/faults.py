"""Measured cancellation and natural lease recovery with real isolated attempts."""

from __future__ import annotations

import asyncio
import hashlib
import json
import signal
import sqlite3
from dataclasses import asdict
from pathlib import Path
from typing import Any

import httpx

from browserops_agent.contracts import AgentTask
from browserops_agent.grader import DemoReadOnlyGrader
from browserops_agent.worker import WorkerSettings
from browserops_browser.resources import resource_snapshot

from .common import TERMINAL, BenchmarkFailure, wait_until
from .evidence import export_attempt, verify_isolation, verify_success
from .processes import is_running, start_worker
from .workspace import BenchmarkWorkspace

FAULT_SETTINGS = WorkerSettings(
    lease_seconds=3,
    heartbeat_seconds=0.2,
    attempt_timeout_seconds=60,
    shutdown_seconds=3,
    poll_seconds=0.05,
)


def _capabilities(workspace: BenchmarkWorkspace) -> dict[str, int | float | None]:
    with sqlite3.connect(workspace.identity.path) as connection:
        # This clock is used only to describe residual capability TTL. It is not
        # subtracted from controller monotonic fault timing.
        now = connection.execute("SELECT (julianday('now') - 2440587.5) * 86400.0").fetchone()[0]
        rows = connection.execute("SELECT expires_at FROM service_tokens").fetchall()
    ttl_live = [float(row[0]) - now for row in rows if row[0] > now]
    return {
        "stored_rows": len(rows),
        # Unexpired storage is not permission: the ordinary HTTP read path also
        # checks the current queue lease, cancellation, owner and attempt fence.
        "ttl_live_rows": len(ttl_live),
        "maximum_remaining_ttl_seconds": max(ttl_live) if ttl_live else None,
    }


def _capability_row(workspace: BenchmarkWorkspace, token: str) -> dict[str, bool | float | None]:
    """Describe one residual row without exporting its bearer or identifying hash."""
    with sqlite3.connect(workspace.identity.path) as connection:
        row = connection.execute(
            "SELECT expires_at, (julianday('now') - 2440587.5) * 86400.0 "
            "FROM service_tokens WHERE token_hash=?",
            (hashlib.sha256(token.encode("ascii")).hexdigest(),),
        ).fetchone()
    remaining = max(0.0, float(row[0] - row[1])) if row is not None else None
    return {
        "stored": row is not None,
        "ttl_live": remaining is not None and remaining > 0,
        "remaining_ttl_seconds": remaining,
    }


def _original_lease_ended(workspace: BenchmarkWorkspace, run_id: str) -> bool:
    """Read the real queue clock without advancing time or changing the lease."""
    with sqlite3.connect(workspace.context.database_path) as connection:
        row = connection.execute(
            "SELECT status, attempt_count, cancel_requested_at, lease_expires_at, "
            "(julianday('now') - 2440587.5) * 86400.0 FROM agent_runs WHERE id=?",
            (run_id,),
        ).fetchone()
    if row is None:
        raise BenchmarkFailure("fault_run_missing_during_capability_probe")
    return bool(
        row[0] != "running"
        or row[1] != 1
        or row[2] is not None
        or row[3] is None
        or row[3] <= row[4]
    )


async def _probe_capability(
    workspace: BenchmarkWorkspace, token: str, *, transport: httpx.AsyncBaseTransport | None = None
) -> int:
    """Exercise the guarded HTTP read using a real captured worker credential.

    Only a status code leaves this helper. Response/header/exception text must
    never enter the published report; the optional transport is for unit tests.
    """
    try:
        async with httpx.AsyncClient(
            timeout=2.0, trust_env=False, follow_redirects=False, transport=transport
        ) as client:
            async with client.stream(
                "GET",
                workspace.origin + "/api/workspace",
                headers={
                    "Authorization": "Bearer " + token,
                    "X-Workspace-ID": workspace.context.id,
                },
            ) as response:
                content = bytearray()
                async for chunk in response.aiter_bytes():
                    content.extend(chunk)
                    if len(content) > 16_384:
                        raise BenchmarkFailure("fault_capability_response_too_large")
                body = json.loads(content)
                if response.status_code == 200:
                    if not isinstance(body, dict) or body != {
                        "id": workspace.context.id,
                        "name": workspace.context.name,
                        "data_binding": workspace.context.data_binding,
                    }:
                        raise BenchmarkFailure("fault_capability_workspace_mismatch")
                elif response.status_code != 401 or not (
                    isinstance(body, dict)
                    and set(body) == {"detail"}
                    and isinstance(body["detail"], str)
                ):
                    raise BenchmarkFailure("fault_capability_unexpected_response")
                return response.status_code
    except (httpx.HTTPError, ValueError, UnicodeError):
        raise BenchmarkFailure("fault_capability_probe_unavailable") from None


def _events(workspace: BenchmarkWorkspace, run_id: str) -> list[dict[str, Any]]:
    return [
        {key: event[key] for key in ("kind", "attempt_count", "created_at", "code")}
        for event in workspace.events(run_id)
    ]


def _assert_sequence(events: list[dict[str, Any]], sequence: list[tuple[str, int]]) -> None:
    positions = []
    for item in sequence:
        matching = [
            index
            for index, event in enumerate(events)
            if (event["kind"], event["attempt_count"]) == item
        ]
        if len(matching) != 1:
            raise BenchmarkFailure("fault_event_sequence_invalid")
        positions.append(matching[0])
    if positions != sorted(positions):
        raise BenchmarkFailure("fault_event_sequence_invalid")


async def run_fault_probe(
    kind: str,
    *,
    repetition: int,
    output: Path,
    poll_seconds: float,
    timeout_seconds: float,
) -> dict[str, Any]:
    if kind not in {"cancellation", "supervisor_crash"}:
        raise ValueError("unsupported fault probe")
    facts: dict[str, Any] = {
        "kind": kind,
        "repetition": repetition,
        "passed": False,
        "clock": "controller_monotonic",
        "poll_seconds": poll_seconds,
        "worker_settings": asdict(FAULT_SETTINGS),
        "measurements_seconds": {},
        "cleanup_observation": "tracked_pid_starttime_not_running_including_zombies",
        "resources_before": resource_snapshot(),
    }
    loop = asyncio.get_running_loop()
    with BenchmarkWorkspace() as workspace:
        if workspace.root.is_relative_to(output.resolve()):
            raise BenchmarkFailure("private_state_inside_output")
        baseline = DemoReadOnlyGrader(workspace.context.database_path).capture()
        task = AgentTask.model_validate(
            {
                "task_id": f"FAULT-{kind.upper()}-{repetition}",
                "instruction": "Return the complete customer record for CUST-0005.",
                "goal": {"kind": "customer_lookup", "customer_id": "CUST-0005"},
            }
        )
        run_id = f"RUN-{kind.upper()}-{repetition}"
        workspace.gate.arm("/crm/customers/CUST-0005", timeout_seconds=120)
        workspace.enqueue(task, run_id)
        worker = await start_worker(workspace, FAULT_SETTINGS, "fault-original")
        replacement = None
        original_token = None
        try:

            def ready() -> bool:
                if worker.process.returncode is not None:
                    raise BenchmarkFailure("fault_worker_exited_before_read")
                current = workspace.get_run(run_id)
                if current["status"] in TERMINAL:
                    raise BenchmarkFailure("fault_attempt_finished_before_read")
                return workspace.gate.reached.is_set()

            await wait_until(
                ready,
                timeout_seconds=60,
                poll_seconds=poll_seconds,
                code="fault_read_not_reached",
            )
            original = workspace.get_run(run_id)
            if original["attempt_count"] != 1 or original["status"] != "running":
                raise BenchmarkFailure("fault_original_attempt_invalid")
            original_directory = Path(original["artifact_dir"])
            facts["original_isolation"] = verify_isolation(original_directory)
            tracked = worker.observe_descendants()
            if not tracked or not any(is_running(identity) for identity in tracked):
                raise BenchmarkFailure("fault_no_live_descendants")
            facts["tracked_processes"] = len(tracked)
            facts["injected_after"] = "isolated_browser_business_read_reached_test_gate"
            original_token = workspace.gate.take_service_token()
            if original_token is None:
                raise BenchmarkFailure("fault_worker_capability_not_captured")
            before_status = await _probe_capability(workspace, original_token)
            before_row = _capability_row(workspace, original_token)
            if before_status != 200 or before_row["ttl_live"] is not True:
                raise BenchmarkFailure("fault_original_capability_not_authorized")
            facts["capability_probe"] = {
                "path": "/api/workspace",
                "credential_source": "first_gated_worker_request_private_memory_only",
                "before_fault_http_status": before_status,
                "before_fault_record": before_row,
                "timing_scope": "includes_guarded_http_probes_and_polling_observation_delay",
            }
            injected = loop.time()
            if kind == "cancellation":
                workspace.context.store.request_agent_run_cancel(run_id)
                denied_status = await _probe_capability(workspace, original_token)
                denied_seen = loop.time()
                if denied_status != 401:
                    raise BenchmarkFailure("cancelled_capability_still_authorized")
                facts["capability_probe"]["after_cancel_commit"] = {
                    "http_status": denied_status,
                    "record": _capability_row(workspace, original_token),
                }
                terminal_seen = stopped_seen = None
                deadline = injected + timeout_seconds
                while terminal_seen is None or stopped_seen is None:
                    current = workspace.get_run(run_id)
                    now = loop.time()
                    if current["status"] in TERMINAL and terminal_seen is None:
                        terminal_seen = now
                    if (
                        not any(is_running(identity) for identity in tracked)
                        and stopped_seen is None
                    ):
                        stopped_seen = now
                    if now >= deadline:
                        raise BenchmarkFailure("cancellation_observation_timeout")
                    await asyncio.sleep(poll_seconds)
                if (
                    current["status"] != "cancelled"
                    or current["result_json"] is not None
                    or current["attempt_count"] != 1
                ):
                    raise BenchmarkFailure("cancellation_result_invalid")
                facts["measurements_seconds"] = {
                    "cancel_to_terminal": terminal_seen - injected,
                    "cancel_to_tracked_processes_stopped": stopped_seen - injected,
                    "cancel_to_old_capability_denied": denied_seen - injected,
                }
                facts["events"] = _events(workspace, run_id)
                _assert_sequence(
                    facts["events"], [("claimed", 1), ("cancel_requested", 1), ("cancelled", 1)]
                )
                await wait_until(
                    lambda: _capabilities(workspace)["stored_rows"] == 0,
                    timeout_seconds=5,
                    poll_seconds=poll_seconds,
                    code="cancellation_capability_left",
                )
                facts["capabilities"] = _capabilities(workspace)
                facts["result_published"] = False
            else:
                worker.kill_supervisor()
                if await asyncio.wait_for(worker.process.wait(), timeout=3) != -signal.SIGKILL:
                    raise BenchmarkFailure("supervisor_kill_not_observed")
                replacement = await start_worker(workspace, FAULT_SETTINGS, "fault-replacement")
                stopped_seen = reclaimed_seen = denied_seen = None
                deadline = injected + timeout_seconds
                while stopped_seen is None or reclaimed_seen is None or denied_seen is None:
                    current = workspace.get_run(run_id)
                    now = loop.time()
                    if (
                        not any(is_running(identity) for identity in tracked)
                        and stopped_seen is None
                    ):
                        stopped_seen = now
                    if current["attempt_count"] == 2 and reclaimed_seen is None:
                        if current["status"] != "running":
                            raise BenchmarkFailure("recovery_not_observed_running")
                        reclaimed_seen = now
                        before_events = workspace.events(run_id)
                        # Explicit stale-result fault injection through the queue
                        # API, not a claim that an old model actually returned it.
                        accepted = workspace.context.store.finish_agent_run(
                            run_id,
                            "verified",
                            '{"status":"verified","fault":"stale"}',
                            worker_id=original["worker_id"],
                            lease_token=original["lease_token"],
                        )
                        after = workspace.get_run(run_id)
                        if (
                            accepted
                            or after["status"] != "running"
                            or after["attempt_count"] != 2
                            or after["result_json"] is not None
                            or workspace.events(run_id) != before_events
                        ):
                            raise BenchmarkFailure("stale_owner_result_accepted")
                        facts["stale_finish_injection"] = (
                            "rejected_without_terminal_or_event_change"
                        )
                    if denied_seen is None:
                        status = await _probe_capability(workspace, original_token)
                        if status == 401:
                            denied_seen = loop.time()
                            row = _capability_row(workspace, original_token)
                            if row["ttl_live"] is not True:
                                raise BenchmarkFailure("fault_old_capability_ttl_not_live")
                            if not _original_lease_ended(workspace, run_id):
                                raise BenchmarkFailure("fault_capability_denied_before_lease_end")
                            facts["capability_probe"]["after_original_lease_ended"] = {
                                "http_status": status,
                                "record": row,
                                "original_lease_ended": True,
                            }
                    if replacement.process.returncode is not None:
                        raise BenchmarkFailure("replacement_worker_exited")
                    if loop.time() >= deadline:
                        raise BenchmarkFailure("recovery_observation_timeout")
                    await asyncio.sleep(poll_seconds)
                workspace.gate.release()
                terminal = await wait_until(
                    lambda: (
                        record
                        if (record := workspace.get_run(run_id))["status"] in TERMINAL
                        else None
                    ),
                    timeout_seconds=60,
                    poll_seconds=poll_seconds,
                    code="recovery_completion_timeout",
                )
                completed = loop.time()
                if terminal is None:
                    raise BenchmarkFailure("recovery_completion_missing")
                facts["measurements_seconds"] = {
                    "kill_to_reclaimed_attempt": reclaimed_seen - injected,
                    "kill_to_verified_terminal": completed - injected,
                    "kill_to_old_tracked_processes_stopped": stopped_seen - injected,
                    "kill_to_old_capability_denied": denied_seen - injected,
                }
                facts["verification"] = verify_success(
                    task=task,
                    record=terminal,
                    database_path=workspace.context.database_path,
                    baseline=baseline,
                    artifact_root=workspace.context.artifact_root,
                )
                if terminal["attempt_count"] != 2:
                    raise BenchmarkFailure("recovery_attempt_count_invalid")
                facts["events"] = _events(workspace, run_id)
                _assert_sequence(
                    facts["events"],
                    [
                        ("claimed", 1),
                        ("lease_expired", 1),
                        ("requeued", 1),
                        ("claimed", 2),
                        ("verified", 2),
                    ],
                )
                facts["attempt_2_evidence"] = export_attempt(
                    Path(terminal["artifact_dir"]), output / "evidence" / run_id / "attempt-002"
                )
                # SIGKILL prevents token-row retirement. Real HTTP denial above
                # proves loss of read authority while that row's TTL is still live.
                # Keep the row untouched; deletion and authorization are distinct.
                await replacement.close()
                facts["capabilities"] = _capabilities(workspace)
                after_recovery_status = await _probe_capability(workspace, original_token)
                if after_recovery_status != 401:
                    raise BenchmarkFailure("fault_old_capability_revived_after_recovery")
                facts["capability_probe"]["after_recovery_http_status"] = after_recovery_status
                facts["old_capability_row_removal"] = (
                    "expired_row_pruning_on_issuance_or_private_workspace_cleanup"
                )
                facts["old_capability_read_authority"] = "denied_by_lease_binding"
                facts["immediate_old_capability_revocation_claimed"] = False
            workspace.gate.release()
            if workspace.gate.timed_out.is_set():
                raise BenchmarkFailure("fault_gate_timed_out")
            facts["attempt_1_evidence"] = export_attempt(
                original_directory, output / "evidence" / run_id / "attempt-001"
            )
            facts["business_state_unchanged"] = workspace.business_sha256() == baseline.sha256
            if not facts["business_state_unchanged"]:
                raise BenchmarkFailure("fault_business_state_changed")
            facts["passed"] = True
        except Exception as exc:
            facts["error_code"] = getattr(exc, "code", "fault_probe_failed")
            facts["error_type"] = type(exc).__name__
        finally:
            # Only after the observed result is fixed do cleanup fallbacks run.
            workspace.gate.release()
            original_token = None
            for owned_worker in (replacement, worker):
                if owned_worker is None:
                    continue
                try:
                    await owned_worker.close()
                except Exception as exc:
                    facts["passed"] = False
                    facts["cleanup_error"] = type(exc).__name__
                    facts.setdefault("error_code", "fault_cleanup_failed")
            facts["resources_after_cleanup"] = resource_snapshot()
            if not facts["passed"]:
                # Keep diagnostic evidence before deleting this private fixture.
                # No incomplete journal or cleanup fallback can become a success.
                try:
                    facts["events"] = _events(workspace, run_id)
                except Exception as exc:
                    facts["diagnostic_event_error"] = type(exc).__name__
                for attempt in (1, 2):
                    source = workspace.context.artifact_root / run_id / f"attempt-{attempt:03d}"
                    target = output / "evidence" / run_id / source.name
                    if not source.exists() or target.exists():
                        continue
                    try:
                        facts[f"attempt_{attempt}_diagnostic_evidence"] = export_attempt(
                            source, target
                        )
                    except Exception as exc:
                        facts[f"attempt_{attempt}_diagnostic_error"] = getattr(
                            exc, "code", "diagnostic_export_failed"
                        )
    return facts
