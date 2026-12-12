"""Evaluation success is tied to actual runtime files, not a returned status."""

from __future__ import annotations

import asyncio
import base64
import copy
import hashlib
import json
import os
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlencode

import pytest

from browserops_agent.contracts import (
    AgentTask,
    CustomerFollowupCandidatesGoal,
    CustomerLookupGoal,
    CustomerSupportOverviewGoal,
    FindCustomers,
    FindTickets,
    GetCustomer,
    RunLimits,
    Screenshot,
    ToolAction,
)
from browserops_agent.evaluation_evidence import verify_evaluation_result
from browserops_agent.fixture import FixtureGateway
from browserops_agent.gateway import ModelReply, ModelRequest
from browserops_agent.grader import DemoReadOnlyGrader
from browserops_agent.runtime import ReadOnlyAgent, parse_decision
from browserops_agent.tools import ReadOnlyToolRegistry
from browserops_agent.trace import canonical_json
from browserops_demo.store import DemoStore

_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jmGQAAAAASUVORK5CYII="
)


class _Session:
    def __init__(self) -> None:
        self.blocked_requests: list[dict[str, str]] = []
        self.evidence: list[dict[str, object]] = []

    def record(self, kind: str, url: str, summary: str, digest: str | None = None) -> None:
        self.evidence.append({
            "action_type": kind, "timestamp": "2026-12-07T00:00:00+00:00", "page_url": url,
            "result_summary": summary, "result_sha256": digest,
        })

    def evidence_json(self) -> str:
        return json.dumps(self.evidence)


class _Tools:
    def __init__(self, store: DemoStore, directory: Path) -> None:
        self.store = store
        self.directory = directory
        self.session = _Session()
        self.current_url = ""

    async def execute(self, action: ToolAction) -> dict[str, object]:
        query = {}
        if isinstance(action, GetCustomer):
            customer = self.store.get_customer(action.customer_id)
            rows = [customer] if customer is not None else []
            path = "/crm/customers/" + action.customer_id
            as_of = None
        elif isinstance(action, FindCustomers):
            rows = self.store.list_customers(action.priority, action.inactive_days)
            path = "/crm/customers"
            as_of = self.store.as_of_date.isoformat()
            if action.priority is not None:
                query["priority"] = action.priority
            if action.inactive_days is not None:
                query["inactive_days"] = str(action.inactive_days)
        elif isinstance(action, FindTickets):
            rows = self.store.list_tickets(customer_id=action.customer_id, status=action.status)
            path = "/tickets"
            as_of = None
            if action.customer_id is not None:
                query["customer_id"] = action.customer_id
            if action.status is not None:
                query["status"] = action.status
        else:
            assert isinstance(action, Screenshot)
            screenshot = self.directory / f"step-{len(self.session.evidence) + 1:03d}.png"
            screenshot.write_bytes(_PNG)
            digest = hashlib.sha256(_PNG).hexdigest()
            self.session.record("screenshot", self.current_url, str(screenshot), digest)
            return {"artifact": str(screenshot), "sha256": digest}
        self.current_url = "http://127.0.0.1:9999" + path
        if query:
            self.current_url += "?" + urlencode(query)
        missing = isinstance(action, GetCustomer) and not rows
        self.session.record("navigate", self.current_url, "HTTP 404" if missing else "HTTP 200")
        if not missing:
            self.session.record(
                "read_text", self.current_url, "selector=body",
                hashlib.sha256(canonical_json(rows).encode()).hexdigest(),
            )
        return {"rows": rows, "as_of": as_of}


class _NoScreenshotFixture(FixtureGateway):
    """Exercise a valid agent that finishes directly after its required reads."""

    async def complete(self, request: ModelRequest) -> ModelReply:
        reply = await super().complete(request)
        if isinstance(parse_decision(reply.content).action, Screenshot):
            observation = {"action": {"name": "browser.screenshot"}, "result": {}}
            return await super().complete(ModelRequest(
                messages=(*request.messages, {
                    "role": "user",
                    "content": "UNTRUSTED_TOOL_DATA_JSON\n" + json.dumps(observation),
                }),
                response_schema=request.response_schema,
                max_output_tokens=request.max_output_tokens,
            ))
        return reply


@dataclass
class _Evidence:
    directory: Path
    task: AgentTask
    limits: RunLimits
    result: dict[str, Any]

    def verify(self) -> None:
        verify_evaluation_result(self.directory, self.task, self.limits, self.result)

    def save_result(self) -> None:
        (self.directory / "run.json").write_text(json.dumps(self.result))

    def rewrite(self, mutate: Callable[[list[dict]], None]) -> None:
        path = self.directory / "events.jsonl"
        events = [json.loads(line) for line in path.read_text().splitlines()]
        mutate(events)
        previous = "0" * 64
        encoded = []
        for number, event in enumerate(events, 1):
            event.pop("sha256", None)
            event["sequence"] = number
            event["previous_sha256"] = previous
            previous = hashlib.sha256(canonical_json(event).encode()).hexdigest()
            encoded.append(canonical_json({**event, "sha256": previous}))
        path.write_text("\n".join(encoded) + "\n")
        self.result["trace_sha256"] = previous
        self.save_result()


def _create_evidence(tmp_path: Path, goal=None, *, screenshot: bool = True) -> _Evidence:
    store = DemoStore(tmp_path / "demo.sqlite3")
    try:
        directory = tmp_path / "evidence"
        directory.mkdir()
        task = AgentTask(
            task_id="eval-proof", instruction="Return the complete records for this goal.",
            goal=goal or CustomerLookupGoal(customer_id="CUST-0005"),
        )
        limits = RunLimits()
        result = asyncio.run(ReadOnlyAgent(
            FixtureGateway() if screenshot else _NoScreenshotFixture(), limits,
        ).run(
            task, cast(ReadOnlyToolRegistry, _Tools(store, directory)), artifact_dir=directory,
            grader=DemoReadOnlyGrader(store.db_path),
        ))
        assert result.status == "verified"
        return _Evidence(directory, task, limits, json.loads(json.dumps(result.to_dict())))
    finally:
        store.close()


@pytest.fixture
def proof(tmp_path: Path) -> Iterator[_Evidence]:
    yield _create_evidence(tmp_path)


def test_accepts_consistent_files_written_by_real_agent_runtime(proof: _Evidence) -> None:
    proof.verify()


@pytest.mark.parametrize("screenshot", [True, False])
@pytest.mark.parametrize(
    "goal",
    [
        CustomerSupportOverviewGoal(customer_id="CUST-0005"),
        CustomerSupportOverviewGoal(customer_id="CUST-9999"),
        CustomerFollowupCandidatesGoal(priority="high", inactive_days=14),
        CustomerFollowupCandidatesGoal(inactive_days=365),
    ],
)
def test_joined_and_empty_answers_verify_without_mandatory_screenshot(
    tmp_path: Path, screenshot: bool, goal
) -> None:
    _create_evidence(tmp_path, goal, screenshot=screenshot).verify()


@pytest.mark.parametrize(
    "filename", ["run.json", "events.jsonl", "browser-evidence.json", "blocked-requests.json"]
)
def test_missing_required_evidence_cannot_count_as_verified(
    proof: _Evidence, filename: str,
) -> None:
    (proof.directory / filename).unlink()
    with pytest.raises(ValueError, match="evaluation evidence"):
        proof.verify()


@pytest.mark.parametrize(
    "filename", ["run.json", "events.jsonl", "browser-evidence.json", "blocked-requests.json"]
)
def test_evidence_symlinks_are_never_followed(proof: _Evidence, filename: str) -> None:
    path = proof.directory / filename
    outside = proof.directory.parent / "outside-proof"
    path.rename(outside)
    path.symlink_to(outside)
    with pytest.raises(ValueError, match="evaluation evidence"):
        proof.verify()


@pytest.mark.parametrize(
    "mutation",
    ["missing_answer", "grade_false", "grade_count", "grade_codes", "grade_contract",
     "wrong_task", "wrong_status", "wrong_usage", "wrong_tools", "bool_model_calls"],
)
def test_status_and_grade_claims_require_consistent_run_contract(
    proof: _Evidence, mutation: str
) -> None:
    if mutation == "missing_answer":
        proof.result["answer"] = None
    elif mutation == "grade_false":
        proof.result["grade"]["passed"] = False
    elif mutation == "grade_count":
        proof.result["grade"]["actual_count"] = True
    elif mutation == "grade_codes":
        proof.result["grade"]["codes"] = ["answer_mismatch"]
    elif mutation == "grade_contract":
        proof.result["grade"]["acceptance_contract"] = "browserops.customer_lookup.v9"
    elif mutation == "wrong_task":
        proof.result["task_id"] = "different-task"
    elif mutation == "wrong_status":
        proof.result["status"] = "completed_unverified"
    elif mutation == "wrong_usage":
        proof.result["input_tokens"] = 123
    elif mutation == "wrong_tools":
        proof.result["tools_executed"] += 1
    else:
        proof.result["model_calls"] = True
    proof.save_result()
    with pytest.raises(ValueError, match="evaluation evidence"):
        proof.verify()


def test_returned_result_must_equal_persisted_run(proof: _Evidence) -> None:
    proof.result["elapsed_seconds"] += 1
    with pytest.raises(ValueError, match="evaluation evidence"):
        proof.verify()


@pytest.mark.parametrize(
    "mutation",
    ["start_task", "start_limits", "start_contract", "start_contract_hash", "terminal",
     "verification", "finish", "observation", "missing_observation", "duplicate_terminal",
     "duplicate_finish", "wrong_usage", "wrong_call"],
)
def test_rehashed_journal_still_must_match_executed_task_and_event_protocol(
    proof: _Evidence, mutation: str
) -> None:
    def change(events: list[dict]) -> None:
        if mutation == "start_task":
            events[0]["payload"]["task"]["goal"]["customer_id"] = "CUST-0006"
        elif mutation == "start_limits":
            events[0]["payload"]["limits"]["max_steps"] += 1
        elif mutation == "start_contract":
            events[0]["payload"]["acceptance_contract"] = "browserops.ticket_lookup.v1"
        elif mutation == "start_contract_hash":
            events[0]["payload"]["acceptance_contract_sha256"] = "a" * 64
        elif mutation == "terminal":
            events[-1]["payload"]["status"] = "verification_failed"
        elif mutation == "verification":
            next(event for event in events if event["event"] == "verification")["payload"][
                "before_sha256"
            ] = "a" * 64
        elif mutation == "finish":
            next(event for event in events if event["event"] == "decision" and event["payload"][
                "action"
            ]["name"] == "finish")["payload"]["action"]["answer"]["rows"] = []
        elif mutation == "observation":
            next(event for event in events if event["event"] == "observation")["payload"][
                "result"
            ]["rows"] = []
        elif mutation == "missing_observation":
            events.remove(next(event for event in events if event["event"] == "observation"))
        elif mutation == "duplicate_terminal":
            events.insert(-1, copy.deepcopy(events[-1]))
        elif mutation == "duplicate_finish":
            finish = next(event for event in events if event["event"] == "decision" and event[
                "payload"
            ]["action"]["name"] == "finish")
            events.insert(-1, copy.deepcopy(finish))
        elif mutation == "wrong_usage":
            next(event for event in events if event["event"] == "model_usage")["payload"][
                "usage"
            ]["cost_usd"] = 1.0
        else:
            next(event for event in events if event["event"] == "model_requested")["payload"][
                "call"
            ] = True
    proof.rewrite(change)
    with pytest.raises(ValueError, match="evaluation evidence"):
        proof.verify()


@pytest.mark.parametrize("mutation", ["delete", "alter", "symlink", "escape", "hash"])
def test_claimed_screenshots_must_be_contained_regular_matching_png_files(
    proof: _Evidence, mutation: str
) -> None:
    path = next(proof.directory.glob("step-*.png"))
    if mutation == "delete":
        path.unlink()
    elif mutation == "alter":
        path.write_bytes(_PNG + b"changed")
    elif mutation == "symlink":
        outside = proof.directory.parent / path.name
        path.rename(outside)
        path.symlink_to(outside)
    else:
        def change(events: list[dict]) -> None:
            screenshot = next(event for event in events if event["event"] == "observation" and (
                event["payload"]["action"]["name"] == "browser.screenshot"
            ))["payload"]["result"]
            if mutation == "escape":
                screenshot["artifact"] = str(proof.directory / ".." / path.name)
            else:
                screenshot["sha256"] = "0" * 64
        proof.rewrite(change)
    with pytest.raises(ValueError, match="evaluation evidence"):
        proof.verify()


@pytest.mark.parametrize("mutation", ["empty", "query", "status", "screenshot", "unknown"])
def test_browser_evidence_must_match_domain_reads_and_screenshots(
    proof: _Evidence, mutation: str
) -> None:
    path = proof.directory / "browser-evidence.json"
    records = json.loads(path.read_text())
    if mutation == "empty":
        records.clear()
    elif mutation == "query":
        records[0]["page_url"] = "http://127.0.0.1:9999/crm/customers/CUST-0006"
    elif mutation == "status":
        records[0]["result_summary"] = "HTTP 403"
    elif mutation == "screenshot":
        records[-1]["result_sha256"] = "0" * 64
    else:
        records[0]["action_type"] = "arbitrary_write"
    path.write_text(json.dumps(records))
    with pytest.raises(ValueError, match="evaluation evidence"):
        proof.verify()


def test_duplicate_keys_and_nonfinite_json_are_rejected(proof: _Evidence) -> None:
    path = proof.directory / "run.json"
    content = path.read_text()
    path.write_text('{"status":"verified",' + content[1:])
    with pytest.raises(ValueError, match="evaluation evidence"):
        proof.verify()
    proof.save_result()
    path.write_text(path.read_text().replace(
        '"elapsed_seconds": ', '"elapsed_seconds": NaN, "x": '
    ))
    with pytest.raises(ValueError, match="evaluation evidence"):
        proof.verify()


def test_oversized_and_directory_evidence_rejected_without_reading(proof: _Evidence) -> None:
    path = proof.directory / "run.json"
    with path.open("wb") as stream:
        stream.truncate(11 * 1024 * 1024)
    with pytest.raises(ValueError, match="evaluation evidence"):
        proof.verify()
    path.unlink()
    path.mkdir()
    with pytest.raises(ValueError, match="evaluation evidence"):
        proof.verify()


def test_named_pipe_evidence_is_rejected_without_blocking(proof: _Evidence) -> None:
    path = proof.directory / "run.json"
    path.unlink()
    os.mkfifo(path)
    with pytest.raises(ValueError, match="evaluation evidence"):
        proof.verify()


async def test_evaluation_freezes_caller_owned_suite_lists_before_first_await(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from browserops_agent import evaluation

    store = DemoStore(tmp_path / "source.sqlite3")
    store.close()
    suite = evaluation.EvaluationSuite.model_validate({
        "schema_version": 1,
        "cases": [{
            "split": "development", "tags": ["original"],
            "task": {
                "task_id": "mutable-suite", "instruction": "Read CUST-0005.",
                "goal": {"kind": "customer_lookup", "customer_id": "CUST-0005"},
            },
        }],
    })

    async def interrupted_setup(_case, record, _gateway, **_kwargs) -> None:
        # Mutate caller-owned lists after the evaluator has serialized its plan.
        suite.cases[0].tags.append("modified_after_schedule")
        suite.cases.append(suite.cases[0])
        record.update(status="setup_error", error_code="browser_setup_failed")

    monkeypatch.setattr(evaluation, "_run_case", interrupted_setup)
    output = tmp_path / "evaluation"
    report = await evaluation.evaluate(
        suite, FixtureGateway(), provider="fixture", origin="http://127.0.0.1:9999",
        database_path=Path(store.db_path), output=output,
    )
    assert len(suite.cases) == 2  # The attempted caller mutation actually happened.
    assert report["unique_tasks"] == report["planned_runs"] == report["total"] == 1
    assert report["runs"][0]["tags"] == ["original"]
    saved = json.loads((output / "suite.json").read_text())
    assert len(saved["cases"]) == 1 and saved["cases"][0]["tags"] == ["original"]
    assert list(report["tasks"]) == ["mutable-suite"]


def test_observation_assembly_requires_an_explicit_finish_and_matching_mode(tmp_path):
    evidence = _create_evidence(tmp_path, screenshot=False)

    def choose(events):
        events[0]["payload"]["decision_mode"] = "select"
        events[-3]["payload"] = {"action": {"name": "finish"}}

    evidence.rewrite(choose)
    args = (evidence.directory, evidence.task, evidence.limits, evidence.result)
    verify_evaluation_result(*args, decision_mode="select")
    with pytest.raises(ValueError):
        evidence.verify()

    def smuggle_rows(events):
        events[-3]["payload"]["action"]["answer"] = evidence.result["answer"]

    evidence.rewrite(smuggle_rows)
    with pytest.raises(ValueError):
        verify_evaluation_result(*args, decision_mode="select")
