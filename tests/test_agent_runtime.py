"""Adversarial orchestration tests without a paid model or browser dependency."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

from browserops_agent.contracts import (
    AgentTask,
    CustomerLookupGoal,
    CustomerSegmentGoal,
    RunLimits,
    TicketLookupGoal,
    ToolAction,
)
from browserops_agent.gateway import (
    GatewayConfig,
    GatewayError,
    ModelReply,
    ModelRequest,
    ModelUsage,
    OpenAICompatibleGateway,
)
from browserops_agent.grader import DemoReadOnlyGrader
from browserops_agent.runtime import ReadOnlyAgent
from browserops_agent.tools import ToolExecutionError
from browserops_agent.trace import RunJournal, verify_journal
from browserops_demo.store import DemoStore


class FakeSession:
    def __init__(self) -> None:
        self.blocked_requests: list[dict[str, str]] = []

    def evidence_json(self) -> str:
        return "[]"


class FakeTools:
    def __init__(self, *results: dict[str, object] | Exception) -> None:
        self.session = FakeSession()
        self.results = iter(results)
        self.calls: list[ToolAction] = []

    async def execute(self, action: ToolAction) -> dict[str, object]:
        self.calls.append(action)
        result = next(self.results)
        if isinstance(result, Exception):
            raise result
        return result


class ScriptedGateway:
    """The fixture emits decisions; it cannot access the grader's database."""

    def __init__(
        self,
        *responses: str | dict[str, object] | Exception,
        usage: ModelUsage | None = None,
    ) -> None:
        self.responses = iter(responses)
        self.requests: list[ModelRequest] = []
        self.usage = usage if usage is not None else ModelUsage()

    async def complete(self, request: ModelRequest) -> ModelReply:
        self.requests.append(request)
        response = next(self.responses)
        if isinstance(response, Exception):
            raise response
        content = response if isinstance(response, str) else json.dumps(response)
        return ModelReply(content=content, model="offline-runtime-fixture", usage=self.usage)


class WaitingGateway:
    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.cancelled = False

    async def complete(self, request: ModelRequest) -> ModelReply:
        self.started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            self.cancelled = True
            raise
        raise AssertionError("waiting provider must be cancelled")


@pytest.fixture
def runtime_store(tmp_path: Path) -> Iterator[DemoStore]:
    store = DemoStore(tmp_path / "runtime.sqlite3")
    try:
        yield store
    finally:
        store.close()


def lookup_task(customer_id: str = "CUST-0005") -> AgentTask:
    return AgentTask(
        task_id="RUNTIME-LOOKUP",
        instruction=f"Read the complete record for {customer_id}.",
        goal=CustomerLookupGoal(customer_id=customer_id),
    )


def action(name: str, **parameters: object) -> dict[str, object]:
    return {"action": {"name": name, **parameters}}


def finish(rows: list[dict[str, object]], as_of: str | None = None) -> dict[str, object]:
    return action("finish", answer={"rows": rows, "as_of": as_of})


def record(store: DemoStore, customer_id: str = "CUST-0005") -> dict[str, object]:
    customer = store.get_customer(customer_id)
    assert customer is not None
    return customer


def terminal_artifact(directory: Path, expected_status: str) -> dict[str, object]:
    result = json.loads((directory / "run.json").read_text(encoding="utf-8"))
    events = verify_journal(directory / "events.jsonl")
    assert result["status"] == expected_status
    assert result["trace_sha256"] == events[-1]["sha256"]
    assert events[-1]["payload"]["status"] == expected_status
    assert json.loads((directory / "browser-evidence.json").read_text()) == []
    assert json.loads((directory / "blocked-requests.json").read_text()) == []
    return result


async def test_verified_completion_never_sends_trusted_snapshot_answers_to_model(
    tmp_path: Path, runtime_store: DemoStore
) -> None:
    private_marker = "GRADER_ONLY_OWNER_3720bfaab7f7"
    with sqlite3.connect(runtime_store.db_path) as connection:
        connection.execute(
            "UPDATE customers SET owner = ? WHERE id = ?", (private_marker, "CUST-0001")
        )
    customer = record(runtime_store)
    gateway = ScriptedGateway(
        action("crm.get_customer", customer_id="CUST-0005"),
        finish([customer]),
        usage=ModelUsage(input_tokens=10, output_tokens=5, cost_usd=0.002),
    )
    tools = FakeTools({"rows": [customer], "as_of": None})
    directory = tmp_path / "run"

    result = await ReadOnlyAgent(gateway).run(
        lookup_task(), tools, artifact_dir=directory,
        grader=DemoReadOnlyGrader(runtime_store.db_path),
    )

    assert result.status == "verified"
    assert result.grade is not None and result.grade.passed
    assert result.model_calls == 2 and result.tools_executed == 1
    assert result.usage_complete
    assert result.input_tokens == 20 and result.output_tokens == 10
    assert result.cost_usd == pytest.approx(0.004)
    for request in gateway.requests:
        serialized = json.dumps({"messages": request.messages, "schema": request.response_schema})
        assert private_marker not in serialized
        assert "before_sha256" not in serialized
    assert "UNTRUSTED_TOOL_DATA_JSON" in gateway.requests[1].messages[-1]["content"]
    terminal_artifact(directory, "verified")


async def test_truthful_answer_after_unrelated_lookup_is_not_verified(
    tmp_path: Path, runtime_store: DemoStore
) -> None:
    gateway = ScriptedGateway(
        action("crm.get_customer", customer_id="CUST-0001"), finish([record(runtime_store)])
    )
    tools = FakeTools({"rows": [record(runtime_store, "CUST-0001")], "as_of": None})
    result = await ReadOnlyAgent(gateway).run(
        lookup_task(), tools, artifact_dir=tmp_path / "run",
        grader=DemoReadOnlyGrader(runtime_store.db_path),
    )
    assert result.status == "invalid_completion"
    assert result.error_code == "finish_without_relevant_observation"
    assert result.grade is None


async def test_true_empty_answer_after_unrelated_lookup_is_not_verified(
    tmp_path: Path, runtime_store: DemoStore
) -> None:
    task = AgentTask(
        task_id="EMPTY-TICKETS",
        instruction="Find open tickets for CUST-0100.",
        goal=TicketLookupGoal(customer_id="CUST-0100", status="open"),
    )
    gateway = ScriptedGateway(action("crm.get_customer", customer_id="CUST-0005"), finish([]))
    tools = FakeTools({"rows": [record(runtime_store)], "as_of": None})
    result = await ReadOnlyAgent(gateway).run(
        task, tools, artifact_dir=tmp_path / "run",
        grader=DemoReadOnlyGrader(runtime_store.db_path),
    )
    assert result.status == "invalid_completion"
    assert result.error_code == "finish_without_relevant_observation"


async def test_empty_answer_requires_a_successful_relevant_query(
    tmp_path: Path, runtime_store: DemoStore
) -> None:
    task = lookup_task("CUST-9999")
    gateway = ScriptedGateway(action("crm.get_customer", customer_id="CUST-9999"), finish([]))
    result = await ReadOnlyAgent(gateway).run(
        task, FakeTools({"rows": [], "as_of": None}), artifact_dir=tmp_path / "run",
        grader=DemoReadOnlyGrader(runtime_store.db_path),
    )
    assert result.status == "verified"
    assert result.grade is not None and result.grade.expected_count == 0


@pytest.mark.parametrize("change", ["forged_field", "duplicate"])
async def test_final_rows_must_be_grounded_without_duplicate_records(
    tmp_path: Path, runtime_store: DemoStore, change: str
) -> None:
    customer = record(runtime_store)
    rows = [{**customer, "owner": "invented-owner"}] if change == "forged_field" else [
        dict(customer), dict(customer)
    ]
    gateway = ScriptedGateway(action("crm.get_customer", customer_id="CUST-0005"), finish(rows))
    result = await ReadOnlyAgent(gateway).run(
        lookup_task(), FakeTools({"rows": [customer], "as_of": None}),
        artifact_dir=tmp_path / "run", grader=DemoReadOnlyGrader(runtime_store.db_path),
    )
    assert result.status == "invalid_completion"
    assert result.error_code == "answer_not_grounded"
    assert result.grade is None


async def test_subset_of_grounded_rows_fails_independent_completeness_check(
    tmp_path: Path, runtime_store: DemoStore
) -> None:
    task = AgentTask(
        task_id="COMPLETE-SEGMENT",
        instruction="Find every high priority customer inactive for at least 14 days.",
        goal=CustomerSegmentGoal(priority="high", inactive_days=14),
    )
    customers = runtime_store.list_customers(priority="high", inactive_days=14)
    gateway = ScriptedGateway(
        action("crm.find_customers", priority="high", inactive_days=14),
        finish(customers[:1], "2026-11-30"),
    )
    result = await ReadOnlyAgent(gateway).run(
        task, FakeTools({"rows": customers, "as_of": "2026-11-30"}),
        artifact_dir=tmp_path / "run", grader=DemoReadOnlyGrader(runtime_store.db_path),
    )
    assert result.status == "verification_failed"
    assert result.grade is not None and result.grade.missing_count == len(customers) - 1


async def test_model_copying_a_false_observation_still_fails_database_verification(
    tmp_path: Path, runtime_store: DemoStore
) -> None:
    forged = {**record(runtime_store), "owner": "untrusted-page-forgery"}
    gateway = ScriptedGateway(
        action("crm.get_customer", customer_id="CUST-0005"), finish([forged])
    )
    result = await ReadOnlyAgent(gateway).run(
        lookup_task(), FakeTools({"rows": [forged], "as_of": None}),
        artifact_dir=tmp_path / "run", grader=DemoReadOnlyGrader(runtime_store.db_path),
    )
    assert result.status == "verification_failed"
    assert result.grade is not None and "answer_mismatch" in result.grade.codes


async def test_broader_query_can_support_a_narrower_answer(
    tmp_path: Path, runtime_store: DemoStore
) -> None:
    gateway = ScriptedGateway(
        action("crm.find_customers", priority=None, inactive_days=None),
        finish([record(runtime_store)]),
    )
    result = await ReadOnlyAgent(gateway).run(
        lookup_task(),
        FakeTools({"rows": runtime_store.list_customers(), "as_of": "2026-11-30"}),
        artifact_dir=tmp_path / "run", grader=DemoReadOnlyGrader(runtime_store.db_path),
    )
    assert result.status == "verified"


async def test_narrower_query_cannot_establish_a_complete_broader_segment(
    tmp_path: Path, runtime_store: DemoStore
) -> None:
    task = AgentTask(
        task_id="NARROW-SCOPE",
        instruction="Find every high priority customer inactive for at least 14 days.",
        goal=CustomerSegmentGoal(priority="high", inactive_days=14),
    )
    customers = runtime_store.list_customers(priority="high", inactive_days=30)
    gateway = ScriptedGateway(
        action("crm.find_customers", priority="high", inactive_days=30),
        finish(customers, "2026-11-30"),
    )
    result = await ReadOnlyAgent(gateway).run(
        task, FakeTools({"rows": customers, "as_of": "2026-11-30"}),
        artifact_dir=tmp_path / "run", grader=DemoReadOnlyGrader(runtime_store.db_path),
    )
    assert result.status == "invalid_completion"
    assert result.error_code == "finish_without_relevant_observation"


@pytest.mark.parametrize(
    "response",
    [
        action("crm.delete_customer", customer_id="CUST-0005"),
        action("crm.get_customer", customer_id="CUST-0005", arbitrary_js="deleteAll()"),
        '{"action":{"name":"browser.observe","name":"browser.screenshot"}}',
        '{"action":{"name":"browser.observe"},"action":{"name":"browser.observe"}}',
        '{"action":',
        '```json\n{"action":{"name":"browser.observe"}}\n```',
        '{"action":{"name":"crm.find_customers","priority":null,"inactive_days":true}}',
    ],
)
async def test_invalid_decisions_execute_no_tools(tmp_path: Path, response: object) -> None:
    gateway = ScriptedGateway(response)
    tools = FakeTools()
    result = await ReadOnlyAgent(gateway).run(
        lookup_task(), tools, artifact_dir=tmp_path / "run"
    )
    assert result.status == "invalid_response"
    assert result.model_calls == 1 and result.tools_executed == 0
    assert tools.calls == []
    terminal_artifact(tmp_path / "run", "invalid_response")


async def test_finishing_without_relevant_observation_is_rejected(tmp_path: Path) -> None:
    result = await ReadOnlyAgent(ScriptedGateway(finish([]))).run(
        lookup_task(), FakeTools(), artifact_dir=tmp_path / "run"
    )
    assert result.status == "invalid_completion"
    assert result.error_code == "finish_without_relevant_observation"


async def test_no_grader_or_usage_is_reported_as_unknown_not_verified_or_free(
    tmp_path: Path, runtime_store: DemoStore
) -> None:
    customer = record(runtime_store)
    gateway = ScriptedGateway(
        action("crm.get_customer", customer_id="CUST-0005"), finish([customer])
    )
    result = await ReadOnlyAgent(gateway).run(
        lookup_task(), FakeTools({"rows": [customer], "as_of": None}),
        artifact_dir=tmp_path / "run",
    )
    assert result.status == "completed_unverified"
    assert result.grade is None
    assert not result.usage_complete
    assert result.input_tokens is result.output_tokens is result.cost_usd is None


@pytest.mark.parametrize(("cap", "remaining", "expected"), [
    (64, 50_000, 64), (512, 50_000, 512), (20_000, 50_000, 8192), (512, 128, 128),
])
async def test_agent_respects_compatible_output_cap_and_remaining_tokens(
    tmp_path: Path, cap: int, remaining: int, expected: int,
) -> None:
    requests = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content)["max_completion_tokens"])
        return httpx.Response(200, json={
            "choices": [{"finish_reason": "stop", "message": {"content": "{}"}}],
        })

    config = GatewayConfig.from_env({
        "BROWSEROPS_MODEL_BASE_URL": "http://127.0.0.1:9/v1",
        "BROWSEROPS_MODEL_NAME": "offline",
        "BROWSEROPS_MODEL_MAX_OUTPUT_TOKENS": str(cap),
    })
    gateway = OpenAICompatibleGateway(config, transport=httpx.MockTransport(respond))
    result = await ReadOnlyAgent(gateway, RunLimits(max_reported_tokens=remaining)).run(
        lookup_task(), FakeTools(), artifact_dir=tmp_path / "run"
    )
    assert requests == [expected]
    assert result.status == "invalid_response"


async def test_reported_token_overrun_stops_before_a_tool_call(tmp_path: Path) -> None:
    gateway = ScriptedGateway(
        action("browser.observe"), usage=ModelUsage(input_tokens=120, output_tokens=20)
    )
    tools = FakeTools()
    result = await ReadOnlyAgent(gateway, RunLimits(max_reported_tokens=128)).run(
        lookup_task(), tools, artifact_dir=tmp_path / "run"
    )
    assert result.status == "token_limit"
    assert result.model_calls == 1 and result.tools_executed == 0
    assert tools.calls == []
    assert gateway.requests[0].max_output_tokens == 128
    assert result.input_tokens == 120 and result.output_tokens == 20


async def test_small_remaining_reported_budget_prevents_another_model_request(
    tmp_path: Path,
) -> None:
    gateway = ScriptedGateway(
        action("browser.observe"), usage=ModelUsage(input_tokens=80, output_tokens=30)
    )
    result = await ReadOnlyAgent(gateway, RunLimits(max_reported_tokens=200)).run(
        lookup_task(), FakeTools({"text": "an observation"}), artifact_dir=tmp_path / "run"
    )
    assert result.status == "token_limit"
    assert result.model_calls == 1 and result.tools_executed == 1


async def test_step_limit_and_repeated_action_stall_are_distinct(tmp_path: Path) -> None:
    observe = action("browser.observe")
    step_result = await ReadOnlyAgent(
        ScriptedGateway(observe), RunLimits(max_steps=1)
    ).run(lookup_task(), FakeTools({"text": "one"}), artifact_dir=tmp_path / "step")
    assert step_result.status == "step_limit"
    assert step_result.model_calls == step_result.tools_executed == 1

    stall_result = await ReadOnlyAgent(ScriptedGateway(observe, observe, observe)).run(
        lookup_task(), FakeTools({"text": "one"}, {"text": "two"}),
        artifact_dir=tmp_path / "stall",
    )
    assert stall_result.status == "stalled"
    assert stall_result.error_code == "repeated_identical_action"
    assert stall_result.model_calls == 3 and stall_result.tools_executed == 2


async def test_context_overflow_fails_without_silently_truncating_observation(
    tmp_path: Path,
) -> None:
    full_text = "PRESERVE_COMPLETE_OBSERVATION_" + "x" * 30_000
    gateway = ScriptedGateway(action("browser.observe"))
    result = await ReadOnlyAgent(gateway, RunLimits(max_context_chars=20_000)).run(
        lookup_task(), FakeTools({"text": full_text}), artifact_dir=tmp_path / "run"
    )
    assert result.status == "context_limit"
    assert result.model_calls == 1 and result.tools_executed == 1
    events = verify_journal(tmp_path / "run" / "events.jsonl")
    observation = next(event for event in events if event["event"] == "observation")
    assert observation["payload"]["result"]["text"] == full_text


async def test_deadline_cancels_pending_provider_and_persists_terminal_result(
    tmp_path: Path,
) -> None:
    gateway = WaitingGateway()
    directory = tmp_path / "run"
    result = await ReadOnlyAgent(gateway, RunLimits(timeout_seconds=0.05)).run(
        lookup_task(), FakeTools(), artifact_dir=directory
    )
    assert result.status == "time_limit"
    assert result.error_code == "run_deadline_exceeded"
    assert gateway.started.is_set() and gateway.cancelled
    assert result.model_calls == 1 and not result.usage_complete
    terminal_artifact(directory, "time_limit")


async def test_caller_cancellation_is_propagated_after_writing_terminal_journal(
    tmp_path: Path,
) -> None:
    gateway = WaitingGateway()
    directory = tmp_path / "run"
    running = asyncio.create_task(ReadOnlyAgent(gateway).run(
        lookup_task(), FakeTools(), artifact_dir=directory
    ))
    await asyncio.wait_for(gateway.started.wait(), timeout=1.0)
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running
    assert gateway.cancelled
    artifact = terminal_artifact(directory, "cancelled")
    assert artifact["error_code"] == "caller_cancelled"


@pytest.mark.parametrize(
    ("failure", "status", "code"),
    [
        (PermissionError("secret page URL"), "policy_blocked", "read_policy_denied"),
        (ToolExecutionError("secret page content"), "tool_error", "invalid_domain_observation"),
    ],
)
async def test_tool_failure_codes_do_not_echo_untrusted_exception_text(
    tmp_path: Path, failure: Exception, status: str, code: str
) -> None:
    directory = tmp_path / "run"
    result = await ReadOnlyAgent(ScriptedGateway(action("browser.observe"))).run(
        lookup_task(), FakeTools(failure), artifact_dir=directory
    )
    assert result.status == status and result.error_code == code
    assert "secret page" not in (directory / "events.jsonl").read_text()
    terminal_artifact(directory, status)


async def test_provider_failure_does_not_trigger_a_tool_or_retry(tmp_path: Path) -> None:
    gateway = ScriptedGateway(GatewayError("provider_http_error", status_code=503))
    tools = FakeTools()
    result = await ReadOnlyAgent(gateway).run(
        lookup_task(), tools, artifact_dir=tmp_path / "run"
    )
    assert result.status == "provider_error"
    assert result.error_code == "provider_http_error"
    assert len(gateway.requests) == 1 and tools.calls == []


@pytest.mark.parametrize("corruption", ["tamper", "reorder", "incomplete"])
def test_journal_replay_detects_changed_reordered_or_incomplete_events(
    tmp_path: Path, corruption: str
) -> None:
    journal = RunJournal(tmp_path / "journal")
    journal.append("run_started", {"task_id": "TRACE-TEST"})
    journal.append("observation", {"rows": []})
    journal.append("run_finished", {"status": "completed_unverified"})
    assert len(verify_journal(journal.path)) == 3
    lines = journal.path.read_text().splitlines()
    if corruption == "tamper":
        changed = json.loads(lines[1])
        changed["payload"]["rows"] = [{"id": "forged"}]
        lines[1] = json.dumps(changed)
    elif corruption == "reorder":
        lines[0], lines[1] = lines[1], lines[0]
    else:
        lines.pop()
    journal.path.write_text("\n".join(lines) + "\n")
    with pytest.raises(ValueError):
        verify_journal(journal.path)


async def test_selection_uses_rows_only_after_explicit_finish(tmp_path, runtime_store):
    gateway = ScriptedGateway(
        action("crm.get_customer", customer_id="CUST-0005"), action("finish"),
    )
    customer = record(runtime_store)
    tools = FakeTools({"rows": [customer], "as_of": None})
    result = await ReadOnlyAgent(gateway, decision_mode="select").run(
        lookup_task(), tools, artifact_dir=tmp_path / "case",
        grader=DemoReadOnlyGrader(runtime_store.db_path),
    )
    assert result.status == "verified" and result.model_calls == 2
    assert customer["email"] not in str(gateway.requests[-1].messages)
    assert result.answer.rows[0].email == customer["email"]
    events = verify_journal(tmp_path / "case/events.jsonl")
    assert events[0]["payload"]["decision_mode"] == "select"
    decisions = [e["payload"] for e in events if e["event"] == "decision"]
    assert decisions[-1] == {"action": {"name": "finish"}}


async def test_selection_does_not_synthesize_missing_reads(tmp_path):
    gateway = ScriptedGateway(action("finish"))
    result = await ReadOnlyAgent(gateway, decision_mode="select").run(
        lookup_task(), FakeTools(), artifact_dir=tmp_path / "missing",
    )
    assert result.status == "invalid_completion"
    assert result.error_code == "finish_without_relevant_observation"
    assert result.tools_executed == 0


@pytest.mark.parametrize("attempt", [
    action("crm.find_customers", priority="high", inactive_days=9),
    action("crm.find_customers", priority=None, inactive_days=0),
    action("support.find_tickets", customer_id=None, status=None),
    action("crm.get_customer", customer_id="CUST-0001"),
])
async def test_selector_rejects_wrong_filter_before_browser(tmp_path, attempt):
    task = AgentTask.model_validate({
        "task_id": "cross", "instruction": "优先级只看工单", "goal": {
            "kind": "customer_followup_candidates", "priority": None, "inactive_days": 9,
            "min_open_tickets": 1, "high_priority_only": True,
        },
    })
    tools = FakeTools(RuntimeError("unauthorized read"))
    gateway = ScriptedGateway(attempt)
    result = await ReadOnlyAgent(gateway, decision_mode="select").run(
        task, tools, artifact_dir=tmp_path / "case",
    )
    assert result.error_code == "selection_scope_mismatch"
    assert not tools.calls
    assert json.loads(gateway.requests[0].messages[-1]["content"])["choices"][0] == {
        "name": "crm.find_customers", "priority": None, "inactive_days": 9,
    }


async def test_completed_selection_is_not_dispatched_twice(tmp_path):
    pick = action("crm.get_customer", customer_id="CUST-0005")
    gateway = ScriptedGateway(pick, pick, action("finish"))
    tools = FakeTools({"rows": [], "as_of": None}, {"rows": [], "as_of": None})
    result = await ReadOnlyAgent(gateway, decision_mode="select").run(
        lookup_task(), tools, artifact_dir=tmp_path / "case",
    )
    assert len(tools.calls) == 1
    assert result.status == "policy_blocked" and result.error_code == "selection_already_read"
