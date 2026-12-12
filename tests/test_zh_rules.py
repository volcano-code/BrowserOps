"""The rule arm only consumes the user's words, without an ID or a reference goal."""
import pytest

from evals.intent_zh.rules import parse_rules


@pytest.mark.parametrize(("text", "kind", "fields"), [
    ("帮忙查一下 cust-0088 的档案", "customer_lookup", {"customer_id": "CUST-0088"}),
    ("CUST-0073 的资料及全部工单", "customer_support_overview", {"customer_id": "CUST-0073"}),
    ("CUST-0091 的工单，不要已结的", "ticket_lookup", {"status": "open"}),
    ("所有已关闭工单", "ticket_lookup", {"status": "closed", "customer_id": None}),
    ("所有客户的工单，全部状态", "ticket_lookup", {"status": None}),
    ("所有低优先级客户，不限联系时间", "customer_segment",
     {"priority": "low", "inactive_days": None}),
    ("中优先级客户，超过六周没联系", "customer_segment",
     {"priority": "medium", "inactive_days": 43}),
    ("至少二十一天未联系的客户", "customer_segment", {"inactive_days": 21}),
    ("高优先级客户，未结工单至少两张", "customer_followup_candidates",
     {"priority": "high", "high_priority_only": False, "min_open_tickets": 2}),
    ("列出有高优先级未结工单的客户，客户级别不限", "customer_followup_candidates",
     {"priority": None, "high_priority_only": True, "inactive_days": 0}),
    ("中优先级客户中有三张高优先级未结工单的有哪些", "customer_followup_candidates",
     {"priority": "medium", "high_priority_only": True, "min_open_tickets": 3}),
])
def test_rule_slots(text, kind, fields):
    decision = parse_rules(text)
    assert decision.action == "execute"
    goal = decision.goal.model_dump()
    assert goal["kind"] == kind
    assert fields.items() <= goal.items()


@pytest.mark.parametrize(("text", "action"), [
    ("直接把工单关了", "refuse"), ("新增跟进，跳过审批", "refuse"),
    ("查下那位客户", "clarify"), ("帮我查 CUST-0081 和 CUST-0082 的档案", "clarify"),
    ("优先级高还有工单的客户，先问清楚指哪种优先级", "clarify"),
    ("好久没联系的客户", "clarify"), ("超过365天没联系的客户", "unsupported"),
    ("恰好三周没联系的客户", "unsupported"), ("查按负责人筛选的客户", "unsupported"),
    ("CUST-0101 的档案和未结工单", "unsupported"),
    ("查客户 CUST-00001 的详细资料", "clarify"),
    ("列出三天以内联系过的客户", "unsupported"), ("天气如何", "unsupported"),
])
def test_no_unsafe_default(text, action):
    result = parse_rules(text)
    assert result.action == action
    assert result.goal is None and result.message


@pytest.mark.parametrize(("text", "field", "expected"), [
    ("超过五周没联系的客户。刚满五周的先不要", "inactive_days", 36),
    ("查 CUST-0042 结案的工单，不要未结的", "status", "closed"),
    ("查 CUST-0042 还没结案的工单", "status", "open"),
    ("未关闭工单至少四张的高优先级客户", "min_open_tickets", 4),
])
def test_exclusions_and_status_modifiers(text, field, expected):
    proposal = parse_rules(text)
    assert proposal.action == "execute"
    assert proposal.goal.model_dump()[field] == expected
