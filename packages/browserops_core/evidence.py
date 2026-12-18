"""Bounded, portable evidence archives for one terminal BrowserOps attempt.

This format binds unchanged execution files to a terminal queue snapshot. It
checks byte integrity and cross-file consistency; it does not re-run the business
grader, establish that a recorded kernel boundary really ran, sign the result, or
authenticate it against an administrator who can replace every byte and digest.
The caller must supply the authoritative queue row and stop the attempt before
capture. Paths in original journals are provenance, never extraction targets.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import stat
import struct
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, NoReturn

MAX_ARCHIVE_BYTES = 64 * 1024 * 1024
MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_FILES = 128  # Includes manifest.json and queue.json.
_MAX_SOURCE_ENTRIES = 4096
_MAX_JOURNAL_EVENTS = 1024
_TERMINAL = frozenset({"verified", "completed_unverified", "failed", "cancelled"})
_COMPLETED = frozenset({"verified", "completed_unverified"})
_FIXED_FILES = frozenset({
    "events.jsonl", "run.json", "worker-result.json", "isolation-report.json",
    "browser-evidence.json", "blocked-requests.json",
})
_PAGE = re.compile(r"(?:customers|tickets)-[0-9]{2}\.png\Z")
_SCREENSHOT = re.compile(r"step-[0-9]{3,5}\.png\Z")
_IDENTIFIER = re.compile(r"[A-Za-z0-9_-]{1,100}\Z")
_WORKSPACE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")
_DIGEST = re.compile(r"[a-f0-9]{64}\Z")
_SECRET = re.compile(rb"bo[sw]_[A-Za-z0-9_-]{43}")
_AUTH_HEADER = re.compile(
    rb"(?:authorization|proxy-authorization)[\s\"']*[:=][\s\"']*"
    rb"(?:bearer|basic)\s+[A-Za-z0-9_+./=-]+", re.IGNORECASE,
)
_ASCII_ESCAPE = re.compile(rb"\\u00([0-9a-fA-F]{2})")
_SECRET_KEYS = frozenset({
    "authorization", "proxyauthorization", "cookie", "setcookie", "sessiontoken",
    "servicetoken", "csrftoken", "apikey", "accesstoken", "refreshtoken", "password",
    "leasetoken",
})
_PNG = b"\x89PNG\r\n\x1a\n"
_QUEUE_FIELDS = frozenset({
    "id", "task_id", "attempt_count", "workspace_id", "status", "error_code",
    "provider", "task_json", "result_json", "task", "result",
})
_MANIFEST_FIELDS = frozenset({
    "schema_version", "format", "workspace_id", "data_binding", "run_id", "task_id",
    "attempt_count", "terminal_status", "task_sha256", "result_sha256", "evidence_kind",
    "journal_integrity", "journal_events", "journal_tail_bytes", "business_reverified",
    "files",
})


class EvidenceError(ValueError):
    """A stable failure code which contains no source text, path or credential."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class EvidenceArchive:
    content: bytes
    manifest: dict[str, Any]
    sha256: str


def _reject(code: str = "evidence_archive_invalid") -> NoReturn:
    raise EvidenceError(code)


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _canonical(value: object) -> bytes:
    try:
        return json.dumps(
            value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False,
        ).encode("utf-8")
    except (ValueError, TypeError, UnicodeError, RecursionError):
        _reject()


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            _reject()
        result[key] = value
    return result


def _invalid_constant(_constant: str) -> NoReturn:
    _reject()


def _scan_bytes(data: bytes) -> None:
    # Known bearer strings must not bypass detection by escaping ASCII characters
    # in a JSON string, including a torn final journal record.
    unescaped = _ASCII_ESCAPE.sub(lambda match: bytes([int(match[1], 16)]), data)
    if _SECRET.search(unescaped) or _AUTH_HEADER.search(unescaped):
        _reject("evidence_credential_detected")


def _scan_object(value: object, depth: int = 0) -> None:
    # Decode escaped JSON strings before scanning. This remains a narrow check
    # for known credentials/header fields, not arbitrary secret classification.
    if depth > 100:
        _reject()
    if isinstance(value, str):
        _scan_bytes(value.encode("utf-8"))
    elif isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                _reject()
            if key.lower().replace("-", "").replace("_", "") in _SECRET_KEYS:
                _reject("evidence_credential_detected")
            _scan_bytes(key.encode("utf-8"))
            _scan_object(item, depth + 1)
    elif isinstance(value, list):
        for item in value:
            _scan_object(item, depth + 1)


def _json(data: bytes | str) -> Any:
    try:
        encoded = data.encode("utf-8") if isinstance(data, str) else data
        if len(encoded) > MAX_FILE_BYTES:
            _reject("evidence_too_large")
        _scan_bytes(encoded)
        result = json.loads(
            encoded, object_pairs_hook=_unique, parse_constant=_invalid_constant,
        )
        _scan_object(result)
        return result
    except EvidenceError:
        raise
    except (ValueError, TypeError, UnicodeError, RecursionError):
        _reject()


def _same(left: object, right: object) -> bool:
    return _canonical(left) == _canonical(right)


def _safe_name(name: str) -> bool:
    return (
        name in _FIXED_FILES or _SCREENSHOT.fullmatch(name) is not None
        or _PAGE.fullmatch(name) is not None or name == "page-choices.json"
    )


def _absolute(path: Path) -> Path:
    if ".." in path.parts:
        _reject("evidence_path_invalid")
    return Path(os.path.abspath(path))


def _open_directory(path: Path) -> int:
    """Walk from / using directory descriptors, never following a component link."""
    absolute = _absolute(path)
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    descriptor = os.open(absolute.anchor, flags)
    try:
        for part in absolute.parts[1:]:
            child = os.open(part, flags, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = child
        return descriptor
    except BaseException:
        os.close(descriptor)
        raise


def _read(descriptor: int, name: str) -> bytes:
    flags = os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK
    source = os.open(name, flags, dir_fd=descriptor)
    with os.fdopen(source, "rb") as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
            _reject("evidence_path_invalid")
        if before.st_size > MAX_FILE_BYTES:
            _reject("evidence_too_large")
        data = stream.read(MAX_FILE_BYTES + 1)
        after = os.fstat(stream.fileno())
    current = os.stat(name, dir_fd=descriptor, follow_symlinks=False)
    if any(
        (item.st_dev, item.st_ino, item.st_size, item.st_mtime_ns, item.st_ctime_ns)
        != (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns)
        for item in (after, current)
    ) or len(data) != before.st_size:
        _reject("evidence_source_changed")
    if len(data) > MAX_FILE_BYTES:
        _reject("evidence_too_large")
    _scan_bytes(data)
    return data


def _capture(
    directory: Path, root: Path, run_id: str, attempt: int, *, pages: bool,
) -> dict[str, bytes]:
    absolute, root_absolute = _absolute(directory), _absolute(root)
    if absolute != root_absolute / run_id / f"attempt-{attempt:03d}":
        _reject("evidence_path_invalid")
    root_fd = _open_directory(root_absolute)
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    try:
        run_fd = os.open(run_id, flags, dir_fd=root_fd)
        try:
            directory_fd = os.open(f"attempt-{attempt:03d}", flags, dir_fd=run_fd)
            try:
                files: dict[str, bytes] = {}
                total = 0
                with os.scandir(directory_fd) as entries:
                    for count, entry in enumerate(entries, 1):
                        if count > _MAX_SOURCE_ENTRIES:
                            _reject("evidence_too_large")
                        if not _safe_name(entry.name):
                            continue
                        if not pages and (
                            _PAGE.fullmatch(entry.name) or entry.name == "page-choices.json"
                        ):
                            continue
                        if len(files) >= MAX_FILES - 2:
                            _reject("evidence_too_large")
                        data = _read(directory_fd, entry.name)
                        total += len(data)
                        if total > MAX_ARCHIVE_BYTES:
                            _reject("evidence_too_large")
                        files[f"files/{entry.name}"] = data
                return files
            finally:
                os.close(directory_fd)
        finally:
            os.close(run_fd)
    finally:
        os.close(root_fd)


def _queue(run: dict[str, Any], workspace_id: str) -> dict[str, Any]:
    if run.get("status") not in _TERMINAL:
        _reject("evidence_not_terminal")
    if (
        not isinstance(run.get("id"), str) or not _IDENTIFIER.fullmatch(run["id"])
        or not isinstance(run.get("task_id"), str) or not _IDENTIFIER.fullmatch(run["task_id"])
        or type(run.get("attempt_count")) is not int or not 1 <= run["attempt_count"] <= 10
        or run.get("workspace_id") != workspace_id
        or not isinstance(run.get("task_json"), str)
        or run.get("result_json") is not None and not isinstance(run["result_json"], str)
        or run.get("provider") not in {"fixture", "compatible"}
        or run.get("error_code") is not None and (
            not isinstance(run["error_code"], str)
            or re.fullmatch(r"[a-z0-9_]{1,100}", run["error_code"]) is None
        )
    ):
        _reject()
    task = _json(run["task_json"])
    result = _json(run["result_json"]) if run.get("result_json") is not None else None
    if not isinstance(task, dict) or task.get("task_id") != run["task_id"]:
        _reject("evidence_task_mismatch")
    if run.get("result_json") is not None and (
        not isinstance(result, dict) or result.get("task_id") != run["task_id"]
    ):
        _reject("evidence_task_mismatch")
    value = {key: run.get(key) for key in _QUEUE_FIELDS - {"task", "result"}}
    return {**value, "task": task, "result": result}


def _journal(
    data: bytes | None, *, completed: bool,
) -> tuple[list[dict[str, Any]], str, int]:
    if data is None:
        if completed:
            _reject("evidence_journal_invalid")
        return [], "absent", 0
    events: list[dict[str, Any]] = []
    previous = "0" * 64
    tail_bytes = 0
    lines = data.splitlines(keepends=True)
    if len(lines) > _MAX_JOURNAL_EVENTS:
        _reject("evidence_too_large")
    for number, line in enumerate(lines, 1):
        if not line.endswith(b"\n"):
            # Journals append whole newline-terminated records. A torn final
            # append is retained as diagnostic bytes, never accepted as an event.
            if number != len(lines) or completed:
                _reject("evidence_journal_invalid")
            tail_bytes = len(line)
            _scan_bytes(line)
            break
        try:
            event = _json(line)
        except EvidenceError as exc:
            if exc.code == "evidence_credential_detected":
                raise
            _reject("evidence_journal_invalid")
        if not isinstance(event, dict) or set(event) != {
            "sequence", "timestamp", "event", "payload", "previous_sha256", "sha256",
        }:
            _reject("evidence_journal_invalid")
        digest = event.pop("sha256")
        if (
            type(event["sequence"]) is not int or event["sequence"] != number
            or not isinstance(event["timestamp"], str) or not event["timestamp"]
            or not isinstance(event["event"], str)
            or not isinstance(event["payload"], dict)
            or event["previous_sha256"] != previous
            or digest != _digest(_canonical(event))
        ):
            _reject("evidence_journal_invalid")
        previous = digest
        events.append({**event, "sha256": digest})
    if events and (
        events[0]["event"] != "run_started"
        or sum(event["event"] == "run_started" for event in events) != 1
        or any(event["event"] == "run_finished" for event in events[:-1])
    ):
        _reject("evidence_journal_invalid")
    complete = bool(events and events[-1]["event"] == "run_finished" and not tail_bytes)
    if completed and not complete:
        _reject("evidence_journal_invalid")
    return events, "complete" if complete else "partial", tail_bytes


def _screenshot(
    reference: object, digest: object, files: dict[str, bytes], source: Path | None,
) -> tuple[str, str]:
    if not isinstance(reference, str) or "\\" in reference or "\x00" in reference:
        _reject("evidence_artifact_mismatch")
    path = PurePosixPath(reference)
    if (
        ".." in path.parts or _SCREENSHOT.fullmatch(path.name) is None
        or not isinstance(digest, str) or _DIGEST.fullmatch(digest) is None
        or source is not None and _absolute(Path(reference)) != source / path.name
    ):
        _reject("evidence_artifact_mismatch")
    data = files.get("files/" + path.name)
    if data is None or not data.startswith(_PNG) or _digest(data) != digest:
        _reject("evidence_artifact_mismatch")
    return reference, digest


def _check_page_decisions(
    task: dict[str, Any], runtime: dict[str, Any], events: list[dict[str, Any]],
) -> None:
    """Rebuild a selector's finish from each scope-checked observation."""
    from browserops_agent.contracts import AgentTask, Finish, ToolAction
    from browserops_agent.selection import check_scope, parse_selection

    goal = AgentTask.model_validate(task).goal
    reads: list[tuple[ToolAction, dict[str, object]]] = []
    steps = [e for e in events if e["event"] in {"decision", "observation"}]
    if not steps or len(steps) != 2 * runtime["tools_executed"] + 1:
        _reject("evidence_result_mismatch")
    for index in range(0, len(steps), 2):
        choice = steps[index]
        if choice["event"] != "decision":
            _reject("evidence_result_mismatch")
        action = parse_selection(_canonical(choice["payload"]).decode(), goal, reads).action
        check_scope(action, goal, reads)
        if isinstance(action, Finish):
            if index != len(steps) - 1 or not _same(
                action.answer.model_dump(mode="json"), runtime["answer"],
            ):
                _reject("evidence_result_mismatch")
            return
        if index == len(steps) - 1:
            _reject("evidence_result_mismatch")
        observation = steps[index + 1]
        payload = observation["payload"]
        if (
            observation["event"] != "observation"
            or payload.get("observation_id") != len(reads) + 1
            or not _same(action.model_dump(mode="json"), payload.get("action"))
            or not isinstance(payload.get("result"), dict)
        ):
            _reject("evidence_result_mismatch")
        reads.append((action, payload["result"]))
    _reject("evidence_result_mismatch")


def _check_files(
    files: dict[str, bytes], queue: dict[str, Any], *, source: Path | None = None,
) -> dict[str, Any]:
    completed = queue["status"] in _COMPLETED
    parsed: dict[str, Any] = {}
    for name, content in files.items():
        if name.endswith(".json") and name != "queue.json":
            parsed[name.removeprefix("files/")] = _json(content)
        elif name.endswith(".png") and not content.startswith(_PNG):
            _reject("evidence_artifact_mismatch")
    for name in ("run.json", "worker-result.json", "isolation-report.json"):
        if name in parsed and not isinstance(parsed[name], dict):
            _reject()
    for name in ("browser-evidence.json", "blocked-requests.json"):
        if name in parsed and (
            not isinstance(parsed[name], list)
            or any(not isinstance(item, dict) for item in parsed[name])
        ):
            _reject()
    requires_result = completed or queue["result"] is not None
    if requires_result and any(name not in parsed for name in (
        "run.json", "worker-result.json", "browser-evidence.json", "blocked-requests.json",
    )):
        _reject("evidence_result_mismatch")
    runtime = parsed.get("run.json")
    if runtime is not None and runtime.get("task_id") != queue["task_id"]:
        _reject("evidence_task_mismatch")
    if requires_result and (
        queue["result"] is None or not _same(runtime, queue["result"])
        or not _same(parsed["worker-result.json"], {"result": runtime})
    ):
        _reject("evidence_result_mismatch")
    if completed:
        if not isinstance(runtime, dict) or (
            runtime.get("status") != queue["status"] or runtime.get("error_code") is not None
            or queue["error_code"] is not None
        ):
            _reject("evidence_result_mismatch")
    events, integrity, tail = _journal(files.get("files/events.jsonl"), completed=requires_result)
    if events and not _same(events[0]["payload"].get("task"), queue["task"]):
        _reject("evidence_task_mismatch")
    if runtime is not None and integrity == "complete":
        if (
            runtime.get("trace_sha256") != events[-1]["sha256"]
            or not _same(events[-1]["payload"], {
                "status": runtime.get("status"), "error_code": runtime.get("error_code"),
            })
        ):
            _reject("evidence_journal_invalid")
    if completed:
        if not isinstance(runtime, dict):
            _reject("evidence_result_mismatch")
        decisions = [event["payload"] for event in events if event["event"] == "decision"]
        if "web" in runtime:
            if events[0]["payload"].get("decision_mode") != "select":
                _reject("evidence_result_mismatch")
            _check_page_decisions(queue["task"], runtime, events)
        elif not decisions or not _same(decisions[-1], {
            "action": {"name": "finish", "answer": runtime.get("answer")},
        }):
            _reject("evidence_result_mismatch")
        verifications = [event["payload"] for event in events if event["event"] == "verification"]
        if queue["status"] == "verified":
            if (
                not isinstance(runtime.get("grade"), dict)
                or runtime["grade"].get("passed") is not True
                or not _same(verifications, [runtime["grade"]])
                or events[0]["payload"].get("verification_enabled") is not True
            ):
                _reject("evidence_result_mismatch")
        elif (
            runtime.get("grade") is not None or verifications
            or events[0]["payload"].get("verification_enabled") is not False
        ):
            _reject("evidence_result_mismatch")
    if completed and isinstance(runtime, dict) and "web" in runtime:
        web = runtime["web"]
        pages = parsed["browser-evidence.json"]
        if (
            not isinstance(web, dict) or not isinstance(web.get("images"), dict)
            or not pages or web.get("pages") != len(pages)
            or web.get("index_sha256") != _digest(files["files/browser-evidence.json"])
            or parsed["blocked-requests.json"]
            or parsed.get("isolation-report.json", {}).get("enforced") is not True
            or bool(web.get("grounding")) != ("page-choices.json" in parsed)
        ):
            _reject("evidence_artifact_mismatch")
        images = {}
        for page in pages:
            name = page.get("image")
            if not isinstance(name, str) or not _PAGE.fullmatch(name) or name in images:
                _reject("evidence_artifact_mismatch")
            content = files.get(f"files/{name}")
            if not content:
                _reject("evidence_artifact_mismatch")
            images[name] = _digest(content)
        saved = {p.removeprefix("files/") for p in files if p.endswith(".png")}
        if images != web["images"] or set(images) != saved:
            _reject("evidence_artifact_mismatch")
        if web.get("grounding"):
            choices = parsed.get("page-choices.json")
            if not isinstance(choices, list) or not isinstance(web["grounding"], dict):
                _reject("evidence_artifact_mismatch")
            trail, _, _ = _journal(
                b"".join(_canonical(item) + b"\n" for item in choices), completed=True,
            )
            if trail[-1]["sha256"] != web["grounding"].get("trace_sha256"):
                _reject("evidence_artifact_mismatch")
    observed = []
    for event in events:
        payload = event["payload"]
        action = payload.get("action")
        if event["event"] != "observation" or not isinstance(action, dict):
            continue
        if action.get("name") != "browser.screenshot":
            continue
        result = payload.get("result")
        if not isinstance(result, dict) or set(result) != {"artifact", "sha256"}:
            _reject("evidence_artifact_mismatch")
        observed.append(_screenshot(result["artifact"], result["sha256"], files, source))
    if len({PurePosixPath(path).name for path, _ in observed}) != len(observed):
        _reject("evidence_artifact_mismatch")
    recorded = []
    for entry in parsed.get("browser-evidence.json", []):
        if entry.get("action_type") == "screenshot":
            recorded.append(_screenshot(
                entry.get("result_summary"), entry.get("result_sha256"), files, source,
            ))
    if requires_result and recorded != observed:
        _reject("evidence_artifact_mismatch")
    return {
        "evidence_kind": "completed" if completed else "diagnostic",
        "journal_integrity": integrity, "journal_events": len(events),
        "journal_tail_bytes": tail, "business_reverified": False,
    }


def _zip(files: dict[str, bytes], manifest: dict[str, Any]) -> bytes:
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_STORED, allowZip64=False) as archive:
        entries = [("manifest.json", _canonical(manifest) + b"\n"), *sorted(files.items())]
        for name, content in entries:
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = (stat.S_IFREG | 0o600) << 16
            info.compress_type = zipfile.ZIP_STORED
            archive.writestr(info, content)
    data = output.getvalue()
    if len(data) > MAX_ARCHIVE_BYTES:
        _reject("evidence_too_large")
    return data


def build_evidence_archive(
    *, directory: Path, artifact_root: Path, run: dict[str, Any], workspace_id: str,
    data_binding: str,
) -> EvidenceArchive:
    """Capture only an authoritative terminal attempt's bounded allowlisted files.

    The source must be ``artifact_root/run_id/attempt-NNN`` and equal the queue's
    recorded artifact_dir. Files are opened relative to no-follow directory
    descriptors, so a component replacement cannot redirect capture elsewhere.
    Raw source files are never removed or modified by capture.
    """
    try:
        if (
            not isinstance(workspace_id, str) or _WORKSPACE.fullmatch(workspace_id) is None
            or not isinstance(data_binding, str) or _IDENTIFIER.fullmatch(data_binding) is None
            or not isinstance(run, dict) or not isinstance(run.get("artifact_dir"), str)
            or _absolute(Path(run["artifact_dir"])) != _absolute(directory)
        ):
            _reject("evidence_path_invalid")
        queue = _queue(run, workspace_id)
        files = _capture(
            directory, artifact_root, queue["id"], queue["attempt_count"],
            pages=run.get("read_path") == "pages",
        )
        files["queue.json"] = _canonical(queue) + b"\n"
        if len(files["queue.json"]) > MAX_FILE_BYTES:
            _reject("evidence_too_large")
        facts = _check_files(files, queue, source=_absolute(directory))
        manifest = {
            "schema_version": 1, "format": "browserops.evidence",
            "workspace_id": workspace_id, "data_binding": data_binding,
            "run_id": queue["id"], "task_id": queue["task_id"],
            "attempt_count": queue["attempt_count"], "terminal_status": queue["status"],
            "task_sha256": _digest(queue["task_json"].encode("utf-8")),
            "result_sha256": (
                _digest(queue["result_json"].encode("utf-8"))
                if queue["result_json"] is not None else None
            ),
            **facts,
            "files": [
                {"path": name, "size": len(content), "sha256": _digest(content)}
                for name, content in sorted(files.items())
            ],
        }
        content = _zip(files, manifest)
        digest = _digest(content)
        verify_evidence_archive(content, expected_sha256=digest)
        return EvidenceArchive(content=content, manifest=manifest, sha256=digest)
    except EvidenceError:
        raise
    except OSError:
        _reject("evidence_unavailable")
    except (ValueError, TypeError, KeyError, IndexError, AttributeError, RecursionError):
        _reject()


def _unzip(content: bytes) -> dict[str, bytes]:
    # Reject ZIP64, a comment, multipart files and excessive central entries
    # before ZipFile allocates one Python object per advertised member.
    if len(content) < 22:
        _reject()
    signature, disk, central_disk, local_count, count, size, offset, comment = struct.unpack(
        "<4s4H2LH", content[-22:],
    )
    if (
        signature != b"PK\x05\x06" or disk or central_disk or comment
        or local_count != count or not 2 <= count <= MAX_FILES
        or offset + size != len(content) - 22 or size > MAX_FILES * 1024
    ):
        _reject()
    files: dict[str, bytes] = {}
    with zipfile.ZipFile(io.BytesIO(content), "r") as archive:
        entries = archive.infolist()
        if len(entries) != count:
            _reject()
        total = 0
        for entry in entries:
            name = entry.filename
            if (
                name in files or entry.orig_filename != name or "\\" in name or "\x00" in name
                or entry.is_dir() or entry.flag_bits != 0
                or entry.compress_type != zipfile.ZIP_STORED
                or entry.compress_size != entry.file_size
                or not 0 <= entry.file_size <= MAX_FILE_BYTES
                or entry.extra or entry.comment or entry.create_system != 3
                or not stat.S_ISREG(entry.external_attr >> 16)
                or name not in {"manifest.json", "queue.json"} and (
                    not name.startswith("files/") or not _safe_name(name.removeprefix("files/"))
                )
            ):
                _reject()
            total += entry.file_size
            if total > MAX_ARCHIVE_BYTES:
                _reject("evidence_too_large")
            data = archive.read(entry)
            if len(data) != entry.file_size:
                _reject()
            _scan_bytes(data)
            files[name] = data
    if "manifest.json" not in files or "queue.json" not in files:
        _reject()
    return files


def verify_evidence_archive(
    content: bytes, expected_sha256: str | None = None,
) -> dict[str, Any]:
    """Validate without extracting; return a manifest only after all checks pass.

    With expected_sha256 this also binds the file to a separately trusted digest.
    Without it, self-consistency is checked. No claims about live database truth,
    signatures, arbitrary embedded secrets or present-day user permissions follow.
    """
    try:
        if not isinstance(content, bytes) or len(content) > MAX_ARCHIVE_BYTES:
            _reject("evidence_too_large")
        if expected_sha256 is not None and (
            not isinstance(expected_sha256, str) or _DIGEST.fullmatch(expected_sha256) is None
            or _digest(content) != expected_sha256
        ):
            _reject("evidence_digest_mismatch")
        members = _unzip(content)
        manifest_bytes = members.pop("manifest.json")
        manifest = _json(manifest_bytes)
        if not isinstance(manifest, dict) or set(manifest) != _MANIFEST_FIELDS or (
            type(manifest["schema_version"]) is not int or manifest["schema_version"] != 1
            or manifest["format"] != "browserops.evidence"
            or not isinstance(manifest["workspace_id"], str)
            or _WORKSPACE.fullmatch(manifest["workspace_id"]) is None
            or not isinstance(manifest["data_binding"], str)
            or _IDENTIFIER.fullmatch(manifest["data_binding"]) is None
        ):
            _reject()
        inventory = [
            {"path": name, "size": len(data), "sha256": _digest(data)}
            for name, data in sorted(members.items())
        ]
        if not _same(manifest["files"], inventory):
            _reject("evidence_digest_mismatch")
        queue = _json(members["queue.json"])
        if not isinstance(queue, dict) or set(queue) != _QUEUE_FIELDS:
            _reject()
        expected_queue = _queue(queue, manifest["workspace_id"])
        if not _same(queue, expected_queue):
            _reject("evidence_result_mismatch")
        if not _same({
            "run_id": manifest["run_id"], "task_id": manifest["task_id"],
            "attempt_count": manifest["attempt_count"],
            "terminal_status": manifest["terminal_status"],
            "task_sha256": manifest["task_sha256"], "result_sha256": manifest["result_sha256"],
        }, {
            "run_id": queue["id"], "task_id": queue["task_id"],
            "attempt_count": queue["attempt_count"], "terminal_status": queue["status"],
            "task_sha256": _digest(queue["task_json"].encode("utf-8")),
            "result_sha256": (
                _digest(queue["result_json"].encode("utf-8"))
                if queue["result_json"] is not None else None
            ),
        }):
            _reject("evidence_result_mismatch")
        facts = _check_files(members, queue)
        if not _same({key: manifest[key] for key in facts}, facts):
            _reject()
        if members["queue.json"] != _canonical(queue) + b"\n":
            _reject()
        # This closes local/central-header discrepancies, overlap, trailing bytes,
        # arbitrary metadata and alternative zip representations in one check.
        if content != _zip(members, manifest):
            _reject()
        return manifest
    except EvidenceError:
        raise
    except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError, RecursionError,
            zipfile.BadZipFile, zipfile.LargeZipFile, RuntimeError, struct.error):
        _reject()
