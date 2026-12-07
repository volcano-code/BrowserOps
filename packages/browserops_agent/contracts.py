"""Strict task, tool and answer contracts. Models never receive grader answers."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

CustomerId = Annotated[str, Field(pattern=r"^CUST-[0-9]{4}$")]
Priority = Literal["low", "medium", "high"]
TicketStatus = Literal["open", "closed"]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class CustomerLookupGoal(StrictModel):
    kind: Literal["customer_lookup"] = "customer_lookup"
    customer_id: CustomerId


class CustomerSegmentGoal(StrictModel):
    kind: Literal["customer_segment"] = "customer_segment"
    priority: Priority | None = None
    inactive_days: int | None = Field(default=None, ge=0, le=365)


class TicketLookupGoal(StrictModel):
    kind: Literal["ticket_lookup"] = "ticket_lookup"
    customer_id: CustomerId | None = None
    status: TicketStatus | None = "open"


class CustomerSupportOverviewGoal(StrictModel):
    kind: Literal["customer_support_overview"] = "customer_support_overview"
    customer_id: CustomerId


class CustomerFollowupCandidatesGoal(StrictModel):
    kind: Literal["customer_followup_candidates"] = "customer_followup_candidates"
    priority: Priority | None = None
    inactive_days: int = Field(default=14, ge=0, le=365)
    min_open_tickets: int = Field(default=1, ge=1, le=60)
    high_priority_only: bool = False


Goal = Annotated[
    CustomerLookupGoal
    | CustomerSegmentGoal
    | TicketLookupGoal
    | CustomerSupportOverviewGoal
    | CustomerFollowupCandidatesGoal,
    Field(discriminator="kind"),
]


class AgentTask(StrictModel):
    task_id: str = Field(min_length=1, max_length=100, pattern=r"^[A-Za-z0-9_-]+$")
    instruction: str = Field(min_length=1, max_length=4000)
    goal: Goal


class CustomerRow(StrictModel):
    id: CustomerId
    name: str = Field(max_length=500)
    email: str = Field(max_length=500)
    priority: Priority
    status: Literal["active", "inactive"]
    owner: str = Field(max_length=200)
    last_contact: str = Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")


class TicketRow(StrictModel):
    id: str = Field(pattern=r"^TKT-[0-9]{4}$")
    customer_id: CustomerId
    title: str = Field(max_length=2000)
    priority: Literal["high", "normal"]
    status: TicketStatus
    created_at: str = Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")


class AgentAnswer(StrictModel):
    rows: list[CustomerRow | TicketRow] = Field(max_length=200)
    as_of: str | None = Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")


class FindCustomers(StrictModel):
    name: Literal["crm.find_customers"]
    priority: Priority | None
    inactive_days: int | None = Field(ge=0, le=365)


class GetCustomer(StrictModel):
    name: Literal["crm.get_customer"]
    customer_id: CustomerId


class FindTickets(StrictModel):
    name: Literal["support.find_tickets"]
    customer_id: CustomerId | None
    status: TicketStatus | None


class Observe(StrictModel):
    name: Literal["browser.observe"]


class Screenshot(StrictModel):
    name: Literal["browser.screenshot"]


class Finish(StrictModel):
    name: Literal["finish"]
    answer: AgentAnswer


ToolAction = FindCustomers | GetCustomer | FindTickets | Observe | Screenshot


class AgentDecision(StrictModel):
    action: Annotated[ToolAction | Finish, Field(discriminator="name")]


class RunLimits(StrictModel):
    max_steps: int = Field(default=8, ge=1, le=50)
    timeout_seconds: float = Field(default=90.0, gt=0, le=600, allow_inf_nan=False)
    max_context_chars: int = Field(default=96_000, ge=4000, le=500_000)
    max_observations: int = Field(default=6, ge=1, le=20)
    max_output_tokens: int = Field(default=8192, ge=128, le=32_768)
    max_reported_tokens: int = Field(default=50_000, ge=128, le=1_000_000)
