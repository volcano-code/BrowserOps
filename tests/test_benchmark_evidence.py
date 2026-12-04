"""Benchmark acceptance rejects status-only claims and exports bounded raw proof."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import sqlite3
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import pytest

from browserops_agent.benchmarks.evidence import (
    EvidenceError,
    export_attempt,
    verify_isolation,
    verify_success,
)
from browserops_agent.contracts import (
    AgentTask,
    CustomerLookupGoal,
    GetCustomer,
    Screenshot,
    ToolAction,
)
from browserops_agent.fixture import FixtureGateway
from browserops_agent.grader import DatabaseSnapshot, DemoReadOnlyGrader
from browserops_agent.runtime import ReadOnlyAgent
from browserops_agent.tools import ReadOnlyToolRegistry
from browserops_agent.trace import canonical_json, verify_journal
from browserops_demo.store import DemoStore

_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jmGQAAAAASUVORK5CYII="
)


class _Session:
    blocked_requests: list[dict[str, str]] = []

    def evidence_json(self) -> str:
        return "[]"


class _Tools:
    def __init__(self, store: DemoStore, directory: Path) -> None:
        self.store = store
        self.directory = directory
        self.session = _Session()

    async def execute(self, action: ToolAction) -> dict[str, object]:
        if isinstance(action, GetCustomer):
            row = self.store.get_customer(action.customer_id)
            assert row is not None
            return {"rows": [row], "as_of": None}
        assert isinstance(action, Screenshot)
        path = self.directory / "step-002.png"
        path.write_bytes(_PNG)
        return {"artifact": str(path), "sha256": hashlib.sha256(_PNG).hexdigest()}


@dataclass
class _Proof:
    task: AgentTask
    record: dict[str, Any]
    database_path: Path
    baseline: DatabaseSnapshot
    artifact_root: Path
    directory: Path

    def verify(self) -> dict[str, Any]:
        return verify_success(
            task=self.task,
            record=self.record,
            database_path=self.database_path,
            baseline=self.baseline,
            artifact_root=self.artifact_root,
        )

    def runtime(self) -> dict[str, Any]:
        return json.loads((self.directory / "run.json").read_text())

    def save_result(self, result: dict[str, Any]) -> None:
        (self.directory / "run.json").write_text(json.dumps(result))
        (self.directory / "worker-result.json").write_text(json.dumps({"result": result}))
        self.record["result_json"] = json.dumps(result)

    def rewrite_journal(self, mutate: Callable[[dict[str, Any]], None]) -> str:
        """Simulate an attacker able to rewrite all evidence and recompute hashes."""
        path = self.directory / "events.jsonl"
        events = [json.loads(line) for line in path.read_text().splitlines()]
        previous = "0" * 64
        lines = []
        for event in events:
            mutate(event)
            event.pop("sha256")
            event["previous_sha256"] = previous
            previous = hashlib.sha256(canonical_json(event).encode()).hexdigest()
            lines.append(canonical_json({**event, "sha256": previous}))
        path.write_text("\n".join(lines) + "\n")
        return previous


@pytest.fixture
def proof(tmp_path: Path) -> Iterator[_Proof]:
    database = tmp_path / "business.sqlite3"
    store = DemoStore(database)
    try:
        grader = DemoReadOnlyGrader(database)
        baseline = grader.capture()
        task = AgentTask(
            task_id="BENCH-PROOF",
            instruction="Read the complete record for CUST-0005.",
            goal=CustomerLookupGoal(customer_id="CUST-0005"),
        )
        root = tmp_path / "source"
        directory = root / "RUN-PROOF" / "attempt-001"
        directory.mkdir(parents=True)
        result = asyncio.run(
            ReadOnlyAgent(FixtureGateway()).run(
                task,
                cast(ReadOnlyToolRegistry, _Tools(store, directory)),
                artifact_dir=directory,
                grader=grader,
            )
        )
        assert result.status == "verified"
        record = {
            "id": "RUN-PROOF",
            "task_json": task.model_dump_json(),
            "provider": "fixture",
            "status": "verified",
            "error_code": None,
            "attempt_count": 1,
            "artifact_dir": str(directory),
            "result_json": json.dumps(result.to_dict()),
        }
        (directory / "worker-result.json").write_text(json.dumps({"result": result.to_dict()}))
        (directory / "isolation-report.json").write_text(
            json.dumps(
                {
                    "requested": "bubblewrap",
                    "enforced": True,
                    "status": "launched",
                    "boundary": "chromium_process_tree",
                    "egress": "host_read_only_broker",
                    "profile": {
                        "backend": "bubblewrap",
                        "prepared": True,
                        "namespace_checks": dict.fromkeys(
                            ["user", "pid", "net", "ipc", "uts", "mnt"], True
                        ),
                        "protected_path_checks": True,
                        "protected_paths_exposed": False,
                    },
                }
            )
        )
        yield _Proof(task, record, database, baseline, root, directory)
    finally:
        store.close()


def test_accepts_runtime_generated_consistent_fixture_evidence(proof: _Proof) -> None:
    accepted = proof.verify()
    assert accepted["result_verified"] is True
    assert accepted["fixture_only"] is True
    assert accepted["screenshots_verified"] == 1
    assert accepted["business_sha256"] == proof.baseline.sha256
    assert accepted["grade"]["passed"] is True
    assert accepted["attempt_relative_path"] == "RUN-PROOF/attempt-001"
    assert str(proof.artifact_root.parent) not in json.dumps(accepted)


@pytest.mark.parametrize("file", ["run.json", "worker-result.json"])
def test_rejects_a_queue_status_without_required_evidence(proof: _Proof, file: str) -> None:
    (proof.directory / file).unlink()
    with pytest.raises(EvidenceError, match="^benchmark_evidence_unavailable$"):
        proof.verify()


@pytest.mark.parametrize("surface", ["queue", "worker", "runtime"])
def test_requires_complete_result_agreement(proof: _Proof, surface: str) -> None:
    result = proof.runtime()
    result["elapsed_seconds"] += 1
    if surface == "queue":
        proof.record["result_json"] = json.dumps(result)
    elif surface == "worker":
        (proof.directory / "worker-result.json").write_text(json.dumps({"result": result}))
    else:
        (proof.directory / "run.json").write_text(json.dumps(result))
    with pytest.raises(EvidenceError, match="^benchmark_result_mismatch$"):
        proof.verify()


def test_task_binding_rejects_reused_success(proof: _Proof) -> None:
    proof.task = proof.task.model_copy(update={"task_id": "OTHER-TASK"})
    with pytest.raises(EvidenceError, match="^benchmark_task_mismatch$"):
        proof.verify()


@pytest.mark.parametrize("weakening", ["enforced", "namespace", "protected", "prepared_only"])
def test_requires_enforced_namespace_and_protected_path_checks(
    proof: _Proof, weakening: str
) -> None:
    path = proof.directory / "isolation-report.json"
    report = json.loads(path.read_text())
    if weakening == "enforced":
        report["enforced"] = False
    elif weakening == "namespace":
        report["profile"]["namespace_checks"].pop("net")
    elif weakening == "protected":
        report["profile"]["protected_paths_exposed"] = True
    else:
        report["status"] = "prepared"
    path.write_text(json.dumps(report))
    with pytest.raises(EvidenceError, match="^benchmark_isolation_unverified$"):
        verify_isolation(proof.directory)
    with pytest.raises(EvidenceError, match="^benchmark_isolation_unverified$"):
        proof.verify()


def test_isolation_helper_accepts_launch_proof_without_claiming_task_success(
    proof: _Proof, tmp_path: Path
) -> None:
    directory = tmp_path / "interrupted-attempt"
    directory.mkdir()
    report = json.loads((proof.directory / "isolation-report.json").read_text())
    report["arbitrary_path"] = str(tmp_path / "private")
    (directory / "isolation-report.json").write_text(json.dumps(report))
    facts = verify_isolation(directory)
    assert facts["isolation_enforced"] is True
    assert facts["namespace_checks"] == dict.fromkeys(
        ["user", "pid", "net", "ipc", "uts", "mnt"], True
    )
    assert facts["protected_paths_exposed"] is False
    assert "result_verified" not in facts
    assert str(tmp_path) not in json.dumps(facts)


@pytest.mark.parametrize("profile", [None, [], "prepared", {}])
def test_isolation_helper_rejects_partial_status_only_report(
    tmp_path: Path, profile: object
) -> None:
    (tmp_path / "isolation-report.json").write_text(
        json.dumps(
            {
                "requested": "bubblewrap",
                "enforced": True,
                "status": "launched",
                "profile": profile,
            }
        )
    )
    with pytest.raises(EvidenceError, match="^benchmark_isolation_unverified$"):
        verify_isolation(tmp_path)


@pytest.mark.parametrize("invalid", ["missing", "truncated", "oversized", "symlink"])
def test_isolation_helper_bounds_and_validates_partial_artifact(
    tmp_path: Path, invalid: str
) -> None:
    path = tmp_path / "isolation-report.json"
    if invalid == "truncated":
        path.write_text('{"requested":"bubblewrap","profile":')
    elif invalid == "oversized":
        with path.open("wb") as stream:
            stream.truncate(2_000_001)
    elif invalid == "symlink":
        source = tmp_path / "untrusted.json"
        source.write_text("{}")
        path.symlink_to(source)
    with pytest.raises(EvidenceError) as captured:
        verify_isolation(tmp_path)
    assert str(captured.value) == captured.value.code
    assert str(tmp_path) not in str(captured.value)


@pytest.mark.parametrize("change", ["corrupt_hash", "missing_terminal"])
def test_requires_complete_untampered_journal(proof: _Proof, change: str) -> None:
    path = proof.directory / "events.jsonl"
    lines = path.read_text().splitlines()
    if change == "corrupt_hash":
        event = json.loads(lines[0])
        event["sha256"] = "0" * 64
        lines[0] = json.dumps(event)
    else:
        lines.pop()
    path.write_text("\n".join(lines) + "\n")
    with pytest.raises(EvidenceError, match="^benchmark_journal_invalid$"):
        proof.verify()


def test_regrades_an_internally_consistent_forged_answer(proof: _Proof) -> None:
    def forge(event: dict[str, Any]) -> None:
        payload = event["payload"]
        if event["event"] == "observation" and payload["action"]["name"] == "crm.get_customer":
            payload["result"]["rows"][0]["name"] = "Forged customer"
        if event["event"] == "decision" and payload["action"]["name"] == "finish":
            payload["action"]["answer"]["rows"][0]["name"] = "Forged customer"

    result = proof.runtime()
    result["answer"]["rows"][0]["name"] = "Forged customer"
    result["trace_sha256"] = proof.rewrite_journal(forge)
    proof.save_result(result)
    assert verify_journal(proof.directory / "events.jsonl")[-1]["sha256"] == result["trace_sha256"]
    with pytest.raises(EvidenceError, match="^benchmark_grading_failed$"):
        proof.verify()


def test_fresh_grade_rejects_changed_business_database(proof: _Proof) -> None:
    with sqlite3.connect(proof.database_path) as connection:
        connection.execute("UPDATE customers SET name = 'Changed' WHERE id = 'CUST-0008'")
    with pytest.raises(EvidenceError, match="^benchmark_grading_failed$"):
        proof.verify()


def test_baseline_from_another_identical_database_cannot_verify(proof: _Proof) -> None:
    other_path = proof.database_path.with_name("other.sqlite3")
    other = DemoStore(other_path)
    try:
        other_baseline = DemoReadOnlyGrader(other_path).capture()
        assert other_baseline.sha256 == proof.baseline.sha256
        proof.database_path = other_path
        with pytest.raises(EvidenceError, match="^benchmark_grading_failed$"):
            proof.verify()
    finally:
        other.close()


@pytest.mark.parametrize("change", ["model", "tokens", "usage_missing"])
def test_fixture_usage_must_be_complete_zero_cost_non_llm(proof: _Proof, change: str) -> None:
    def alter(event: dict[str, Any]) -> None:
        if event["event"] != "model_usage":
            return
        if change == "model":
            event["payload"]["model"] = "unreviewed-provider"
        elif change == "tokens":
            event["payload"]["usage"]["input_tokens"] = 1
        else:
            event["payload"]["usage"]["input_tokens"] = None

    result = proof.runtime()
    result["trace_sha256"] = proof.rewrite_journal(alter)
    proof.save_result(result)
    with pytest.raises(EvidenceError, match="^benchmark_fixture_usage_invalid$"):
        proof.verify()


def test_screenshot_bytes_must_match_journal_digest(proof: _Proof) -> None:
    (proof.directory / "step-002.png").write_bytes(_PNG + b"tampered")
    with pytest.raises(EvidenceError, match="^benchmark_artifact_mismatch$"):
        proof.verify()


@pytest.mark.parametrize("change", ["wrong_attempt", "outside_root", "symlink"])
def test_attempt_artifacts_must_stay_in_the_exact_owned_directory(
    proof: _Proof, change: str, tmp_path: Path
) -> None:
    if change == "wrong_attempt":
        proof.record["attempt_count"] = 2
    elif change == "outside_root":
        proof.artifact_root = tmp_path
    else:
        alias = tmp_path / "alias"
        alias.symlink_to(proof.artifact_root, target_is_directory=True)
        proof.artifact_root = alias
    with pytest.raises(EvidenceError, match="^benchmark_evidence_path_invalid$"):
        proof.verify()


def test_rejects_duplicate_json_keys_even_if_standard_parser_accepts(proof: _Proof) -> None:
    path = proof.directory / "run.json"
    text = path.read_text()
    path.write_text('{"status":"verified",' + text[1:])
    with pytest.raises(EvidenceError, match="^benchmark_evidence_invalid$"):
        proof.verify()


def test_exports_only_bounded_proof_with_original_bytes_and_replayable_hashes(
    proof: _Proof, tmp_path: Path
) -> None:
    (proof.directory / "auth.sqlite3").write_bytes(b"private control data")
    (proof.directory / "private.env").write_text("bow_" + "a" * 43)
    (proof.directory / "arbitrary.json").write_text('{"credential":"secret"}')
    destination = tmp_path / "export"
    manifest = export_attempt(proof.directory, destination)
    assert {item["file"] for item in manifest} == {
        "run.json",
        "worker-result.json",
        "isolation-report.json",
        "events.jsonl",
        "browser-evidence.json",
        "blocked-requests.json",
        "step-002.png",
    }
    for item in manifest:
        data = (destination / item["file"]).read_bytes()
        assert data == (proof.directory / item["file"]).read_bytes()
        assert item == {
            "file": item["file"],
            "size": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
        }
        assert (destination / item["file"]).stat().st_mode & 0o777 == 0o600
    assert verify_journal(destination / "events.jsonl") == verify_journal(
        proof.directory / "events.jsonl"
    )
    # Source provenance remains inside the raw hashed journal, not in its manifest.
    assert str(proof.directory) in (destination / "events.jsonl").read_text()
    assert str(proof.directory) not in json.dumps(manifest)


def test_partial_crash_artifacts_are_exportable_without_becoming_verified(tmp_path: Path) -> None:
    source = tmp_path / "attempt-001"
    source.mkdir()
    partial = b'{"sequence":1,"event":"run_started","payload":'
    (source / "events.jsonl").write_bytes(partial)
    destination = tmp_path / "export"
    manifest = export_attempt(source, destination)
    assert manifest == [
        {
            "file": "events.jsonl",
            "size": len(partial),
            "sha256": hashlib.sha256(partial).hexdigest(),
        }
    ]
    assert (destination / "events.jsonl").read_bytes() == partial
    with pytest.raises(ValueError):
        verify_journal(destination / "events.jsonl")


@pytest.mark.parametrize("unsafe", ["symlink", "fifo", "oversize", "credential", "invalid_png"])
def test_export_rejects_unsafe_files_and_removes_partial_output(
    proof: _Proof, tmp_path: Path, unsafe: str
) -> None:
    target = proof.directory / "run.json"
    target.unlink()
    if unsafe == "symlink":
        target.symlink_to(proof.directory / "worker-result.json")
    elif unsafe == "fifo":
        os.mkfifo(target)
    elif unsafe == "oversize":
        with target.open("wb") as stream:
            stream.truncate(2_000_001)
    elif unsafe == "credential":
        target.write_text('{"unexpected":"bow_' + "a" * 43 + '"}')
    else:
        target.write_text("{}")
        (proof.directory / "step-002.png").write_bytes(b"not a PNG")
    destination = tmp_path / "export"
    with pytest.raises(EvidenceError) as captured:
        export_attempt(proof.directory, destination)
    assert str(captured.value) == captured.value.code
    assert str(tmp_path) not in str(captured.value)
    assert "bow_" not in str(captured.value)
    assert not destination.exists()


def test_export_never_replaces_existing_output(proof: _Proof, tmp_path: Path) -> None:
    destination = tmp_path / "export"
    destination.mkdir()
    marker = destination / "user.txt"
    marker.write_text("existing content")
    with pytest.raises(EvidenceError, match="^benchmark_export_exists$"):
        export_attempt(proof.directory, destination)
    assert marker.read_text() == "existing content"


@pytest.mark.parametrize("direction", ["nested", "parent"])
def test_export_rejects_overlapping_directories(proof: _Proof, direction: str) -> None:
    destination = proof.directory / "export" if direction == "nested" else proof.artifact_root
    with pytest.raises(EvidenceError, match="^benchmark_evidence_path_invalid$"):
        export_attempt(proof.directory, destination)
