"""R23 tests use controlled model responses and real browser pages."""

import json

import pytest

from browserops_agent.gateway import ModelReply, ModelUsage
from browserops_agent.trace import verify_journal
from browserops_agent.webflow import run_flow

LOOKUP = {"kind": "customer_lookup", "customer_id": "CUST-0016"}


class Replies:
    def __init__(self, *items):
        self.items = iter(items)
        self.seen = []

    async def complete(self, request):
        self.seen.append(json.loads(request.messages[-1]["content"]))
        item = next(self.items)
        if isinstance(item, str):
            return ModelReply(item, "test")
        action, goal = item
        response = dict(
            action=action,
            goal=goal,
            missing_fields=["customer_id"] if action == "clarify" else [],
            message="" if goal else "请确认",
        )
        return ModelReply(json.dumps(response), "test", ModelUsage(20, 5))


@pytest.mark.parametrize("action", ["clarify", "refuse", "unsupported", "error", "cancelled"])
async def test_no_execution_without_a_confirmed_scope(tmp_path, action):
    reply = ("execute", LOOKUP) if action == "cancelled" else (action, None)
    fake = Replies("bad" if action == "error" else reply)
    report = await run_flow(
        tmp_path,
        "查 CUST-0016 的档案",
        "test",
        intent=fake,
        confirm=lambda _: False,
        clarify=lambda _: "",
    )
    assert report["status"] == action and not report["results"]
    assert not (tmp_path / "web").exists()
    assert not (tmp_path / "web/run.json").exists()
    assert (tmp_path / "replay.html").exists()
    assert verify_journal(tmp_path / "flow/events.jsonl")[-1]["event"] == "run_finished"


@pytest.mark.browser
async def test_clarification_and_confirmation_bind_to_actual_execution(tmp_path):
    fake = Replies(("clarify", None), ("execute", LOOKUP))
    confirmed = []
    report = await run_flow(
        tmp_path,
        "调出他的档案",
        "test",
        intent=fake,
        clarify=lambda _: "CUST-0016",
        confirm=lambda preview: not confirmed.append(preview),
    )
    assert len(confirmed) == 1 and "CUST-0016" in confirmed[0]
    assert fake.seen[-1] == {"instruction": "调出他的档案", "clarification": "CUST-0016"}
    assert report["status"] == "verified" and report["sql"]["passed"]
    assert report["inference_calls"] == 2 and report["input_tokens"] == 40
    assert report["results"][0]["id"] == "CUST-0016"
    assert verify_journal(tmp_path / "web/events.jsonl")[0]["payload"]["task"]["goal"] == LOOKUP
    assert "CUST-0016" in (tmp_path / "replay.html").read_text()


@pytest.mark.browser
async def test_independent_disagreement_blocks_public_results(tmp_path, monkeypatch):
    from browserops_agent import webdemo

    monkeypatch.setattr(webdemo, "reference", lambda *_: [])
    report = await run_flow(
        tmp_path,
        "查 CUST-0016 的资料",
        "test",
        intent=Replies(("execute", LOOKUP)),
        confirm=lambda _: True,
        clarify=lambda _: "",
    )
    assert report["status"] == "sql_verification_failed"
    assert report["results"] == [] and not report["sql"]["passed"]


async def test_second_clarification_does_not_loop(tmp_path):
    fake = Replies(("clarify", None), ("clarify", None))
    report = await run_flow(
        tmp_path,
        "看看他的工单",
        "test",
        intent=fake,
        confirm=lambda _: pytest.fail("cannot confirm"),
        clarify=lambda _: "还不清楚",
    )
    assert report["status"] == "clarify" and len(fake.seen) == 2
    assert not (tmp_path / "web").exists()


async def test_replay_and_scope_must_match_original_flow(tmp_path):
    from evals.webbench.check_journey import verify_flow

    text = "查 CUST-0016 的资料"
    case = dict(text=text, id="D01", confirm=False, answer="")
    await run_flow(
        tmp_path,
        text,
        "test",
        task_id="D01",
        intent=Replies(("execute", LOOKUP)),
        confirm=lambda _: False,
        clarify=lambda _: "",
        fixture=object(),
    )
    verify_flow(tmp_path, case, "test", None)
    with pytest.raises(ValueError):
        verify_flow(tmp_path, {**case, "text": "其他客户"}, "test", None)
    (tmp_path / "replay.html").write_text("altered")
    with pytest.raises(ValueError):
        verify_flow(tmp_path, case, "test", None)


def test_sql_equivalent_results_are_not_equivalent_intents(tmp_path):
    from browserops_demo.store import DemoStore
    from evals.webbench.check_journey import grade

    db = tmp_path / "demo.db"
    DemoStore(db).close()
    missing = dict(kind="customer_lookup", customer_id="CUST-9999")
    wrong = dict(kind="customer_lookup", customer_id="CUST-9998")
    result = dict(
        status="verified",
        goal=wrong,
        results=[],
        flow=dict(turns=[dict(action="execute", goal=wrong)], approved=True, scope="wrong"),
        pages=1,
        inference_calls=1,
        input_tokens=10,
        output_tokens=3,
        elapsed_seconds=1,
        recoveries=[],
        grounding={},
        failure=None,
    )
    score = grade(
        dict(answer="", variant="classic"), dict(goal=missing, expected="verified"), result, db
    )
    assert score["expected_rows"] == 0 and not score["passed"] and score["wrong_completion"]


def test_no_answer_labels_allowed_in_visible_inputs(tmp_path):
    from evals.webbench.journey import inputs

    case = dict(id="D02", text="查一下", confirm=True, answer="", variant="classic", rename={})
    file = tmp_path / "case.json"
    file.write_text(json.dumps([case]))
    assert inputs(file) == [case]
    file.write_text(json.dumps([{**case, "goal": LOOKUP}]))
    with pytest.raises(ValueError):
        inputs(file)


@pytest.mark.parametrize(
    "text,expected",
    [
        ("至少五周没联系", 35),
        ("八天或更久没有联系的客户", 8),
        ("三周及以上未联系", 21),
        ("已有 12 天或以上未联系的客户", 12),
        ("工单积压 9 天或更久，客户联系时间不限", None),
        ("查联系记录，超过 9 天", 10),
    ],
)
def test_inclusive_contact_suffix(text, expected):
    from browserops_agent.contact_days import contact_bound

    assert contact_bound(text) == expected


@pytest.mark.parametrize(
    "text,answer,status",
    [
        ("给我她名下还没结的工单", "CUST-0016", "open"),
        ("查 CUST-0016 名下未结的工单", None, "open"),
        ("列出 CUST-0016 的未关闭工单", None, "open"),
        ("查 CUST-0016 的已结和未结工单", None, None),
        ("CUST-0016 所有工单，包括未结工单", None, None),
        ("排除 CUST-0016 的未结工单", None, None),
        ("不要只给我未结的工单，客户 CUST-0016", None, None),
        ("查 CUST-0016 的未结工单", "改成不限状态", None),
    ],
)
async def test_do_not_drop_or_invent_open_filter(text, answer, status):
    from browserops_agent.intent import parse_intent

    fake = Replies(("execute", dict(kind="ticket_lookup", customer_id="CUST-0016", status=None)))
    decision = await parse_intent(text, fake, clarification=answer)
    assert decision.goal.status == status
