"""FastAPI application for the BrowserOps CRM and support operations demo."""

from __future__ import annotations

import json
import os
import uuid
from pathlib import Path
from typing import Annotated, Literal

from fastapi import FastAPI, Header, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from browserops_agent.contracts import AgentTask

from .store import store

app = FastAPI(
    title="BrowserOps CRM Operations Demo",
    version="0.2.0",
    description=(
        "A deterministic demo for customer worklists, support-ticket context, "
        "approval-bound follow-up creation, and independent verification."
    ),
)

STATIC_DIR = Path(__file__).parent / "static"
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


class FollowupProposal(BaseModel):
    customer_id: str = Field(min_length=1)
    title: str = Field(min_length=3, max_length=160)
    reason: str = Field(min_length=3, max_length=1000)
    created_by: str = Field(default="demo-user", min_length=1, max_length=80)


class ApprovalDecision(BaseModel):
    approver: str = Field(min_length=1, max_length=80)


class AgentRunSubmission(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task: AgentTask
    provider: Literal["fixture", "compatible"] = "fixture"


def _public_agent_run(record: dict[str, object]) -> dict[str, object]:
    result = record.get("result_json")
    return {
        "id": record["id"],
        "task_id": record["task_id"],
        "task": json.loads(str(record["task_json"])),
        "provider": record["provider"],
        "status": record["status"],
        "created_at": record["created_at"],
        "started_at": record["started_at"],
        "finished_at": record["finished_at"],
        "result": json.loads(str(result)) if result else None,
        "error_code": record["error_code"],
        "attempt_count": record["attempt_count"],
        "max_attempts": record["max_attempts"],
        "last_heartbeat_at": record["last_heartbeat_at"],
        "lease_expires_at": record["lease_expires_at"],
        "cancel_requested_at": record["cancel_requested_at"],
    }


def _allowed_agent_providers() -> list[str]:
    providers = ["fixture"]
    if os.getenv("BROWSEROPS_AGENT_ALLOW_COMPATIBLE") == "1":
        providers.append("compatible")
    return providers


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "service": "browserops-demo-saas"}


@app.get("/api/summary")
def summary() -> dict[str, int]:
    customers = store.list_customers()
    tickets = store.list_tickets()
    approvals = store.list_approvals()
    followups = store.list_followups()
    return {
        "customers": len(customers),
        "high_priority_customers": sum(
            1 for customer in customers if customer["priority"] == "high"
        ),
        "open_tickets": sum(1 for ticket in tickets if ticket["status"] == "open"),
        "pending_approvals": sum(
            1 for approval in approvals if approval["status"] == "pending"
        ),
        "followups": len(followups),
    }


@app.post("/api/agent/runs", status_code=202)
def enqueue_agent_run(
    payload: AgentRunSubmission,
    idempotency_key: Annotated[
        str, Header(alias="Idempotency-Key", min_length=8, max_length=128)
    ],
) -> dict[str, object]:
    if payload.provider not in _allowed_agent_providers():
        raise HTTPException(status_code=403, detail="compatible provider is not enabled")
    task_json = payload.task.model_dump_json()
    run_id = f"RUN-{uuid.uuid4().hex[:16].upper()}"
    try:
        record, created = store.create_agent_run(
            run_id=run_id,
            task_id=payload.task.task_id,
            task_json=task_json,
            provider=payload.provider,
            idempotency_key=idempotency_key,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"run": _public_agent_run(record), "created": created}


@app.get("/api/agent/runs")
def list_agent_runs(
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
) -> dict[str, object]:
    records = store.list_agent_runs(limit)
    return {
        "items": [_public_agent_run(record) for record in records],
        "count": len(records),
        "allowed_providers": _allowed_agent_providers(),
    }


@app.get("/api/agent/runs/{run_id}")
def get_agent_run(run_id: str) -> dict[str, object]:
    record = store.get_agent_run(run_id)
    if record is None:
        raise HTTPException(status_code=404, detail="agent run not found")
    return {"run": _public_agent_run(record)}


@app.post("/api/agent/runs/{run_id}/cancel")
def cancel_agent_run(run_id: str) -> dict[str, object]:
    record = store.request_agent_run_cancel(run_id)
    if record is None:
        raise HTTPException(status_code=404, detail="agent run not found")
    return {"run": _public_agent_run(record)}


@app.get("/api/agent/runs/{run_id}/events")
def agent_run_events(run_id: str) -> dict[str, object]:
    if store.get_agent_run(run_id) is None:
        raise HTTPException(status_code=404, detail="agent run not found")
    # Only stable lifecycle metadata crosses the API boundary. Ownership tokens,
    # filesystem paths, and provider credentials are never part of this response.
    events = [
        {key: event[key] for key in ("kind", "attempt_count", "created_at", "code")}
        for event in store.list_agent_run_events(run_id)
    ]
    return {"items": events, "count": len(events)}


@app.get("/crm/customers")
def customers(
    priority: Annotated[str | None, Query()] = None,
    inactive_days: Annotated[int | None, Query(ge=0, le=365)] = None,
) -> dict[str, object]:
    if priority and priority not in {"low", "medium", "high"}:
        raise HTTPException(status_code=422, detail="invalid priority")
    rows = store.list_customers(priority=priority, inactive_days=inactive_days)
    return {"items": rows, "count": len(rows), "as_of": store.as_of_date.isoformat()}


@app.get("/crm/customers/{customer_id}")
def customer(customer_id: str) -> dict[str, object]:
    row = store.get_customer(customer_id)
    if row is None:
        raise HTTPException(status_code=404, detail="customer not found")
    return {"customer": row, "tickets": store.list_tickets(customer_id=customer_id)}


@app.get("/tickets")
def tickets(
    status: Annotated[str | None, Query()] = None,
    customer_id: Annotated[str | None, Query()] = None,
) -> dict[str, object]:
    if status and status not in {"open", "closed"}:
        raise HTTPException(status_code=422, detail="invalid ticket status")
    rows = store.list_tickets(status=status, customer_id=customer_id)
    return {"items": rows, "count": len(rows)}


@app.get("/followups")
def followups() -> dict[str, object]:
    rows = store.list_followups()
    return {"items": rows, "count": len(rows)}


@app.post("/approvals", status_code=201)
def create_approval(
    payload: FollowupProposal,
    idempotency_key: Annotated[
        str, Header(alias="Idempotency-Key", min_length=8, max_length=128)
    ],
) -> dict[str, object]:
    try:
        approval, created = store.create_approval(
            customer_id=payload.customer_id,
            title=payload.title,
            reason=payload.reason,
            idempotency_key=idempotency_key,
            created_by=payload.created_by,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="customer not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"approval": approval, "created": created}


@app.get("/approvals")
def approvals(
    status: Annotated[str | None, Query()] = None,
) -> dict[str, object]:
    if status and status not in {"pending", "approved", "rejected"}:
        raise HTTPException(status_code=422, detail="invalid approval status")
    rows = store.list_approvals(status=status)
    return {"items": rows, "count": len(rows)}


@app.post("/approvals/{approval_id}/approve")
def approve(
    approval_id: str, decision: ApprovalDecision
) -> dict[str, object]:
    try:
        approval, followup, created = store.approve_approval(
            approval_id, decision.approver
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="approval not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    verified = store.verify_followup(
        followup["id"], approval["customer_id"], approval["title"]
    )
    return {
        "approval": approval,
        "followup": followup,
        "created": created,
        "verified": verified,
        "verification_status": "verified" if verified else "failed",
    }


@app.post("/approvals/{approval_id}/reject")
def reject(
    approval_id: str, decision: ApprovalDecision
) -> dict[str, object]:
    try:
        approval, changed = store.reject_approval(
            approval_id, decision.approver
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="approval not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"approval": approval, "changed": changed}


@app.get("/api/health")
def api_health() -> dict[str, str]:
    return {"status": "ok", "service": "browserops-demo-api"}
