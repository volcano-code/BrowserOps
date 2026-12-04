"""Independently verify and export bounded synthetic benchmark evidence.

A queue status is not an acceptance proof. Successful samples must agree across
queue, worker, runtime, journal, isolation and a fresh host-database grade. The
export preserves original journal bytes and hash chains; synthetic temporary
paths inside them are provenance, not paths to the copied evidence files.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import sqlite3
import stat
from pathlib import Path
from typing import Any

from browserops_agent.completion import completion_error
from browserops_agent.contracts import (
    AgentAnswer,
    AgentDecision,
    AgentTask,
    FindCustomers,
    FindTickets,
    Finish,
    GetCustomer,
    ToolAction,
)
from browserops_agent.grader import DatabaseSnapshot, DemoReadOnlyGrader
from browserops_agent.trace import canonical_json

_JSON_LIMIT = 2_000_000
_PNG_LIMIT = 10_000_000
_TOTAL_LIMIT = 50_000_000
_FIXED_FILES = frozenset(
    {
        "run.json",
        "events.jsonl",
        "isolation-report.json",
        "worker-result.json",
        "browser-evidence.json",
        "blocked-requests.json",
    }
)
_SCREENSHOT = re.compile(r"step-[0-9]{3}\.png")
_CAPABILITY = re.compile(rb"bow_[A-Za-z0-9_-]{43}")
_NAMESPACES = frozenset({"user", "pid", "net", "ipc", "uts", "mnt"})
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


class EvidenceError(ValueError):
    """Stable failure code; never expose artifact text, paths or credentials."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def _directory(path: Path, *, existing: bool) -> Path:
    try:
        absolute = Path(os.path.abspath(path))
        if any(part.is_symlink() for part in (absolute, *absolute.parents)):
            raise EvidenceError("benchmark_evidence_path_invalid")
        resolved = absolute.resolve(strict=existing)
        if existing and not resolved.is_dir():
            raise EvidenceError("benchmark_evidence_path_invalid")
    except (OSError, RuntimeError):
        raise EvidenceError("benchmark_evidence_path_invalid") from None
    return resolved


def _read(path: Path, limit: int) -> bytes:
    try:
        # Nonblocking avoids hanging on a substituted FIFO before fstat rejects it.
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | os.O_NONBLOCK
        descriptor = os.open(path, flags)
        with os.fdopen(descriptor, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode):
                raise EvidenceError("benchmark_evidence_path_invalid")
            if info.st_size > limit:
                raise EvidenceError("benchmark_evidence_too_large")
            data = stream.read(limit + 1)
        if len(data) > limit:
            raise EvidenceError("benchmark_evidence_too_large")
        if _CAPABILITY.search(data):
            raise EvidenceError("benchmark_evidence_credential_detected")
        return data
    except OSError:
        raise EvidenceError("benchmark_evidence_unavailable") from None


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for name, value in pairs:
        if name in result:
            raise ValueError("duplicate key")
        result[name] = value
    return result


def _reject_constant(_value: str) -> None:
    raise ValueError("non-finite JSON value")


def _json(data: bytes | str) -> Any:
    if len(data) > _JSON_LIMIT:
        raise EvidenceError("benchmark_evidence_too_large")
    try:
        return json.loads(data, object_pairs_hook=_unique, parse_constant=_reject_constant)
    except (ValueError, TypeError, UnicodeError, RecursionError):
        raise EvidenceError("benchmark_evidence_invalid") from None


def _object(path: Path) -> dict[str, Any]:
    result = _json(_read(path, _JSON_LIMIT))
    if not isinstance(result, dict):
        raise EvidenceError("benchmark_evidence_invalid")
    return result


def _journal(directory: Path) -> list[dict[str, Any]]:
    data = _read(directory / "events.jsonl", _JSON_LIMIT)
    # Check the same canonical hash chain as trace.verify_journal, using only the
    # bounded bytes already read. A second open could follow a replaced file.
    events = []
    previous = "0" * 64
    for sequence, line in enumerate(data.splitlines(), 1):
        event = _json(line)
        if not isinstance(event, dict):
            raise EvidenceError("benchmark_journal_invalid")
        digest = event.pop("sha256", None)
        expected = hashlib.sha256(canonical_json(event).encode()).hexdigest()
        if (
            digest != expected
            or type(event.get("sequence")) is not int
            or event["sequence"] != sequence
            or event.get("previous_sha256") != previous
            or not isinstance(event.get("event"), str)
            or not isinstance(event.get("timestamp"), str)
            or not isinstance(event.get("payload"), dict)
        ):
            raise EvidenceError("benchmark_journal_invalid")
        events.append({**event, "sha256": digest})
        previous = expected
    if (
        not events
        or events[0]["event"] != "run_started"
        or events[-1]["event"] != "run_finished"
        or sum(event["event"] == "run_started" for event in events) != 1
        or sum(event["event"] == "run_finished" for event in events) != 1
    ):
        raise EvidenceError("benchmark_journal_invalid")
    return events


def _check_fixture(runtime: dict[str, Any], journal: list[dict[str, Any]]) -> None:
    usages = [entry["payload"] for entry in journal if entry["event"] == "model_usage"]
    requests = [entry for entry in journal if entry["event"] == "model_requested"]
    calls = runtime.get("model_calls")
    if (
        type(calls) is not int
        or calls < 1
        or calls != len(usages)
        or calls != len(requests)
        or runtime.get("usage_complete") is not True
    ):
        raise EvidenceError("benchmark_fixture_usage_invalid")
    for value in [
        runtime,
        *(entry.get("usage", {}) for entry in usages if isinstance(entry, dict)),
    ]:
        if (
            type(value.get("input_tokens")) is not int
            or value["input_tokens"] != 0
            or type(value.get("output_tokens")) is not int
            or value["output_tokens"] != 0
            or type(value.get("cost_usd")) not in (int, float)
            or value["cost_usd"] != 0
        ):
            raise EvidenceError("benchmark_fixture_usage_invalid")
    if any(
        not isinstance(entry, dict) or entry.get("model") != "fixture-no-llm" for entry in usages
    ):
        raise EvidenceError("benchmark_fixture_usage_invalid")


def _check_screenshots(directory: Path, journal: list[dict[str, Any]]) -> int:
    screenshots = []
    for event in journal:
        payload = event.get("payload")
        if (
            event["event"] == "observation"
            and isinstance(payload, dict)
            and isinstance(payload.get("action"), dict)
            and payload["action"].get("name") == "browser.screenshot"
        ):
            result = payload.get("result", {})
            if not isinstance(result, dict) or not isinstance(result.get("artifact"), str):
                raise EvidenceError("benchmark_artifact_mismatch")
            path = Path(result["artifact"])
            if (
                not path.is_absolute()
                or path.parent != directory
                or _SCREENSHOT.fullmatch(path.name) is None
            ):
                raise EvidenceError("benchmark_artifact_mismatch")
            data = _read(path, _PNG_LIMIT)
            if not data.startswith(_PNG_MAGIC) or hashlib.sha256(data).hexdigest() != result.get(
                "sha256"
            ):
                raise EvidenceError("benchmark_artifact_mismatch")
            screenshots.append(path.name)
    if not screenshots or len(screenshots) != len(set(screenshots)):
        raise EvidenceError("benchmark_artifact_mismatch")
    return len(screenshots)


def verify_isolation(directory: Path) -> dict[str, Any]:
    """Validate a bounded host launch report, including for interrupted attempts.

    This checks the recorded kernel boundary, not task completion or current
    process liveness. Returned facts exclude report paths and arbitrary fields.
    """
    directory = _directory(directory, existing=True)
    isolation = _object(directory / "isolation-report.json")
    profile = isolation.get("profile")
    if not isinstance(profile, dict):
        raise EvidenceError("benchmark_isolation_unverified")
    namespaces = profile.get("namespace_checks")
    if (
        isolation.get("requested") != "bubblewrap"
        or isolation.get("enforced") is not True
        or isolation.get("status") != "launched"
        or isolation.get("boundary") != "chromium_process_tree"
        or isolation.get("egress") != "host_read_only_broker"
        or not isinstance(namespaces, dict)
        or set(namespaces) != _NAMESPACES
        or any(value is not True for value in namespaces.values())
        or profile.get("backend") != "bubblewrap"
        or profile.get("prepared") is not True
        or profile.get("protected_path_checks") is not True
        or profile.get("protected_paths_exposed") is not False
    ):
        raise EvidenceError("benchmark_isolation_unverified")
    return {
        "isolation_enforced": True,
        "backend": "bubblewrap",
        "status": "launched",
        "boundary": "chromium_process_tree",
        "egress": "host_read_only_broker",
        "namespace_checks": dict(namespaces),
        "profile_prepared": True,
        "protected_path_checks": True,
        "protected_paths_exposed": False,
    }


def verify_success(
    *,
    task: AgentTask,
    record: dict[str, Any],
    database_path: Path,
    baseline: DatabaseSnapshot,
    artifact_root: Path,
) -> dict[str, Any]:
    """Accept a fixture success only after independent evidence reconciliation."""
    try:
        task = AgentTask.model_validate(task.model_dump())
        if record.get("status") != "verified" or record.get("provider") != "fixture":
            raise EvidenceError("benchmark_result_mismatch")
        if record.get("error_code") is not None:
            raise EvidenceError("benchmark_result_mismatch")
        attempt = record.get("attempt_count")
        run_id = record.get("id")
        if (
            type(attempt) is not int
            or not 1 <= attempt <= 10
            or not isinstance(run_id, str)
            or re.fullmatch(r"[A-Za-z0-9_-]{1,100}", run_id) is None
        ):
            raise EvidenceError("benchmark_evidence_path_invalid")
        root = _directory(artifact_root, existing=True)
        directory = _directory(Path(record["artifact_dir"]), existing=True)
        if directory != root / run_id / f"attempt-{attempt:03d}":
            raise EvidenceError("benchmark_evidence_path_invalid")
        if AgentTask.model_validate_json(record["task_json"]) != task:
            raise EvidenceError("benchmark_task_mismatch")
        runtime = _object(directory / "run.json")
        outcome = _object(directory / "worker-result.json")
        queued = _json(record["result_json"])
        if queued != runtime or outcome != {"result": runtime}:
            raise EvidenceError("benchmark_result_mismatch")
        if runtime.get("status") != "verified" or runtime.get("error_code") is not None:
            raise EvidenceError("benchmark_result_mismatch")
        if runtime.get("task_id") != task.task_id:
            raise EvidenceError("benchmark_task_mismatch")
        elapsed = runtime.get("elapsed_seconds")
        if (
            not isinstance(elapsed, (int, float))
            or isinstance(elapsed, bool)
            or not math.isfinite(elapsed)
            or elapsed < 0
        ):
            raise EvidenceError("benchmark_evidence_invalid")

        isolation = verify_isolation(directory)

        journal = _journal(directory)
        started, finished = journal[0]["payload"], journal[-1]["payload"]
        if (
            not isinstance(started, dict)
            or started.get("task") != task.model_dump(mode="json")
            or started.get("verification_enabled") is not True
        ):
            raise EvidenceError("benchmark_task_mismatch")
        if (
            not isinstance(finished, dict)
            or finished.get("status") != "verified"
            or finished.get("error_code") is not None
            or journal[-1]["sha256"] != runtime.get("trace_sha256")
        ):
            raise EvidenceError("benchmark_journal_invalid")
        _check_fixture(runtime, journal)
        answer = AgentAnswer.model_validate(runtime["answer"])
        observations = [entry["payload"] for entry in journal if entry["event"] == "observation"]
        reads: list[tuple[ToolAction, dict[str, object]]] = []
        for observation in observations:
            action = AgentDecision.model_validate({"action": observation["action"]}).action
            if isinstance(action, (FindCustomers, GetCustomer, FindTickets)):
                reads.append((action, observation["result"]))
        if completion_error(task.goal, answer, reads) is not None:
            raise EvidenceError("benchmark_result_not_grounded")
        if type(runtime.get("tools_executed")) is not int or runtime["tools_executed"] != len(
            observations
        ):
            raise EvidenceError("benchmark_journal_invalid")
        decisions = [entry["payload"] for entry in journal if entry["event"] == "decision"]
        final_decision = AgentDecision.model_validate(decisions[-1]).action
        if not isinstance(final_decision, Finish) or final_decision.answer != answer:
            raise EvidenceError("benchmark_result_mismatch")
        verifications = [entry["payload"] for entry in journal if entry["event"] == "verification"]
        if len(verifications) != 1 or verifications[0] != runtime.get("grade"):
            raise EvidenceError("benchmark_grading_failed")
        grader = DemoReadOnlyGrader(database_path)
        if baseline.source != str(grader.database_path) or baseline.as_of != grader.as_of:
            raise EvidenceError("benchmark_grading_failed")
        grade = grader.grade(
            task.goal,
            [row.model_dump(mode="json") for row in answer.rows],
            before=baseline,
            answer_as_of=answer.as_of,
        )
        grade_json = json.loads(json.dumps(grade.to_dict()))
        if not grade.passed or runtime.get("grade") != grade_json:
            raise EvidenceError("benchmark_grading_failed")
        screenshots = _check_screenshots(directory, journal)
        return {
            "result_verified": True,
            "task_id": task.task_id,
            "attempt_count": attempt,
            "attempt_relative_path": directory.relative_to(root).as_posix(),
            "business_sha256": baseline.sha256,
            "trace_sha256": runtime["trace_sha256"],
            "journal_events": len(journal),
            "screenshots_verified": screenshots,
            "isolation_enforced": isolation["isolation_enforced"],
            "namespace_checks": isolation["namespace_checks"],
            "fixture_only": True,
            "grade": grade_json,
        }
    except EvidenceError:
        raise
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError, IndexError, AttributeError):
        raise EvidenceError("benchmark_evidence_invalid") from None


def export_attempt(directory: Path, destination: Path) -> list[dict[str, Any]]:
    """Copy only bounded regular evidence files, unchanged, into a new directory.

    A partial crashed attempt may have incomplete/missing JSON reports. Export is
    separate from successful-result verification, and never upgrades such a sample
    to verified. SQLite/control data and arbitrary additional files are excluded.
    """
    source = _directory(directory, existing=True)
    target = _directory(destination, existing=False)
    if target.is_relative_to(source) or source.is_relative_to(target):
        raise EvidenceError("benchmark_evidence_path_invalid")
    if target.exists():
        raise EvidenceError("benchmark_export_exists")
    created = False
    total = 0
    manifest: list[dict[str, Any]] = []
    try:
        selected = sorted(
            path
            for path in source.iterdir()
            if path.name in _FIXED_FILES or _SCREENSHOT.fullmatch(path.name)
        )
        if len(selected) > 64:
            raise EvidenceError("benchmark_evidence_too_large")
        target.mkdir(parents=True, mode=0o700, exist_ok=False)
        created = True
        for path in selected:
            limit = _PNG_LIMIT if path.suffix == ".png" else _JSON_LIMIT
            data = _read(path, limit)
            total += len(data)
            if total > _TOTAL_LIMIT:
                raise EvidenceError("benchmark_evidence_too_large")
            if path.suffix == ".png" and not data.startswith(_PNG_MAGIC):
                raise EvidenceError("benchmark_artifact_mismatch")
            output = target / path.name
            with output.open("xb") as stream:
                stream.write(data)
            output.chmod(0o600)
            manifest.append(
                {
                    "file": path.name,
                    "sha256": hashlib.sha256(data).hexdigest(),
                    "size": len(data),
                }
            )
        return manifest
    except BaseException as error:
        if created:
            shutil.rmtree(target, ignore_errors=True)
        if isinstance(error, EvidenceError):
            raise
        if isinstance(error, OSError):
            raise EvidenceError("benchmark_export_failed") from None
        raise
