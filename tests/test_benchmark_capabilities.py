"""The fault harness must measure real lease authority, not residual token TTL."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest

from browserops_agent.benchmarks.common import BenchmarkFailure
from browserops_agent.benchmarks.faults import (
    _capabilities,
    _capability_row,
    _original_lease_ended,
    _probe_capability,
)
from browserops_agent.benchmarks.workspace import BenchmarkWorkspace, RequestGate
from browserops_agent.contracts import AgentTask


def _scope(headers: list[tuple[bytes, bytes]], path: str = "/crm/customers/CUST-0005") -> dict:
    return {"type": "http", "method": "GET", "path": path, "headers": headers}


async def _no_response(_message) -> None:
    raise AssertionError("released gate must not send a response")


async def test_gate_transfers_only_first_request_token_and_never_replaces_it() -> None:
    gate = RequestGate()
    reached = gate.arm("/crm/customers/CUST-0005")
    first_token, replacement_token = "bow_" + "a" * 43, "bow_" + "b" * 43
    # A workspace handshake does not arm or capture the business-read gate.
    assert await gate.wait(
        _scope([(b"authorization", ("Bearer " + first_token).encode())], "/api/workspace"),
        _no_response,
    )
    assert gate.take_service_token() is None and not reached.is_set()
    first = asyncio.create_task(
        gate.wait(
            _scope([(b"authorization", ("Bearer " + first_token).encode())]), _no_response
        )
    )
    second = None
    try:
        assert await asyncio.to_thread(reached.wait, 1)
        assert gate.take_service_token() == first_token
        second = asyncio.create_task(
            gate.wait(
                _scope([(b"authorization", ("Bearer " + replacement_token).encode())]),
                _no_response,
            )
        )
        await asyncio.sleep(0)
        assert gate.take_service_token() is None
        assert first_token not in repr(gate) and replacement_token not in repr(gate)
    finally:
        gate.release()
        assert await asyncio.wait_for(first, 1)
        if second is not None:
            assert await asyncio.wait_for(second, 1)
    gate.arm("/tickets")
    gate.release()
    assert gate.take_service_token() is None


@pytest.mark.parametrize(
    "headers",
    [
        [],
        [(b"authorization", b"Bearer invalid")],
        [(b"authorization", b"Bearer bow_" + b"a" * 43)] * 2,
    ],
)
async def test_gate_never_captures_malformed_or_ambiguous_credentials(headers) -> None:
    gate = RequestGate()
    reached = gate.arm("/crm/customers/CUST-0005")
    task = asyncio.create_task(gate.wait(_scope(headers), _no_response))
    try:
        assert await asyncio.to_thread(reached.wait, 1)
        assert gate.take_service_token() is None
    finally:
        gate.release()
        assert await asyncio.wait_for(task, 1)


def _fake_workspace():
    return SimpleNamespace(
        origin="http://benchmark.test",
        context=SimpleNamespace(id="benchmark", name="Benchmark", data_binding="binding-1"),
    )


@pytest.mark.parametrize("status", [200, 401])
async def test_http_probe_checks_workspace_and_exposes_only_status(status: int) -> None:
    workspace = _fake_workspace()
    token = "bow_" + "a" * 43

    def reply(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET" and request.url.path == "/api/workspace"
        assert request.headers["Authorization"] == "Bearer " + token
        assert request.headers["X-Workspace-ID"] == "benchmark"
        body = (
            {"id": "benchmark", "name": "Benchmark", "data_binding": "binding-1"}
            if status == 200
            else {"detail": "invalid service credentials"}
        )
        return httpx.Response(status, json=body)

    result = await _probe_capability(workspace, token, transport=httpx.MockTransport(reply))
    assert result == status
    assert token not in json.dumps({"result": result})


@pytest.mark.parametrize(
    ("status", "body", "code"),
    [
        (200, {"id": "other"}, "fault_capability_workspace_mismatch"),
        (401, {"detail": "denied", "business": [1]}, "fault_capability_unexpected_response"),
        (403, {"detail": "denied"}, "fault_capability_unexpected_response"),
        (500, {"detail": "failure"}, "fault_capability_unexpected_response"),
        (200, {"detail": "x" * 16_385}, "fault_capability_response_too_large"),
    ],
)
async def test_http_probe_rejects_unexpected_binding_status_and_oversized_responses(
    status: int, body: dict, code: str
) -> None:
    def reply(_request):
        return httpx.Response(status, json=body)

    with pytest.raises(BenchmarkFailure) as error:
        await _probe_capability(
            _fake_workspace(), "bow_" + "a" * 43, transport=httpx.MockTransport(reply)
        )
    assert error.value.code == code


async def test_http_probe_discards_network_error_text_containing_credentials() -> None:
    token = "bow_" + "a" * 43

    def broken(request):
        raise httpx.ConnectError("sensitive request " + token, request=request)

    with pytest.raises(BenchmarkFailure) as error:
        await _probe_capability(_fake_workspace(), token, transport=httpx.MockTransport(broken))
    assert error.value.code == "fault_capability_probe_unavailable"
    assert token not in str(error.value)


async def test_real_http_probe_distinguishes_ttl_rows_from_expired_and_cancelled_leases() -> None:
    with BenchmarkWorkspace() as workspace:
        task = AgentTask.model_validate(
            {
                "task_id": "CAPABILITY-HTTP-001",
                "instruction": "Read customer CUST-0005.",
                "goal": {"kind": "customer_lookup", "customer_id": "CUST-0005"},
            }
        )
        run_id = "RUN-CAPABILITY-HTTP-001"
        workspace.enqueue(task, run_id)
        first = workspace.context.store.claim_next_agent_run(
            run_id, worker_id="first", lease_seconds=1
        )
        assert first is not None
        token = workspace.identity.issue_service_token(
            workspace.context.id,
            workspace.actor["id"],
            ttl_seconds=60,
            context=workspace.context,
            run=first,
        )
        assert await _probe_capability(workspace, token) == 200
        assert not _original_lease_ended(workspace, run_id)
        deadline = asyncio.get_running_loop().time() + 3
        while await _probe_capability(workspace, token) == 200:
            assert asyncio.get_running_loop().time() < deadline
            await asyncio.sleep(0.025)
        # No worker, cleanup, queue recovery or time rewrite has run: denial is
        # caused by natural lease expiry while the original token row still exists.
        assert workspace.get_run(run_id)["status"] == "running"
        assert _original_lease_ended(workspace, run_id)
        assert _capability_row(workspace, token)["ttl_live"] is True
        assert _capabilities(workspace)["stored_rows"] == 1
        assert _capabilities(workspace)["ttl_live_rows"] == 1
        assert "active_rows" not in _capabilities(workspace)
        second = workspace.context.store.claim_next_agent_run(
            run_id, worker_id="second", lease_seconds=30
        )
        assert second is not None and second["attempt_count"] == 2
        replacement = workspace.identity.issue_service_token(
            workspace.context.id,
            workspace.actor["id"],
            context=workspace.context,
            run=second,
        )
        assert await _probe_capability(workspace, replacement) == 200
        assert await _probe_capability(workspace, token) == 401
        workspace.context.store.request_agent_run_cancel(run_id)
        assert await _probe_capability(workspace, replacement) == 401
        assert _capability_row(workspace, replacement)["ttl_live"] is True
        assert _capabilities(workspace)["stored_rows"] == 2
        assert workspace.business_sha256() == workspace.baseline_sha256
