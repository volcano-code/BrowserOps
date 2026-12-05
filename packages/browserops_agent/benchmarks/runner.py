"""Secure, fixture-only worker load measurements and real fault acceptance."""

from __future__ import annotations

import asyncio
import hashlib
import importlib.metadata
import json
import math
import os
import platform
import subprocess
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from playwright.async_api import async_playwright

from browserops_agent.contracts import AgentTask
from browserops_agent.grader import DemoReadOnlyGrader
from browserops_agent.trace import write_json
from browserops_agent.worker import WorkerSettings
from browserops_browser.executable import resolve_chromium_executable
from browserops_browser.resources import resource_snapshot
from browserops_browser.sandbox import BrowserIsolationUnavailable, BubblewrapBrowserLaunch

from .common import TERMINAL, BenchmarkFailure
from .evidence import EvidenceError, export_attempt, verify_success
from .faults import run_fault_probe
from .metrics import queue_durations, summarize_batch
from .processes import WorkerProcess, is_running, process_identity, start_worker
from .workspace import BenchmarkWorkspace

LOAD_SETTINGS = WorkerSettings(
    lease_seconds=12,
    heartbeat_seconds=0.5,
    attempt_timeout_seconds=60,
    shutdown_seconds=3,
    poll_seconds=0.05,
)


@dataclass(frozen=True)
class BenchmarkConfig:
    concurrency: tuple[int, ...] = (1, 2, 4)
    samples_per_level: int = 12
    warmup_per_worker: int = 1
    fault_repetitions: int = 1
    poll_seconds: float = 0.025
    batch_timeout_seconds: float = 180
    total_timeout_seconds: float = 600

    def __post_init__(self) -> None:
        if (
            not isinstance(self.concurrency, tuple)
            or not self.concurrency
            or any(type(value) is not int or not 1 <= value <= 8 for value in self.concurrency)
            or len(set(self.concurrency)) != len(self.concurrency)
        ):
            raise ValueError("concurrency must contain distinct worker counts from 1 to 8")
        for name, maximum in (
            ("samples_per_level", 500),
            ("warmup_per_worker", 10),
            ("fault_repetitions", 10),
        ):
            value = getattr(self, name)
            if type(value) is not int or not 1 <= value <= maximum:
                raise ValueError(f"{name} must be an integer from 1 to {maximum}")
        if self.samples_per_level < max(self.concurrency):
            raise ValueError("samples_per_level must cover the largest worker pool")
        for name, minimum, maximum in (
            ("poll_seconds", 0.005, 1),
            ("batch_timeout_seconds", 10, 3600),
            ("total_timeout_seconds", 30, 7200),
        ):
            value = getattr(self, name)
            if (
                isinstance(value, bool)
                or not isinstance(value, (float, int))
                or not math.isfinite(value)
            ):
                raise ValueError(f"{name} must be a finite duration")
            if not minimum <= value <= maximum:
                raise ValueError(f"{name} is outside its supported range")


def benchmark_task(index: int, identifier: str) -> AgentTask:
    # The same ordered mix is reused at every concurrency level, without expected
    # answer rows in the task or model input.
    goals = (
        {"kind": "customer_lookup", "customer_id": "CUST-0005"},
        {"kind": "customer_segment", "priority": "high", "inactive_days": 14},
        {"kind": "ticket_lookup", "customer_id": "CUST-0005", "status": "open"},
    )
    return AgentTask.model_validate(
        {
            "task_id": identifier,
            "instruction": "Read all complete records matching the supplied structured goal.",
            "goal": goals[index % len(goals)],
        }
    )


def _git(command: list[str]) -> str | None:
    try:
        result = subprocess.run(
            ["git", *command], capture_output=True, text=True, timeout=3, check=False
        )
        return result.stdout.strip() if result.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def environment_manifest() -> dict[str, Any]:
    lock = Path("uv.lock")
    status = _git(["status", "--porcelain", "--untracked-files=normal"])
    try:
        memory_bytes = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    except (OSError, ValueError):
        memory_bytes = None
    return {
        "git_commit": _git(["rev-parse", "HEAD"]),
        "git_dirty": bool(status) if status is not None else None,
        "github_sha": os.getenv("GITHUB_SHA"),
        "github_run_id": os.getenv("GITHUB_RUN_ID"),
        "github_job": os.getenv("GITHUB_JOB"),
        "platform": platform.system(),
        "kernel": platform.release(),
        "machine": platform.machine(),
        "python": platform.python_version(),
        "logical_cpus": os.cpu_count(),
        "affinity_cpus": len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else None,
        "physical_memory_bytes": memory_bytes,
        "resources": resource_snapshot(),
        "packages": {
            name: importlib.metadata.version(name)
            for name in ("playwright", "httpx", "uvicorn", "fastapi")
        },
        "uv_lock_sha256": hashlib.sha256(lock.read_bytes()).hexdigest() if lock.is_file() else None,
    }


async def _preflight(output: Path) -> dict[str, Any]:
    async with async_playwright() as playwright:
        executable = resolve_chromium_executable(
            playwright.chromium.executable_path,
            explicit_path=os.getenv("BROWSEROPS_CHROMIUM_EXECUTABLE"),
        )
    with BubblewrapBrowserLaunch(executable, protected_paths=[Path.cwd(), output]) as launch:
        report = launch.evidence
    with Path(executable).open("rb") as stream:
        report["browser_binary_sha256"] = hashlib.file_digest(stream, "sha256").hexdigest()
    report["browser_binary_name"] = Path(executable).name
    report["browser_selection"] = (
        "explicit_override"
        if os.getenv("BROWSEROPS_CHROMIUM_EXECUTABLE")
        else "playwright_headless_shell"
    )
    return report


def _duration_fields(events: list[dict[str, Any]], status: str) -> dict[str, float]:
    if any(
        not isinstance(event, dict) or not {"kind", "attempt_count", "created_at"}.issubset(event)
        for event in events
    ):
        raise BenchmarkFailure("load_event_sequence_invalid")
    queued = [event for event in events if event["kind"] == "queued"]
    claimed = [event for event in events if event["kind"] == "claimed"]
    terminal = [event for event in events if event["kind"] in TERMINAL]
    if (
        len(queued) != 1
        or len(claimed) != 1
        or len(terminal) != 1
        or queued[0]["attempt_count"] != 0
        or claimed[0]["attempt_count"] != 1
        or terminal[0]["attempt_count"] != 1
        or terminal[0]["kind"] != status
        or any(event["kind"] in {"lease_expired", "requeued"} for event in events)
    ):
        raise BenchmarkFailure("load_event_sequence_invalid")
    return queue_durations(
        queued[0]["created_at"], claimed[0]["created_at"], terminal[0]["created_at"]
    )


async def _batch(
    workspace: BenchmarkWorkspace,
    workers: list[WorkerProcess],
    config: BenchmarkConfig,
    *,
    count: int,
    level: int,
    phase: str,
    output: Path,
) -> dict[str, Any]:
    loop = asyncio.get_running_loop()
    baseline = DemoReadOnlyGrader(workspace.context.database_path).capture()
    if baseline.sha256 != workspace.baseline_sha256:
        raise BenchmarkFailure("load_baseline_changed")
    submitted: dict[str, tuple[AgentTask, float]] = {}
    observed: dict[str, float] = {}
    records: dict[str, dict[str, Any]] = {}
    event_snapshots: dict[str, list[dict[str, Any]]] = {}
    peak_running, error_code = 0, None
    resources_before = resource_snapshot()
    start = loop.time()
    next_process_observation = start
    for index in range(count):
        run_id = f"RUN-C{level}-{phase.upper()}-{index:04d}"
        task = benchmark_task(index, run_id.removeprefix("RUN-"))
        before_enqueue = loop.time()
        workspace.enqueue(task, run_id)
        submitted[run_id] = (task, before_enqueue)
    deadline = start + config.batch_timeout_seconds
    while len(observed) != count:
        running = 0
        for run_id in submitted:
            if run_id in observed:
                continue
            row = workspace.get_run(run_id)
            records[run_id] = row
            running += int(row["status"] == "running")
            if row["status"] in TERMINAL:
                event_snapshots[run_id] = workspace.events(run_id)
                observed[run_id] = loop.time()
        peak_running = max(peak_running, running)
        if len(observed) == count:
            break
        if any(worker.process.returncode is not None for worker in workers):
            error_code = "load_worker_exited_early"
            break
        if loop.time() >= deadline:
            error_code = "load_batch_timeout"
            break
        if loop.time() >= next_process_observation:
            for worker in workers:
                worker.observe_descendants()
            next_process_observation = loop.time() + 0.1
        await asyncio.sleep(config.poll_seconds)
    end = loop.time()
    resources_after = resource_snapshot()
    samples = []
    for run_id, (task, submitted_at) in submitted.items():
        # Freeze the measurement population at the observation cutoff. Workers
        # may finish later, while grading/export takes place; those results must
        # never enter the numerator of this earlier throughput window.
        row, events = records[run_id], event_snapshots.get(run_id, [])
        sample: dict[str, Any] = {
            "run_id": run_id,
            "task_kind": task.goal.kind,
            "phase": phase,
            "status": row["status"],
            "error_code": row["error_code"],
            "attempt_count": row["attempt_count"],
            "result_verified": False,
            "measurement_valid": False,
            "queue_wait_seconds": None,
            "active_seconds": None,
            "end_to_end_seconds": None,
            "observed_seconds": observed[run_id] - submitted_at if run_id in observed else None,
            "enqueue_offset_seconds": submitted_at - start,
            "terminal_observed_offset_seconds": observed.get(run_id, end) - start
            if run_id in observed
            else None,
            "events": events,
        }
        if run_id in observed:
            try:
                sample.update(_duration_fields(events, row["status"]))
                sample["measurement_valid"] = True
            except (BenchmarkFailure, ValueError) as exc:
                sample["measurement_error"] = getattr(exc, "code", "invalid_event_clock")
        if row["status"] == "verified":
            try:
                sample["verification"] = verify_success(
                    task=task,
                    record=row,
                    database_path=workspace.context.database_path,
                    baseline=baseline,
                    artifact_root=workspace.context.artifact_root,
                )
                sample["result_verified"] = True
            except EvidenceError as exc:
                sample["verification_error"] = exc.code
        if row["artifact_dir"] is not None and row["status"] in TERMINAL:
            try:
                sample["evidence"] = export_attempt(
                    Path(row["artifact_dir"]), output / "evidence" / run_id / "attempt-001"
                )
            except EvidenceError as exc:
                sample["evidence_error"] = exc.code
                sample["result_verified"] = False
        samples.append(sample)
    summary = summarize_batch(samples, makespan_seconds=end - start)
    passed = (
        error_code is None
        and summary["all_verified"]
        and all(sample["measurement_valid"] for sample in samples)
        and workspace.business_sha256() == workspace.baseline_sha256
    )
    return {
        "concurrency": level,
        "phase": phase,
        "passed": bool(passed),
        "error_code": error_code,
        "peak_observed_running": peak_running,
        "owned_process_observation_seconds": 0.1,
        "resources_before": resources_before,
        "resources_after": resources_after,
        "task_mix": dict(Counter(sample["task_kind"] for sample in samples)),
        "summary": summary,
        "samples": samples,
    }


async def _load_level(level: int, config: BenchmarkConfig, output: Path) -> dict[str, Any]:
    workers: list[WorkerProcess] = []
    result: dict[str, Any] = {
        "concurrency": level,
        "passed": False,
        "warmup": None,
        "measured": None,
        "resources_before_workers": resource_snapshot(),
    }
    with BenchmarkWorkspace() as workspace:
        if workspace.root.is_relative_to(output.resolve()):
            raise BenchmarkFailure("private_state_inside_output")
        try:
            for index in range(level):
                workers.append(
                    await start_worker(workspace, LOAD_SETTINGS, f"load-{level}-{index}")
                )
            warmup = await _batch(
                workspace,
                workers,
                config,
                count=level * config.warmup_per_worker,
                level=level,
                phase="warmup",
                output=output,
            )
            result["warmup"] = warmup
            if not warmup["passed"]:
                return result
            measured = await _batch(
                workspace,
                workers,
                config,
                count=config.samples_per_level,
                level=level,
                phase="measured",
                output=output,
            )
            result.update(
                passed=measured["passed"],
                measured=measured,
                business_state_unchanged=workspace.business_sha256() == workspace.baseline_sha256,
            )
            return result
        finally:
            cleanup_errors = []
            for worker in reversed(workers):
                try:
                    await worker.close()
                except Exception as exc:
                    cleanup_errors.append(type(exc).__name__)
            tracked = set().union(*(worker.tracked for worker in workers))
            remaining = [process_identity(identity.pid) for identity in tracked]
            result["cleanup"] = {
                "tracked": len(tracked),
                "tracked_still_running": sum(is_running(identity) for identity in tracked),
                "tracked_zombies": sum(
                    current is not None and current[0] in tracked and current[1] == "Z"
                    for current in remaining
                ),
                "errors": cleanup_errors,
            }
            result["resources_after_cleanup"] = resource_snapshot()
            if cleanup_errors or result["cleanup"]["tracked_still_running"]:
                result.update(passed=False, error_code="load_cleanup_failed")


def render_markdown(report: dict[str, Any]) -> str:
    lines = [
        "# BrowserOps secure runtime benchmark",
        "",
        f"Status: **{report['status']}**. Provider: **fixture**. No live model was called.",
        "",
        "Fixed batches use one local SQLite workspace and real secure worker processes.",
        "Each task starts a fresh isolated Chromium; warmups warm host caches, not a browser pool.",
        "Enqueue is through the trusted queue API; HTTP submission/UI latency is excluded.",
        "",
        "| Workers | Samples | Verified | E2E P50 (s) | E2E P95 (s) | E2E P99 (s) |"
        " Verified tasks/s |",
        "|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for level in report["load_levels"]:
        measured = level.get("measured")
        if measured is None:
            lines.append(f"| {level['concurrency']} | — | warmup failed | — | — | — | — |")
            continue
        summary = measured["summary"]
        timing = summary["timings"]["end_to_end_seconds"]["summary"]
        values = [
            f"{timing[key]:.4f}" if timing else "—"
            for key in ("p50_seconds", "p95_seconds", "p99_seconds")
        ]
        lines.append(
            f"| {level['concurrency']} | {summary['attempted']} | "
            f"{summary['independently_verified']} | "
            + " | ".join(values)
            + f" | {summary['verified_throughput_per_second']:.4f} |"
        )
    lines += [
        "",
        "Quantiles use nearest rank. Below 20 samples P95 is the observed maximum;",
        "below 100 samples P99 is the observed maximum. These are descriptive observations,",
        "not population tail guarantees or a production SLA. Failures remain in sample counts",
        "and throughput uses the full controller-monotonic batch window.",
        "",
        "## Fault observations",
        "",
    ]
    for fault in report["faults"]:
        lines.append(f"### {fault['kind']} / repetition {fault['repetition']}")
        lines += ["", f"Passed: **{fault['passed']}**.", ""]
        for key, value in fault.get("measurements_seconds", {}).items():
            lines.append(f"- {key}: {value:.4f} seconds")
        probe = fault.get("capability_probe", {})
        if probe:
            lines.append(
                f"- Captured worker credential before fault: HTTP "
                f"{probe['before_fault_http_status']} on {probe['path']}."
            )
            for observation in ("after_cancel_commit", "after_original_lease_ended"):
                if observation in probe:
                    item = probe[observation]
                    lines.append(f"- {observation}: HTTP {item['http_status']}.")
                    remaining = item["record"]["remaining_ttl_seconds"]
                    if remaining is not None:
                        lines.append(
                            f"- Old credential row remaining TTL: {remaining:.4f} seconds."
                        )
        if fault.get("error_code"):
            lines.append(f"- Failure: {fault['error_code']}")
        if fault["kind"] == "supervisor_crash":
            lines += [
                "",
                "A killed supervisor cannot run its token-retirement finally block.",
                "TTL expiry is a separate backstop. Residual credential rows can remain until",
                "later issuance prunes expired rows or the private fixture is removed.",
                "Read authority is checked against the current lease: expiry, cancellation or",
                "a different attempt denies the old credential even while its row TTL is live.",
                "SIGKILL itself does not instantly end the lease; "
                "the probe observes natural expiry.",
            ]
        lines.append("")
    lines += [
        "## Provenance and scope",
        "",
        f"Commit: `{report.get('environment', {}).get('git_commit')}`.",
        "Configuration, clocks, lease settings, versions and raw samples are in report.json.",
        "Evidence retains original bytes and hashes; synthetic source paths are ephemeral.",
        "No identity/business databases or model credentials are exported.",
        "This measures a synthetic read-only workload on one host with fixture planning.",
        "It does not measure LLM quality, HTTP QPS, maximum capacity, distributed scheduling,",
        "or arbitrary-site performance.",
        "",
    ]
    return "\n".join(lines)


def _save(output: Path, report: dict[str, Any]) -> None:
    write_json(output / "report.json", report)
    (output / "report.md").write_text(render_markdown(report), encoding="utf-8")
    with (output / "samples.jsonl").open("w", encoding="utf-8") as stream:
        for level in report["load_levels"]:
            for phase in ("warmup", "measured"):
                if level.get(phase):
                    for sample in level[phase]["samples"]:
                        stream.write(
                            json.dumps(
                                {"concurrency": level["concurrency"], **sample}, allow_nan=False
                            )
                            + "\n"
                        )


async def run_benchmark(output: Path, config: BenchmarkConfig) -> dict[str, Any]:
    output = output.expanduser().resolve()
    output.mkdir(parents=True, exist_ok=False)
    report: dict[str, Any] = {
        "schema_version": 2,
        "benchmark_type": "secure_worker_fixture_runtime",
        "capability_authorization": "live_attempt_lease",
        "status": "running",
        "started_at": datetime.now(UTC).isoformat(),
        "provider": "fixture",
        "paid_model_calls": 0,
        "config": asdict(config),
        "worker_settings": asdict(LOAD_SETTINGS),
        "environment": environment_manifest(),
        "load_levels": [],
        "faults": [],
        "measurement_boundary": "trusted_queue_enqueue_to_durable_terminal_observation",
        "queue_clock": "fractional_sqlite_event_wall_clock",
        "controller_clock": "monotonic",
        "read_only": True,
    }
    _save(output, report)
    try:
        async with asyncio.timeout(config.total_timeout_seconds):
            report["preflight"] = await _preflight(output)
            for level in config.concurrency:
                result = await _load_level(level, config, output)
                report["load_levels"].append(result)
                _save(output, report)
                print(
                    json.dumps(
                        {
                            "benchmark_phase": "load",
                            "concurrency": level,
                            "passed": result["passed"],
                        }
                    ),
                    flush=True,
                )
                if not result["passed"]:
                    raise BenchmarkFailure("load_acceptance_failed")
            for repetition in range(1, config.fault_repetitions + 1):
                for kind in ("cancellation", "supervisor_crash"):
                    result = await run_fault_probe(
                        kind,
                        repetition=repetition,
                        output=output,
                        poll_seconds=config.poll_seconds,
                        timeout_seconds=30,
                    )
                    report["faults"].append(result)
                    _save(output, report)
                    print(
                        json.dumps(
                            {
                                "benchmark_phase": kind,
                                "repetition": repetition,
                                "passed": result["passed"],
                            }
                        ),
                        flush=True,
                    )
                    if not result["passed"]:
                        raise BenchmarkFailure("fault_acceptance_failed")
            report["status"] = "passed"
    except (BenchmarkFailure, BrowserIsolationUnavailable, EvidenceError) as exc:
        report.update(status="failed", error_code=exc.code)
        if isinstance(exc, BrowserIsolationUnavailable):
            report["reason"] = exc.reason
    except TimeoutError:
        report.update(status="failed", error_code="benchmark_deadline_exceeded")
    except asyncio.CancelledError:
        report.update(status="interrupted", error_code="benchmark_interrupted")
        raise
    except Exception as exc:
        # Preserve a failed report for unexpected controller defects as well as
        # environmental errors, without publishing exception text or private paths.
        report.update(
            status="failed", error_code="benchmark_execution_failed", error_type=type(exc).__name__
        )
    finally:
        report["finished_at"] = datetime.now(UTC).isoformat()
        _save(output, report)
    return report
