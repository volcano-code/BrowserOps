"""Portable archive integrity, attempt binding and bounded source/ZIP acceptance."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
import os
import shutil
import stat
import zipfile
from collections.abc import Iterator
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import pytest

from browserops_agent.contracts import AgentTask, CustomerLookupGoal, GetCustomer, Screenshot
from browserops_agent.fixture import FixtureGateway
from browserops_agent.grader import DemoReadOnlyGrader
from browserops_agent.runtime import ReadOnlyAgent
from browserops_agent.tools import ReadOnlyToolRegistry
from browserops_agent.trace import RunJournal
from browserops_core import evidence
from browserops_core.evidence import (
    MAX_FILE_BYTES,
    EvidenceArchive,
    EvidenceError,
    build_evidence_archive,
    verify_evidence_archive,
)
from browserops_demo.store import DemoStore

_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jmGQAAAAASUVORK5CYII="
)


def _bytes(value: object) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode() + b"\n"


def _members(archive: EvidenceArchive | bytes) -> dict[str, bytes]:
    data = archive.content if isinstance(archive, EvidenceArchive) else archive
    with zipfile.ZipFile(io.BytesIO(data)) as source:
        return {name: source.read(name) for name in source.namelist()}


def _zip(
    members: dict[str, bytes], *, rebuild_inventory: bool = True,
    compression: int = zipfile.ZIP_STORED,
) -> bytes:
    members = dict(members)
    if rebuild_inventory:
        manifest = json.loads(members["manifest.json"])
        manifest["files"] = [
            {"path": name, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
            for name, data in sorted(members.items()) if name != "manifest.json"
        ]
        members["manifest.json"] = _bytes(manifest)
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as output:
        for name in ["manifest.json", *sorted(set(members) - {"manifest.json"})]:
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = (stat.S_IFREG | 0o600) << 16
            info.compress_type = compression
            output.writestr(info, members[name])
    return stream.getvalue()


class _Tools:
    blocked_requests: list[dict[str, str]] = []

    def __init__(self, store: DemoStore, directory: Path) -> None:
        self.store = store
        self.directory = directory
        self.session = self
        self.records: list[dict[str, Any]] = []

    def evidence_json(self) -> str:
        return json.dumps(self.records)

    async def execute(self, action: object) -> dict[str, object]:
        if isinstance(action, GetCustomer):
            row = self.store.get_customer(action.customer_id)
            assert row is not None
            return {"rows": [row], "as_of": None}
        assert isinstance(action, Screenshot)
        path = self.directory / "step-002.png"
        path.write_bytes(_PNG)
        digest = hashlib.sha256(_PNG).hexdigest()
        self.records.append({
            "action_type": "screenshot", "timestamp": "2026-12-07T00:00:00Z",
            "page_url": "http://localhost:3100/crm/customers/CUST-0005",
            "result_summary": str(path), "result_sha256": digest,
        })
        return {"artifact": str(path), "sha256": digest}


@dataclass
class _Capture:
    root: Path
    directory: Path
    run: dict[str, Any]

    def build(self) -> EvidenceArchive:
        return build_evidence_archive(
            directory=self.directory, artifact_root=self.root, run=self.run,
            workspace_id="workspace-a", data_binding="binding-a",
        )


@pytest.fixture
def diagnostic(tmp_path: Path) -> _Capture:
    root = tmp_path / "artifacts"
    directory = root / "RUN-CAPTURE" / "attempt-001"
    directory.mkdir(parents=True)
    task = AgentTask(
        task_id="EVIDENCE-TEST", instruction="Read CUST-0005.",
        goal=CustomerLookupGoal(customer_id="CUST-0005"),
    )
    return _Capture(root, directory, {
        "id": "RUN-CAPTURE", "task_id": task.task_id, "task_json": task.model_dump_json(),
        "provider": "fixture", "status": "failed", "error_code": "worker_execution_failed",
        "attempt_count": 1, "artifact_dir": str(directory), "result_json": None,
        "workspace_id": "workspace-a", "lease_token": "internal-do-not-export",
        "worker_id": "internal-worker", "submitted_by": "internal-user",
    })


@pytest.fixture
def completed(diagnostic: _Capture, tmp_path: Path) -> Iterator[_Capture]:
    store = DemoStore(tmp_path / "business.sqlite3")
    try:
        task = AgentTask.model_validate_json(diagnostic.run["task_json"])
        result = asyncio.run(ReadOnlyAgent(FixtureGateway()).run(
            task, cast(ReadOnlyToolRegistry, _Tools(store, diagnostic.directory)),
            artifact_dir=diagnostic.directory, grader=DemoReadOnlyGrader(store.db_path),
        ))
        assert result.status == "verified"
        diagnostic.run.update({
            "result_json": json.dumps(result.to_dict()), "status": "verified", "error_code": None,
        })
        (diagnostic.directory / "worker-result.json").write_bytes(
            _bytes({"result": result.to_dict()}),
        )
        (diagnostic.directory / "isolation-report.json").write_bytes(_bytes({
            "requested": "none", "enforced": False,
        }))
        yield diagnostic
    finally:
        store.close()


def test_real_runtime_archive_is_deterministic_portable_and_preserves_bytes(
    completed: _Capture,
) -> None:
    archive = completed.build()
    assert archive == completed.build()
    manifest = verify_evidence_archive(archive.content, archive.sha256)
    assert manifest == archive.manifest
    assert manifest["evidence_kind"] == "completed"
    assert manifest["journal_integrity"] == "complete"
    assert manifest["journal_events"] > 5
    assert manifest["business_reverified"] is False
    assert manifest["task_sha256"] == hashlib.sha256(
        completed.run["task_json"].encode(),
    ).hexdigest()
    assert manifest["result_sha256"] == hashlib.sha256(
        completed.run["result_json"].encode(),
    ).hexdigest()
    files = _members(archive)
    assert files["files/events.jsonl"] == (completed.directory / "events.jsonl").read_bytes()
    assert files["files/step-002.png"] == _PNG
    assert b"internal-do-not-export" not in archive.content
    assert b"internal-worker" not in archive.content
    assert b"internal-user" not in archive.content
    shutil.rmtree(completed.root)
    assert verify_evidence_archive(archive.content, archive.sha256) == manifest


@pytest.mark.parametrize("status", ["failed", "cancelled"])
def test_empty_terminal_attempt_is_explicit_diagnostic(diagnostic: _Capture, status: str) -> None:
    diagnostic.run["status"] = status
    archive = diagnostic.build()
    assert archive.manifest["evidence_kind"] == "diagnostic"
    assert archive.manifest["journal_integrity"] == "absent"
    assert archive.manifest["journal_events"] == 0
    assert set(_members(archive)) == {"manifest.json", "queue.json"}
    assert verify_evidence_archive(archive.content) == archive.manifest


def test_failed_worker_error_is_preserved_without_false_completion(diagnostic: _Capture) -> None:
    error = _bytes({"error_code": "worker_execution_failed"})
    (diagnostic.directory / "worker-result.json").write_bytes(error)
    archive = diagnostic.build()
    assert _members(archive)["files/worker-result.json"] == error
    assert archive.manifest["evidence_kind"] == "diagnostic"


@pytest.mark.parametrize("tail", [b"", b'{"sequence":2,"payload":'])
def test_interrupted_journal_keeps_valid_prefix_and_torn_tail(
    diagnostic: _Capture, tail: bytes,
) -> None:
    journal = RunJournal(diagnostic.directory)
    journal.append("run_started", {"task": json.loads(diagnostic.run["task_json"])})
    with journal.path.open("ab") as stream:
        stream.write(tail)
    original = journal.path.read_bytes()
    archive = diagnostic.build()
    assert archive.manifest["journal_integrity"] == "partial"
    assert archive.manifest["journal_events"] == 1
    assert archive.manifest["journal_tail_bytes"] == len(tail)
    assert _members(archive)["files/events.jsonl"] == original
    assert verify_evidence_archive(archive.content) == archive.manifest


def test_unknown_files_are_omitted_without_opening_them(
    diagnostic: _Capture, tmp_path: Path,
) -> None:
    (diagnostic.directory / "private.sqlite3").write_bytes(b"private database")
    (diagnostic.directory / "unexpected.txt").symlink_to(tmp_path / "not-present")
    (diagnostic.directory / "private-directory").mkdir()
    archive = diagnostic.build()
    assert set(_members(archive)) == {"manifest.json", "queue.json"}


@pytest.mark.parametrize("field,value", [
    ("status", "running"), ("status", "queued"), ("attempt_count", 0), ("attempt_count", True),
    ("attempt_count", 11), ("workspace_id", "workspace-b"), ("id", "../escape"),
    ("task_id", "OTHER"), ("provider", "unknown"), ("result_json", "null"),
])
def test_rejects_unbound_or_invalid_queue_metadata(
    diagnostic: _Capture, field: str, value: object,
) -> None:
    diagnostic.run[field] = value
    with pytest.raises(EvidenceError):
        diagnostic.build()


@pytest.mark.parametrize("kind", ["file", "ancestor", "root", "fifo", "directory", "hardlink"])
def test_rejects_nonregular_sources_and_link_components(
    diagnostic: _Capture, tmp_path: Path, kind: str,
) -> None:
    target = diagnostic.directory / "worker-result.json"
    outside = tmp_path / "outside.json"
    outside.write_bytes(_bytes({"error_code": "worker_execution_failed"}))
    if kind == "file":
        target.symlink_to(outside)
    elif kind == "ancestor":
        replacement = diagnostic.root / "moved-run"
        diagnostic.directory.parent.rename(replacement)
        diagnostic.directory.parent.symlink_to(replacement, target_is_directory=True)
    elif kind == "root":
        replacement = tmp_path / "moved-root"
        diagnostic.root.rename(replacement)
        diagnostic.root.symlink_to(replacement, target_is_directory=True)
    elif kind == "fifo":
        os.mkfifo(target)
    elif kind == "directory":
        target.mkdir()
    else:
        os.link(outside, target)
    with pytest.raises(EvidenceError):
        diagnostic.build()


@pytest.mark.parametrize("kind", [
    "recorded-other", "outside-root", "wrong-attempt", "parent-traversal",
])
def test_source_must_be_exact_registered_attempt(diagnostic: _Capture, kind: str) -> None:
    if kind == "recorded-other":
        diagnostic.run["artifact_dir"] += "other"
    elif kind == "outside-root":
        diagnostic.root = diagnostic.root.parent
    elif kind == "wrong-attempt":
        diagnostic.run["attempt_count"] = 2
    else:
        diagnostic.directory = diagnostic.directory / ".." / "attempt-001"
    with pytest.raises(EvidenceError):
        diagnostic.build()


@pytest.mark.parametrize("payload", [
    b'{"service_token":"bow_' + b"x" * 43 + b'"}',
    b'{"note":"bos_' + b"x" * 43 + b'"}',
    b'{"note":"\\u0062ow_' + b"x" * 43 + b'"}',
    b'{"note":"Authorization: Bearer provider-token"}',
    b'{"Authorization":"Basic dXNlcjpwYXNz"}',
    b'{"api_key":"provider-key"}', b'{"csrf_token":"secret"}',
    b'{"Cookie":"session=secret"}',
], ids=["service-token", "session-token", "escaped-token", "bearer-header",
        "basic-header", "api-key", "csrf-token", "cookie"])
def test_known_credentials_and_credential_fields_are_never_exported(
    diagnostic: _Capture, payload: bytes,
) -> None:
    (diagnostic.directory / "worker-result.json").write_bytes(payload)
    with pytest.raises(EvidenceError, match="^evidence_credential_detected$"):
        diagnostic.build()


def test_torn_tail_cannot_hide_unicode_escaped_bearer(diagnostic: _Capture) -> None:
    (diagnostic.directory / "events.jsonl").write_bytes(b'{"note":"\\u0062ow_' + b"x" * 43)
    with pytest.raises(EvidenceError, match="^evidence_credential_detected$"):
        diagnostic.build()


def test_instruction_is_scanned_after_json_decoding(diagnostic: _Capture) -> None:
    task = json.loads(diagnostic.run["task_json"])
    task["instruction"] = "bos_" + "x" * 43
    diagnostic.run["task_json"] = json.dumps(task).replace("bos_", "\\u0062os_")
    with pytest.raises(EvidenceError, match="^evidence_credential_detected$"):
        diagnostic.build()


@pytest.mark.parametrize("file", [
    "run.json", "worker-result.json", "events.jsonl", "browser-evidence.json",
    "blocked-requests.json", "step-002.png",
])
def test_success_requires_original_consistent_evidence(completed: _Capture, file: str) -> None:
    (completed.directory / file).unlink()
    with pytest.raises(EvidenceError):
        completed.build()


@pytest.mark.parametrize("surface", ["queue", "worker", "runtime"])
def test_cross_record_result_mismatch_is_rejected(completed: _Capture, surface: str) -> None:
    result = json.loads(completed.run["result_json"])
    result["elapsed_seconds"] += 1
    if surface == "queue":
        completed.run["result_json"] = json.dumps(result)
    else:
        target = "worker-result.json" if surface == "worker" else "run.json"
        (completed.directory / target).write_bytes(_bytes(
            {"result": result} if surface == "worker" else result,
        ))
    with pytest.raises(EvidenceError, match="^evidence_result_mismatch$"):
        completed.build()


def test_changed_screenshot_is_rejected_even_with_recomputed_archive_inventory(
    completed: _Capture,
) -> None:
    members = _members(completed.build())
    members["files/step-002.png"] += b"modified"
    with pytest.raises(EvidenceError, match="^evidence_artifact_mismatch$"):
        verify_evidence_archive(_zip(members))


def test_changed_journal_is_rejected_even_with_recomputed_archive_inventory(
    completed: _Capture,
) -> None:
    members = _members(completed.build())
    members["files/events.jsonl"] = members["files/events.jsonl"].replace(
        b'"event":"run_started"', b'"event":"run_replaced"', 1,
    )
    with pytest.raises(EvidenceError, match="^evidence_journal_invalid$"):
        verify_evidence_archive(_zip(members))


@pytest.mark.parametrize("change", ["status", "task", "attempt", "false-regrade", "false-complete"])
def test_manifest_claims_are_recomputed_from_archive_contents(
    diagnostic: _Capture, change: str,
) -> None:
    members = _members(diagnostic.build())
    manifest = json.loads(members["manifest.json"])
    key, value = {
        "status": ("terminal_status", "verified"), "task": ("task_sha256", "0" * 64),
        "attempt": ("attempt_count", True), "false-regrade": ("business_reverified", True),
        "false-complete": ("journal_integrity", "complete"),
    }[change]
    manifest[key] = value
    members["manifest.json"] = _bytes(manifest)
    with pytest.raises(EvidenceError):
        verify_evidence_archive(_zip(members))


@pytest.mark.parametrize("name", [
    "../escape", "/absolute", "files/../../escape", "files\\worker-result.json",
    "files/private.sqlite3", "files/nested/run.json", "files/step-01.png",
])
def test_untrusted_zip_member_names_are_rejected(diagnostic: _Capture, name: str) -> None:
    members = _members(diagnostic.build())
    members[name] = b"never extracted"
    with pytest.raises(EvidenceError):
        verify_evidence_archive(_zip(members))


@pytest.mark.parametrize("mutation", [
    "duplicate", "symlink", "compressed", "extra", "prefix", "suffix",
])
def test_noncanonical_or_dangerous_zip_containers_are_rejected(
    diagnostic: _Capture, mutation: str,
) -> None:
    archive = diagnostic.build()
    data = archive.content
    if mutation in {"duplicate", "symlink", "extra"}:
        buffer = io.BytesIO(data)
        with zipfile.ZipFile(buffer, "a") as output:
            info = zipfile.ZipInfo("queue.json" if mutation == "duplicate" else "files/run.json")
            info.create_system = 3
            info.external_attr = (stat.S_IFLNK | 0o600) << 16
            if mutation == "extra":
                info.external_attr = (stat.S_IFREG | 0o600) << 16
                info.extra = b"\x01\x00\x00\x00"
            with pytest.warns(UserWarning) if mutation == "duplicate" else nullcontext():
                output.writestr(info, b"outside-file")
        data = buffer.getvalue()
    elif mutation == "compressed":
        data = _zip(_members(archive), compression=zipfile.ZIP_DEFLATED)
    elif mutation == "prefix":
        data = b"prefix" + data
    else:
        data += b"suffix"
    with pytest.raises(EvidenceError):
        verify_evidence_archive(data)


def test_expected_digest_is_a_separate_trust_input(diagnostic: _Capture) -> None:
    archive = diagnostic.build()
    with pytest.raises(EvidenceError, match="^evidence_digest_mismatch$"):
        verify_evidence_archive(archive.content, "0" * 64)


def test_member_crc_or_inventory_mismatch_is_rejected(diagnostic: _Capture) -> None:
    archive = diagnostic.build()
    data = archive.content.replace(b"Read CUST-0005.", b"Read CUST-0006.", 1)
    with pytest.raises(EvidenceError):
        verify_evidence_archive(data)


@pytest.mark.parametrize("content", [b'{"a":1,"a":2}', b'{"a":NaN}', b'{"a":Infinity}', b'[]'])
def test_malformed_report_json_is_rejected(diagnostic: _Capture, content: bytes) -> None:
    (diagnostic.directory / "worker-result.json").write_bytes(content)
    with pytest.raises(EvidenceError):
        diagnostic.build()


def test_sparse_oversized_source_is_rejected_before_read(diagnostic: _Capture) -> None:
    with (diagnostic.directory / "worker-result.json").open("wb") as stream:
        stream.truncate(MAX_FILE_BYTES + 1)
    with pytest.raises(EvidenceError, match="^evidence_too_large$"):
        diagnostic.build()


def test_archive_has_total_budget(diagnostic: _Capture, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(evidence, "MAX_ARCHIVE_BYTES", 100)
    with pytest.raises(EvidenceError, match="^evidence_too_large$"):
        diagnostic.build()


def test_member_count_is_bounded(diagnostic: _Capture, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(evidence, "MAX_FILES", 3)
    (diagnostic.directory / "worker-result.json").write_bytes(b"{}")
    (diagnostic.directory / "isolation-report.json").write_bytes(b"{}")
    with pytest.raises(EvidenceError, match="^evidence_too_large$"):
        diagnostic.build()


def test_ordinary_archive_does_not_import_page_files(completed: _Capture) -> None:
    original = completed.build()
    (completed.directory / "customers-01.png").write_bytes(_PNG)
    (completed.directory / "page-choices.json").write_text("[]")
    assert completed.build() == original


def test_selector_archive_reassembles_answer_from_observations(
    diagnostic: _Capture, tmp_path: Path,
) -> None:
    """A synthetic portable-format test. Kernel enforcement is tested separately."""
    from browserops_agent.selection import FixedSelector
    from browserops_agent.vault_replay import vault_replay

    directory = diagnostic.directory
    store = DemoStore(tmp_path / "selected.db")
    task = AgentTask.model_validate_json(diagnostic.run["task_json"])
    try:
        result = asyncio.run(ReadOnlyAgent(FixedSelector(), decision_mode="select").run(
            task, _Tools(store, directory), artifact_dir=directory,
            grader=DemoReadOnlyGrader(store.db_path),
        )).to_dict()
    finally:
        store.close()
    assert result["status"] == "verified"
    name = "customers-01.png"
    index = _bytes([dict(view="customers", page=1, image=name, ids=["CUST-0005"])])
    result["web"] = dict(
        pages=1, index_sha256=hashlib.sha256(index).hexdigest(), checked_sources=1,
        images={name: hashlib.sha256(_PNG).hexdigest()}, grounding={},
    )
    (directory / name).write_bytes(_PNG)
    (directory / "browser-evidence.json").write_bytes(index)
    (directory / "isolation-report.json").write_bytes(_bytes({"enforced": True}))
    diagnostic.run.update(read_path="pages", status="verified", error_code=None)

    def commit_fixture():
        diagnostic.run["result_json"] = json.dumps(result)
        (directory / "run.json").write_bytes(_bytes(result))
        (directory / "worker-result.json").write_bytes(_bytes({"result": result}))

    commit_fixture()
    archive = diagnostic.build()
    assert b"CUST-0005" in vault_replay(archive.content, archive.sha256, diagnostic.run["id"])
    result["answer"]["rows"] = []
    commit_fixture()
    with pytest.raises(EvidenceError, match="evidence_result_mismatch"):
        diagnostic.build()
