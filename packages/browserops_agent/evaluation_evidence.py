"""Bound evaluation claims to persisted execution evidence before counting success.

This is consistency and corruption detection, not an authenticity guarantee
against a host that can rewrite every artifact. Database outcome verification
remains the independent grader's job; no database is opened by this module.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import stat
from pathlib import Path
from typing import Any, NoReturn
from urllib.parse import parse_qsl, urlsplit

from .acceptance import acceptance_contract_id, acceptance_contract_sha256
from .completion import completion_error
from .contracts import (
    AgentAnswer,
    AgentDecision,
    AgentTask,
    FindCustomers,
    FindTickets,
    Finish,
    GetCustomer,
    RunLimits,
    ToolAction,
)
from .selection import check_scope, parse_selection
from .trace import canonical_json

_MAX_FILE_BYTES = 10 * 1024 * 1024
_MAX_SCREENSHOT_BYTES = 64 * 1024 * 1024
_RUN_FIELDS = {
    "task_id", "status", "error_code", "model_calls", "tools_executed", "elapsed_seconds",
    "input_tokens", "output_tokens", "cost_usd", "usage_complete", "answer", "grade",
    "trace_sha256",
}
_GRADE_FIELDS = {
    "passed", "codes", "expected_count", "actual_count", "missing_count", "unexpected_count",
    "before_sha256", "after_sha256", "acceptance_contract",
}


def _reject() -> NoReturn:
    raise ValueError("evaluation evidence does not match the executed task")


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    value: dict[str, Any] = {}
    for key, item in pairs:
        if key in value:
            _reject()
        value[key] = item
    return value


def _invalid_constant(_value: str) -> Any:
    _reject()


def _json(value: bytes | str) -> Any:
    return json.loads(value, object_pairs_hook=_unique_object, parse_constant=_invalid_constant)


def _same(left: object, right: object) -> bool:
    # JSON equality must not confuse booleans with integer counters.
    return canonical_json(left) == canonical_json(right)


def _digest(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _directory(path: Path) -> Path:
    if ".." in path.parts:
        _reject()
    absolute = path.absolute()
    for component in (absolute, *absolute.parents):
        if component.is_symlink() or not component.is_dir():
            _reject()
    return absolute


def _read(directory: Path, filename: str) -> bytes:
    if Path(filename).name != filename:
        _reject()
    descriptor = os.open(
        directory / filename, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK
    )
    with os.fdopen(descriptor, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= _MAX_FILE_BYTES:
            _reject()
        content = stream.read(_MAX_FILE_BYTES + 1)
    if len(content) != info.st_size or len(content) > _MAX_FILE_BYTES:
        _reject()
    return content


def _journal(directory: Path, limits: RunLimits) -> list[dict[str, Any]]:
    lines = _read(directory, "events.jsonl").splitlines()
    if not 6 <= len(lines) <= 4 * limits.max_steps + 2:
        _reject()
    previous = "0" * 64
    events = []
    for number, line in enumerate(lines, 1):
        event = _json(line)
        if not isinstance(event, dict) or set(event) != {
            "sequence", "timestamp", "event", "payload", "previous_sha256", "sha256",
        }:
            _reject()
        digest = event.pop("sha256")
        if (
            type(event["sequence"]) is not int or event["sequence"] != number
            or not isinstance(event["timestamp"], str)
            or event["previous_sha256"] != previous
            or digest != hashlib.sha256(canonical_json(event).encode("utf-8")).hexdigest()
        ):
            _reject()
        previous = digest
        events.append({**event, "sha256": digest})
    return events


def _number(value: object) -> bool:
    return (
        isinstance(value, (int, float)) and not isinstance(value, bool)
        and math.isfinite(value) and value >= 0
    )


def _usage(result: dict[str, Any], usages: list[dict[str, Any]], limits: RunLimits) -> None:
    for usage in usages:
        if set(usage) != {"input_tokens", "output_tokens", "cost_usd"}:
            _reject()
        for key in ("input_tokens", "output_tokens"):
            if usage[key] is not None and (type(usage[key]) is not int or usage[key] < 0):
                _reject()
        if usage["cost_usd"] is not None and not _number(usage["cost_usd"]):
            _reject()
    complete = all(
        usage["input_tokens"] is not None and usage["output_tokens"] is not None
        for usage in usages
    )
    if result["usage_complete"] is not complete:
        _reject()
    for key in ("input_tokens", "output_tokens"):
        expected = sum(usage[key] for usage in usages) if complete else None
        if not _same(result[key], expected):
            _reject()
    cost = (
        sum(usage["cost_usd"] or 0.0 for usage in usages)
        if all(usage["cost_usd"] is not None for usage in usages) else None
    )
    if not _same(result["cost_usd"], cost):
        _reject()
    reported = sum((usage["input_tokens"] or 0) + (usage["output_tokens"] or 0) for usage in usages)
    if reported > limits.max_reported_tokens:
        _reject()


def _screenshots(
    directory: Path, observations: list[dict[str, Any]], browser: list[dict[str, Any]],
) -> None:
    expected: list[tuple[str, str]] = []
    total_bytes = 0
    for observation in observations:
        if observation["action"]["name"] != "browser.screenshot":
            continue
        result = observation["result"]
        if set(result) != {"artifact", "sha256"} or not isinstance(result["artifact"], str):
            _reject()
        path = Path(result["artifact"])
        if (
            ".." in path.parts or "\\" in result["artifact"]
            or re.fullmatch(r"step-[0-9]{3,5}\.png", path.name) is None
            or path.absolute() != directory / path.name
            or not _digest(result["sha256"])
        ):
            _reject()
        content = _read(directory, path.name)
        total_bytes += len(content)
        if (
            total_bytes > _MAX_SCREENSHOT_BYTES
            or not content.startswith(b"\x89PNG\r\n\x1a\n")
            or hashlib.sha256(content).hexdigest() != result["sha256"]
        ):
            _reject()
        expected.append((result["artifact"], result["sha256"]))
    recorded = [
        (item["result_summary"], item["result_sha256"])
        for item in browser if item["action_type"] == "screenshot"
    ]
    if len({path for path, _ in expected}) != len(expected) or recorded != expected:
        _reject()


def _browser_actions(observations: list[dict], browser: list[dict]) -> None:
    """Bind each domain observation to its controlled browser action sequence."""
    cursor = 0
    current_url: str | None = None
    origin: tuple[str, str] | None = None

    def consume(kind: str) -> dict:
        nonlocal cursor
        entry = browser[cursor]
        cursor += 1
        if entry["action_type"] != kind:
            _reject()
        return entry

    for observation in observations:
        action = AgentDecision.model_validate({"action": observation["action"]}).action
        if isinstance(action, (FindCustomers, FindTickets, GetCustomer)):
            entry = consume("navigate")
            page_url = entry["page_url"]
            if not isinstance(page_url, str):
                _reject()
            current_url = page_url
            parsed = urlsplit(current_url)
            query: dict[str, str] = {}
            if isinstance(action, GetCustomer):
                path = f"/crm/customers/{action.customer_id}"
            elif isinstance(action, FindCustomers):
                path = "/crm/customers"
                if action.priority is not None:
                    query["priority"] = action.priority
                if action.inactive_days is not None:
                    query["inactive_days"] = str(action.inactive_days)
            else:
                path = "/tickets"
                if action.customer_id is not None:
                    query["customer_id"] = action.customer_id
                if action.status is not None:
                    query["status"] = action.status
            observed_origin = (parsed.scheme, parsed.netloc)
            if (
                parsed.scheme not in {"http", "https"} or not parsed.hostname
                or parsed.username is not None or parsed.password is not None or parsed.fragment
                or (origin is not None and origin != observed_origin)
                or parsed.path != path
                or sorted(parse_qsl(parsed.query, keep_blank_values=True)) != sorted(query.items())
            ):
                _reject()
            origin = observed_origin
            missing = isinstance(action, GetCustomer) and observation["result"].get("rows") == []
            if missing:
                if entry["result_summary"] != "HTTP 404":
                    _reject()
            else:
                if re.fullmatch(r"HTTP 2[0-9]{2}", entry["result_summary"]) is None:
                    _reject()
                read = consume("read_text")
                if read["page_url"] != current_url or not _digest(read["result_sha256"]):
                    _reject()
        else:
            kind = action.name.removeprefix("browser.")
            entry = consume(kind)
            if current_url is None or entry["page_url"] != current_url:
                _reject()
    if cursor != len(browser):
        _reject()


def verify_evaluation_result(
    directory: Path, task: AgentTask, limits: RunLimits, result_dict: dict[str, Any],
    decision_mode: str = "direct",
) -> None:
    """Reject success unless its task, journal, result and artifacts agree.

    Only bounded regular files under the supplied directory are read. Screenshot
    paths are checked against that directory before reading their basenames;
    symlinks and path traversal are refused. Screenshots are optional, but every
    claimed screenshot must exist and match both the trace and browser evidence.
    """
    try:
        _verify(directory, task, limits, result_dict, decision_mode)
    except (OSError, ValueError, TypeError, KeyError, IndexError, OverflowError):
        # Neither filenames nor exception text from untrusted evidence escape.
        raise ValueError("evaluation evidence does not match the executed task") from None


def _verify(
    directory: Path, task: AgentTask, limits: RunLimits, result: dict[str, Any],
    decision_mode: str,
) -> None:
    directory = _directory(directory)
    persisted = _json(_read(directory, "run.json"))
    if (
        not isinstance(result, dict) or set(result) != _RUN_FIELDS
        or not _same(persisted, result)
        or result["task_id"] != task.task_id or result["status"] != "verified"
        or result["error_code"] is not None
        or not _number(result["elapsed_seconds"])
        or type(result["model_calls"]) is not int
        or not 1 <= result["model_calls"] <= limits.max_steps
        or type(result["tools_executed"]) is not int
    ):
        _reject()
    answer = AgentAnswer.model_validate(result["answer"])
    grade = result["grade"]
    if (
        not isinstance(grade, dict) or set(grade) != _GRADE_FIELDS
        or grade["passed"] is not True or not _same(grade["codes"], [])
        or grade["acceptance_contract"] != acceptance_contract_id(task.goal)
        or not _digest(grade["before_sha256"])
        or grade["before_sha256"] != grade["after_sha256"]
    ):
        _reject()
    for key, expected in (
        ("expected_count", len(answer.rows)), ("actual_count", len(answer.rows)),
        ("missing_count", 0), ("unexpected_count", 0),
    ):
        if type(grade[key]) is not int or grade[key] != expected:
            _reject()
    events = _journal(directory, limits)
    started, finished = events[0], events[-1]
    if (
        decision_mode not in ("direct", "select")
        or started["event"] != "run_started"
        or not _same(started["payload"], {
            "task": task.model_dump(mode="json"), "limits": limits.model_dump(mode="json"),
            "verification_enabled": True,
            **({"decision_mode": "select"} if decision_mode == "select" else {}),
            "acceptance_contract": acceptance_contract_id(task.goal),
            "acceptance_contract_sha256": acceptance_contract_sha256(task.goal),
        })
        or finished["event"] != "run_finished"
        or not _same(finished["payload"], {"status": "verified", "error_code": None})
        or finished["sha256"] != result["trace_sha256"]
    ):
        _reject()
    cursor = 1

    def consume(event_type: str) -> dict[str, Any]:
        nonlocal cursor
        entry = events[cursor]
        cursor += 1
        if entry["event"] != event_type or not isinstance(entry["payload"], dict):
            _reject()
        return entry["payload"]

    observations: list[dict[str, Any]] = []
    reads: list[tuple[ToolAction, dict[str, object]]] = []
    usages: list[dict[str, Any]] = []
    for call in range(1, result["model_calls"] + 1):
        if not _same(consume("model_requested"), {"call": call}):
            _reject()
        usage = consume("model_usage")
        if (
            set(usage) != {"call", "model", "usage"} or type(usage["call"]) is not int
            or usage["call"] != call or not isinstance(usage["model"], str)
            or not isinstance(usage["usage"], dict)
        ):
            _reject()
        usages.append(usage["usage"])
        selection = consume("decision")
        if decision_mode == "select":
            action = parse_selection(canonical_json(selection), task.goal, reads).action
            check_scope(action, task.goal, reads)
        else:
            action = AgentDecision.model_validate(selection).action
        if isinstance(action, Finish):
            if (
                call != result["model_calls"]
                or not _same(action.answer.model_dump(mode="json"), result["answer"])
                or not _same(consume("verification"), grade)
            ):
                _reject()
        else:
            if call == result["model_calls"]:
                _reject()
            observation = consume("observation")
            if (
                set(observation) != {"observation_id", "action", "result"}
                or type(observation["observation_id"]) is not int
                or observation["observation_id"] != len(observations) + 1
                or not _same(observation["action"], action.model_dump(mode="json"))
                or not isinstance(observation["result"], dict)
            ):
                _reject()
            observations.append(observation)
            if isinstance(action, (FindCustomers, FindTickets, GetCustomer)):
                reads.append((action, observation["result"]))
    if cursor != len(events) - 1 or result["tools_executed"] != len(observations):
        _reject()
    if completion_error(task.goal, answer, reads) is not None:
        _reject()
    _usage(result, usages, limits)
    browser = _json(_read(directory, "browser-evidence.json"))
    blocked = _json(_read(directory, "blocked-requests.json"))
    if (
        not isinstance(browser, list) or not isinstance(blocked, list)
        or any(not isinstance(item, dict) for item in browser + blocked)
    ):
        _reject()
    for item in browser:
        if set(item) != {
            "action_type", "timestamp", "page_url", "result_summary", "result_sha256",
        } or any(not isinstance(item[key], str) for key in (
            "action_type", "timestamp", "page_url", "result_summary",
        )) or item["result_sha256"] is not None and not _digest(item["result_sha256"]):
            _reject()
    if len(blocked) > 200 or any(
        set(item) != {"url", "method", "reason", "timestamp"}
        or any(not isinstance(value, str) for value in item.values())
        for item in blocked
    ):
        _reject()
    _browser_actions(observations, browser)
    _screenshots(directory, observations, browser)
