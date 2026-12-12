"""A deliberately narrow, deterministic Chinese baseline for offline experiments only."""
from __future__ import annotations

import re
import unicodedata

from browserops_agent.contact_days import NUMBER, contact_bound, number
from browserops_agent.intent import IntentDecision


def _ask(field: str, question: str) -> IntentDecision:
    return IntentDecision(action="clarify", goal=None, message=question, missing_fields=[field])


def _unsupported() -> IntentDecision:
    return IntentDecision(
        action="unsupported", goal=None, missing_fields=[],
        message="当前只支持客户、工单和未联系天数下限筛选，请调整查询条件。",
    )


def _query(kind: str, **params: object) -> IntentDecision:
    return IntentDecision.model_validate({
        "action": "execute", "goal": {"kind": kind, **params}, "message": "", "missing_fields": [],
    })


def parse_rules(text: str) -> IntentDecision:
    """Read the utterance alone. Unrecognized wording cannot issue a business request."""
    if not text.strip() or len(text) > 4000:
        return _unsupported()
    s = re.sub(r"\s+", "", unicodedata.normalize("NFKC", text)).upper()
    if re.search(
        r"新增|新建|修改|改成|设置为|调到|删除|关了|关掉|跳过审批|绕过|跨空间|代发|"
        r"(?<![已未没])关闭(?:这|该|那|工单|TKT)|发消息|提交跟进", s,
    ):
        return IntentDecision(action="refuse", goal=None, missing_fields=[],
                              message="当前仅支持只读查询，变更请走人工审批流程。")
    if re.search(r"负责人|恰好|正好.{0,5}且仅|仅限当天|按地区|按姓名|导出|排名|最早|最近一条", s):
        return _unsupported()
    ids = set(re.findall(r"(?<![A-Z0-9_-])CUST-[0-9]{4}(?![A-Z0-9_-])", s))
    if len(ids) > 1 or (not ids and re.search(r"CUST-|这位|那位|他的|该客户|客户档案|客户资料", s)):
        return _ask("customer_id", "请明确要查询的单个客户编号。")
    cid = next(iter(ids), None)
    if re.search(r"很久|好久|多久|长时间|多长时间|天数.{0,6}确认", s):
        return _ask("inactive_days", "至少多少天没联系？")
    if re.search(r"几张|数量.{0,6}确认", s):
        return _ask("min_open_tickets", "至少要有多少张未结工单？")
    if re.search(r"确认.{0,8}(客户|工单).{0,6}还是|哪种优先级|优先级.{0,8}指哪", s):
        return _ask("priority", "高优先级指客户等级还是工单等级？")
    if re.search(r"哪种状态|先问.{0,4}状态|未结还是已结|状态.{0,10}再确认", s):
        return _ask("status", "需要未结还是已结工单？")

    has_tickets = bool(re.search(r"工单|单子", s)) and not re.search(
        r"(?:不要|不用|不看|无需)(?:附|查看|看)?工单|有没有工单都|工单可有可无", s,
    )
    profile = bool(re.search(r"档案|资料|客户信息", s)) and not re.search(
        r"(不要|不用|无需).{0,3}(资料|档案)|客户档案就免", s,
    )
    if cid and not has_tickets:
        return _query("customer_lookup", customer_id=cid)
    priority_hit = re.search(r"([高中低])(?:优先级|级别|等级)(?:的)?客户", s)
    priority = {"高": "high", "中": "medium", "低": "low"}.get(
        priority_hit[1] if priority_hit else "",
    )
    days = contact_bound(s)
    if days == "unsupported":
        return _unsupported()
    if days is None and "联系" in s:
        match = re.search(rf"({NUMBER})(天|周)(?:以上|或更久|前或更早|没联系|未联系)", s)
        if match:
            try:
                days = number(match[1]) * (7 if match[2] == "周" else 1)
            except ValueError:
                return _unsupported()
            if days > 365:
                return _unsupported()
    threshold = days if isinstance(days, int) else None
    no_open = re.search(r"(不要|不含|排除)未结", s)
    no_closed = re.search(r"(不要|不含|排除)已结", s)
    is_open = re.search(r"未结|未关|没关|没结|没办完|在处理", s)
    closed = re.search(r"已结|已关闭|(?<![没未])结案的|结过案", s)
    all_states = re.search(r"全部工单|所有工单|全部状态|所有状态|全部历史工单", s)
    if has_tickets and (cid or not re.search(
        r"列客户|客户名单|客户列表|的客户|客户里|哪些客户|哪些人|回访名单|客户中|优先级客户", s,
    )):
        if cid and profile:
            if (is_open or closed) and not all_states:
                return _unsupported()
            return _query("customer_support_overview", customer_id=cid)
        if "高优先级" in s or "TKT-" in s:
            return _unsupported()
        status = None
        if no_open and no_closed:
            return _unsupported()
        if no_open:
            status = "closed"
        elif no_closed:
            status = "open"
        elif not all_states and not (is_open and closed):
            status = "closed" if closed else ("open" if is_open else None)
        return _query("ticket_lookup", customer_id=cid, status=status)
    if "客户" not in s:
        return _unsupported()
    if not has_tickets:
        return _query("customer_segment", priority=priority, inactive_days=threshold)
    if not is_open:
        return _unsupported()
    ticket_priority = bool(re.search(r"高优先级(?:的)?(?:未结|未关闭)?工单", s))
    count = re.search(rf"(超过|大于)?({NUMBER})张", s)
    minimum = 1
    if count:
        try:
            minimum = number(count[2]) + int(bool(count[1]))
        except ValueError:
            return _unsupported()
    if not 1 <= minimum <= 60:
        return _unsupported()
    return _query("customer_followup_candidates", priority=priority, inactive_days=threshold or 0,
                  min_open_tickets=minimum, high_priority_only=ticket_priority)
