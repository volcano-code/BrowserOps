"""A scoped follow-up or pronoun must not silently become a workspace-wide read."""

import json

import pytest

from browserops_agent.gateway import ModelReply
from browserops_agent.intent import parse_intent


class Proposal:
    def __init__(self, goal):
        self.goal = goal

    async def complete(self, request):
        return ModelReply(
            json.dumps(dict(action="execute", goal=self.goal, message="", missing_fields=[])),
            "fixture",
        )


def lookup(customer=None):
    return Proposal(dict(kind="ticket_lookup", customer_id=customer, status="open"))


def followup(priority="high", high=True):
    return Proposal(
        dict(
            kind="customer_followup_candidates",
            priority=priority,
            high_priority_only=high,
            min_open_tickets=1,
            inactive_days=22,
        )
    )


@pytest.mark.parametrize(
    "text",
    [
        "把他名下还没关闭的工单发给我看看。",
        "她的未结工单呢？",
        "给出这位客户的工单",
        "看一下该客户名下所有工单",
        "上一个客户的工单",
    ],
)
async def test_reference_needs_customer(text):
    result = await parse_intent(text, lookup())
    assert result.action == "clarify" and result.goal is None
    assert result.missing_fields == ["customer_id"]


@pytest.mark.parametrize(
    "text", ["全部客户的未结工单", "查其他客户的未结工单", "每位客户名下的工单", "全部未结工单"]
)
async def test_general_scope_still_valid(text):
    result = await parse_intent(text, lookup())
    assert result.action == "execute"


async def test_clarification_binds():
    result = await parse_intent("查他的工单", lookup("CUST-4101"), clarification="CUST-4101")
    assert result.goal.customer_id == "CUST-4101"


@pytest.mark.parametrize(
    "text",
    [
        "只给我恰有四张未结工单的人，多一张也不行。",
        "找正好有 3 张未结工单的客户。",
        "工单未结数量少于两张的客户",
    ],
)
async def test_unsupported_cardinality(text):
    assert (await parse_intent(text, followup())).action == "unsupported"


async def test_ticket_only_high_no_customer_filter():
    result = await parse_intent(
        "返回有未结工单、已经22天或更久没有联系的客户，只计高优先级工单。", followup()
    )
    assert result.goal.priority is None and result.goal.high_priority_only
    assert result.priority_adjustment == {"proposed": "high", "applied": None}


@pytest.mark.parametrize(
    "text",
    [
        "高优先级客户只算高优先级工单",
        "客户级别为高，只计高优先级工单",
        "只统计高优先级客户的高优先级工单",
    ],
)
async def test_keep_customer_tier(text):
    assert (await parse_intent(text, followup())).goal.priority == "high"


@pytest.mark.parametrize(
    "text",
    [
        "找未结工单不少于四张的客户。",
        "恰好一个客户的工单需要我查，客户编号 CUST-4101。",
    ],
)
async def test_supported_lower_bound_or_unrelated_count(text):
    proposal = lookup("CUST-4101") if "CUST" in text else followup()
    assert (await parse_intent(text, proposal)).action == "execute"
