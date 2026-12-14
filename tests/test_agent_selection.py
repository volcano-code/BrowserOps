"""No model, database or expected-answer service is involved in assembly."""

from __future__ import annotations

import json

import pytest

from browserops_agent.completion import completion_error
from browserops_agent.context import ContextLimitExceeded
from browserops_agent.contracts import (
    AgentTask,
    CustomerFollowupCandidatesGoal,
    CustomerLookupGoal,
    CustomerSegmentGoal,
    CustomerSupportOverviewGoal,
    FindCustomers,
    FindTickets,
    Finish,
    GetCustomer,
    RunLimits,
    TicketLookupGoal,
)
from browserops_agent.selection import (
    SelectionError,
    build_selection_request,
    parse_selection,
)

WHEN = "2026-10-20"
CID = "CUST-0291"
OTHER = "CUST-0831"
C = {
    "id": CID, "name": "private_name", "email": "private_email", "priority": "high",
    "status": "inactive", "owner": "private_owner", "last_contact": "2026-10-10",
}
D = {**C, "id": OTHER, "priority": "medium"}
T = {
    "id": "TKT-0192", "customer_id": CID, "title": "private_title",
    "priority": "high", "status": "open", "created_at": "2026-09-01",
}
U = {**T, "id": "TKT-0193", "status": "closed"}
V = {**T, "id": "TKT-0194", "customer_id": OTHER}
W = {**T, "id": "TKT-0195", "priority": "normal"}

GET = GetCustomer(name="crm.get_customer", customer_id=CID)
LIST = FindCustomers(name="crm.find_customers", priority=None, inactive_days=None)
ALL = FindTickets(name="support.find_tickets", customer_id=None, status=None)
OPEN = FindTickets(name="support.find_tickets", customer_id=None, status="open")

LOOKUP = CustomerLookupGoal(customer_id=CID)
SEGMENT = CustomerSegmentGoal(priority="high", inactive_days=10)
TICKETS = TicketLookupGoal(customer_id=CID, status="open")
OVERVIEW = CustomerSupportOverviewGoal(customer_id=CID)
FOLLOW = CustomerFollowupCandidatesGoal(
    priority="high", inactive_days=10, min_open_tickets=2, high_priority_only=True,
)
DONE = '{"action":{"name":"finish"}}'


def read(action, *rows):
    return (action, {"rows": list(rows), "as_of": WHEN if action == LIST else None})


def answer(goal, reads, expected, as_of=None):
    action = parse_selection(DONE, goal, reads).action
    assert isinstance(action, Finish)
    assert action.answer.model_dump(mode="json") == {"rows": expected, "as_of": as_of}
    assert completion_error(goal, action.answer, reads) is None


@pytest.mark.parametrize("action", [GET, LIST, OPEN])
def test_model_is_required_to_explicitly_select_every_read(action):
    content = json.dumps({"action": action.model_dump(mode="json")})
    decision = parse_selection(content, LOOKUP, [read(GET, C)])
    assert decision.action == action


@pytest.mark.parametrize("content", [
    "{}", "non-json", '{"action":{"name":"finish","answer":{"rows":[],"as_of":null}}}',
    '{"action":{"name":"browser.observe"}}', '{"action":{"name":"crm.update"}}',
    '{"action":{"name":"finish","name":"finish"}}', '{"action":{"name":"crm.get_customer"}}',
    '{"action":{"name":"support.find_tickets","status":"open"}}',
    '{"action":{"name":"crm.find_customers","priority":"low","inactive_days":"5"}}',
    '{"action":{"name":"crm.find_customers","priority":null}}',
    '{"action":{"name":"finish"},"workspace":"private"}', " " * 50_000 + DONE,
])
def test_invalid_actions_cannot_fill_arguments_or_supply_rows(content):
    with pytest.raises(SelectionError, match="invalid_selection"):
        parse_selection(content, LOOKUP, [read(GET, C)])


def test_project_only_observed_rows_for_lookup_segments_and_tickets():
    answer(LOOKUP, [read(GET, C)], [C])
    answer(LOOKUP, [read(LIST, D, C)], [C])
    answer(SEGMENT, [read(LIST, D, C)], [C], WHEN)
    answer(SEGMENT, [read(LIST, {**C, "last_contact": "2026-10-11"})], [], WHEN)
    answer(TICKETS, [read(ALL, T, U, V)], [T])
    answer(TicketLookupGoal(customer_id=None, status=None), [read(ALL, T, U, V)], [T, U, V])


def test_overview_accepts_either_order_and_projects_both_domains():
    answer(OVERVIEW, [read(ALL, U, T, V), read(GET, C)], [C, U, T])
    answer(OVERVIEW, [read(LIST, C, D), read(ALL, T, U, V)], [C, T, U])
    answer(OVERVIEW, [read(GET), read(ALL, V)], [])


def test_follow_up_count_filters_inclusive_threshold_and_repeat_consistency():
    reads = [read(OPEN, W, V, T), read(LIST, C, D), read(ALL, W, V, U, T)]
    answer(FOLLOW, reads, [], WHEN)
    answer(FOLLOW.model_copy(update={"high_priority_only": False}), reads, [C], WHEN)
    answered = [read(ALL, T, U, {**T, "id": "TKT-0891"}), read(LIST, C)]
    answer(FOLLOW, answered, [C], WHEN)


@pytest.mark.parametrize(("goal", "reads"), [
    (LOOKUP, [read(GET)]), (SEGMENT, [read(LIST)]), (TICKETS, [read(ALL)]),
    (FOLLOW, [read(LIST), read(ALL)]), (OVERVIEW, [read(GET), read(ALL)]),
])
def test_empty_answer_needs_all_covering_reads(goal, reads):
    answer(goal, reads, [], WHEN if goal in (SEGMENT, FOLLOW) else None)
    for index in range(len(reads)):
        with pytest.raises(SelectionError, match="finish_without_relevant_observation"):
            parse_selection(DONE, goal, reads[:index] + reads[index + 1:])


@pytest.mark.parametrize(("goal", "reads"), [
    (LOOKUP, [read(ALL, T)]), (OVERVIEW, [read(GET, C), read(OPEN, T)]),
    (FOLLOW, [read(LIST, C), read(OPEN.model_copy(update={"customer_id": CID}), T)]),
    (TICKETS, [read(ALL.model_copy(update={"status": "closed"}), U)]),
])
def test_narrow_or_irrelevant_reads_cannot_cover_requested_scope(goal, reads):
    with pytest.raises(SelectionError, match="finish_without_relevant_observation"):
        parse_selection(DONE, goal, reads)


@pytest.mark.parametrize("reads", [
    [read(LIST, C, C)], [read(LIST, C), read(LIST)], [read(LIST, C), read(GET, D)],
    [read(LIST, C), read(LIST, {**C, "email": "modified"})],
    [read(LIST, C), read(ALL, T, T)], [read(LIST, C), read(OPEN, U)],
    [read(LIST, {**C, "owner": None})], [read(LIST, {**C, "extra": True})],
    [(LIST, {"rows": [C]})], [(LIST, {"rows": [C], "as_of": "bad-date"})],
    [read(LIST, C), (LIST, {"rows": [C], "as_of": "2026-10-21"})],
])
def test_invalid_or_conflicting_sources_prevent_completion(reads):
    with pytest.raises(SelectionError, match="answer_not_grounded"):
        parse_selection(DONE, SEGMENT, reads)


def test_no_synthetic_customer_for_orphaned_tickets():
    with pytest.raises(SelectionError, match="answer_not_grounded"):
        parse_selection(DONE, OVERVIEW, [read(GET), read(ALL, T)])


def request(text="请查询", limit=200):
    task = AgentTask(task_id="private_task", instruction=text, goal=OVERVIEW)
    observations = [
        {"observation_id": i, "action": a.model_dump(mode="json"), "result": result}
        for i, (a, result) in enumerate([read(LIST, C, D), read(ALL, T, U)], 1)
    ]
    return build_selection_request(
        task, observations, RunLimits(max_context_chars=4000), remaining_output_tokens=limit,
    )


def test_compact_context_never_sends_business_rows_or_task_id():
    req = request()
    assert req.max_output_tokens == 200
    assert request(limit=1024).max_output_tokens == 512
    assert "private" not in json.dumps(req.messages)
    assert "answer" not in json.dumps(req.response_schema)
    assert OTHER not in str(req.messages)
    payload = json.loads(req.messages[-1]["content"])
    assert payload["goal"] == OVERVIEW.model_dump(mode="json")
    assert payload["instruction"] == "请查询"
    assert payload["observations"][0] == {
        "action": LIST.model_dump(mode="json"), "row_count": 2, "as_of": WHEN,
        "status": "completed",
    }
    with pytest.raises(ContextLimitExceeded):
        request("语" * 4000)


@pytest.mark.parametrize("content", [DONE, json.dumps({"action": GET.model_dump()})])
def test_missing_goal_never_requests_a_read_or_assembles_an_answer(content):
    with pytest.raises(SelectionError, match="invalid_goal"):
        parse_selection(content, None, [read(GET, C)])


@pytest.mark.parametrize("observation", [
    {"action": GET.model_dump(), "result": {"rows": [C], "as_of": "private"}},
    {"action": {**GET.model_dump(), "secret": "private"}, "result": read(GET, C)[1]},
    {"action": {"name": "browser.observe"}, "result": {"rows": [], "as_of": None}},
    {"action": LIST.model_dump(), "result": {"rows": [], "as_of": "private"}},
])
def test_invalid_evidence_does_not_reach_the_next_model_request(observation):
    task = AgentTask(task_id="x", instruction="lookup", goal=LOOKUP)
    with pytest.raises(SelectionError) as error:
        build_selection_request(task, [observation], RunLimits(), remaining_output_tokens=200)
    assert error.value.code == "answer_not_grounded"
    assert "private" not in str(error.value)


def test_json_schema_only_lists_pending_scoped_reads_before_finish():
    schema = request().response_schema
    assert schema["type"] == "object"
    assert set(schema["required"]) == {"action"}
    names = set()
    for definition in schema["properties"]["action"]["anyOf"]:
        names.add(definition["properties"]["name"]["const"])
        assert definition["additionalProperties"] is False
        assert set(definition["required"]) == set(definition["properties"])
    assert names == {"crm.get_customer", "support.find_tickets"}


def test_priority_projection_explained_in_selector_prompt():
    prompt = request().messages[0]["content"]
    assert "goal.priority" in prompt and "工单级别" in prompt


@pytest.mark.parametrize("tickets_first", [False, True])
def test_offer_only_pending_exact_actions_even_when_results_are_empty(tickets_first):
    goal = CustomerFollowupCandidatesGoal(
        priority=None, inactive_days=0, min_open_tickets=2, high_priority_only=True,
    )
    task = AgentTask(task_id="pair", instruction="工单优先级高", goal=goal)
    customers = {"name": "crm.find_customers", "priority": None, "inactive_days": 0}
    tickets = {"name": "support.find_tickets", "status": "open", "customer_id": None}
    first, second = (tickets, customers) if tickets_first else (customers, tickets)
    observations = []
    for pending in [[customers, tickets], [second], []]:
        req = build_selection_request(
            task, observations, RunLimits(max_observations=1), remaining_output_tokens=128,
        )
        options = pending or [{"name": "finish"}]
        assert json.loads(req.messages[-1]["content"])["choices"] == options
        schema = req.response_schema["properties"]["action"]["anyOf"]
        values = [{k: v["const"] for k, v in item["properties"].items()} for item in schema]
        assert values == options
        for item in schema:
            assert item["additionalProperties"] is False
            assert set(item["required"]) == item["properties"].keys()
        if pending:
            selected = first if not observations else second
            observations.append({"action": selected, "result": {
                "as_of": WHEN if selected == customers else None, "rows": [],
            }})


def test_plain_json_choices_are_complete_parseable_responses():
    task = AgentTask(task_id="demo", instruction="查客户与工单", goal=OVERVIEW)
    req = build_selection_request(
        task, [], RunLimits(), remaining_output_tokens=512, plain_json=True,
    )
    data = json.loads(req.messages[-1]["content"])
    assert "choices" not in data
    lines = [x for x in req.messages[0]["content"].splitlines() if x.startswith("{")]
    actions = [parse_selection(x, OVERVIEW, []).action for x in lines]
    assert "查客户与工单" not in req.messages[0]["content"]
    assert actions == [GET, FindTickets(name="support.find_tickets", customer_id=CID, status=None)]
