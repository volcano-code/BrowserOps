"""Page planning tests use deterministic local fakes, never a network model."""

import json

import pytest

from browserops_agent.contracts import AgentTask
from browserops_agent.gateway import (
    GatewayError,
    ModelReply,
    ModelUsage,
    OpenAICompatibleGateway,
)
from browserops_agent.selection import FixedSelector
from browserops_agent.tools import ToolExecutionError
from browserops_agent.trace import verify_journal
from browserops_agent.webdemo import TASKS, export_replay, run_demo
from browserops_agent.webreact import PagePlanner

INSTRUCTION, GOAL = TASKS["followup"]
TASK = AgentTask(task_id="demo", instruction=INSTRUCTION, goal=GOAL)
STATE = {
    "view": "tickets",
    "page": 1,
    "missing": ["title"],
    "controls": {"details": "详情", "next": "翻页"},
}


class Replies:
    def __init__(self, *answers):
        self.answers = iter(answers)
        self.requests = []

    async def complete(self, request):
        self.requests.append(request)
        answer = next(self.answers)
        if isinstance(answer, Exception):
            raise answer
        return ModelReply(answer, "fixture", ModelUsage(input_tokens=50, output_tokens=8))


async def test_replan_before_dispatch(tmp_path):
    g = Replies('{"action":"next"}', '{"action":"details"}')
    p = PagePlanner(TASK, g, tmp_path, history=0)
    assert await p.choose(STATE, reject={"next": "missing title"}) == "details"
    again = json.loads(g.requests[1].messages[-1]["content"])
    assert again["feedback"] == "missing title"
    assert again["current"]["controls"] == {"details": "详情"}
    assert again["recent"] == []
    assert "next" not in g.requests[1].response_schema["properties"]["action"]["enum"]
    result = p.close("verified")
    assert result["input_tokens"] == 100 and result["output_tokens"] == 16
    assert verify_journal(tmp_path / "react/events.jsonl")[-1]["sha256"] == result["trace_sha256"]


@pytest.mark.parametrize(
    "bad",
    [
        '{"action":"next","action":"details"}',
        '{"action":"details","extra":1}',
        '{"action":"unknown"}',
        "[]",
        "not json",
    ],
)
async def test_bad_choice_is_bounded(tmp_path, bad):
    p = PagePlanner(TASK, Replies(bad, bad), tmp_path)
    with pytest.raises(ToolExecutionError, match="repeated_invalid_choice"):
        await p.choose(STATE)
    assert len(p.steps) == 2


async def test_truncation_preserves_progress_and_task(tmp_path):
    g = Replies(*['{"action":"details"}'] * 8)
    p = PagePlanner(TASK, g, tmp_path, max_chars=1450, history=8)
    p.completed["customers"] = 80
    for i in range(8):
        await p.choose({**STATE, "page": i + 1, "covered_pages": i, "covered_rows": i * 10})
    last = json.loads(g.requests[-1].messages[-1]["content"])
    assert last["current"]["covered_rows"] == 70 and last["goal"] == GOAL.model_dump()
    assert last["completed_tables"] == {"customers": 80}
    assert p.steps[-1]["evicted"] > 0
    assert max(s["chars"] for s in p.steps) <= 1450


@pytest.mark.parametrize(
    "limits,code,n",
    [
        ({"max_chars": 10}, "page_context_limit", 0),
        ({"max_steps": 1}, "page_step_limit", 1),
        ({"max_tokens": 40}, "page_token_limit", 1),
    ],
)
async def test_limits(tmp_path, limits, code, n):
    g = Replies('{"action":"details"}')
    p = PagePlanner(TASK, g, tmp_path, **limits)
    with pytest.raises(ToolExecutionError, match=code):
        await p.choose(STATE)
        await p.choose(STATE)
    assert len(g.requests) == n


async def test_no_silent_fallback(tmp_path):
    p = PagePlanner(TASK, Replies(GatewayError("timeout")), tmp_path)
    with pytest.raises(ToolExecutionError, match="timeout"):
        await p.choose(STATE)
    assert p.close("tool_error")["input_tokens"] is None


async def test_requires_explicit_local_model(tmp_path):
    with pytest.raises(ValueError, match="requires"):
        await run_demo(tmp_path, react=True)


@pytest.mark.browser
@pytest.mark.parametrize("mode", ["fixed", "rules", "react"])
async def test_mixed_failure_and_recovery(tmp_path, monkeypatch, mode):
    proposed_skip = False

    async def complete(self, request):
        nonlocal proposed_skip
        payload = json.loads(request.messages[-1]["content"])
        if "choices" in payload:
            return await FixedSelector().complete(request)
        current = payload["current"]
        choices = current["controls"]
        assert "example.test" not in str(payload) and "TKT-" not in str(payload)
        if current.get("missing") and "next" in choices and not proposed_skip:
            action = "next"
            proposed_skip = True
        else:
            action = next(
                a
                for a in ["restore", "reload", "expand", "details", "next", "finish_read", "stop"]
                if a in choices
            )
        return ModelReply(json.dumps({"action": action}), "mock", ModelUsage(40, 8))

    monkeypatch.setattr(OpenAICompatibleGateway, "complete", complete)
    report = await run_demo(
        tmp_path,
        layout="mixed",
        react=mode == "react",
        model="mock" if mode == "react" else None,
        recover=mode == "rules",
    )
    if mode == "fixed":
        assert report["failure"] == "filters_changed" and not report["results"]
        return
    assert report["status"] == "verified" and len(report["results"]) == 4
    assert [r["reason"] for r in report["recoveries"]] == ["filters", "interrupted"]
    assert report["pages"] == 10
    if mode == "react":
        steps = report["planning"]["steps"]
        assert proposed_skip and any(s["feedback"] for s in steps)
        assert report["inference_calls"] == len(steps) + 3
        assert report["input_tokens"] == 40 * len(steps)
        assert max(s["kept"] for s in steps) == 2
        export_replay(tmp_path, report)
        from playwright.async_api import async_playwright

        async with async_playwright() as driver:
            browser = await driver.chromium.launch()
            try:
                page = await browser.new_page()
                page.set_default_timeout(4000)
                await page.goto((tmp_path / "replay.html").as_uri())
                await page.get_by_role("button", name="拦截并重新选择").click()
                text = await page.locator("#stepList").inner_text()
                assert "未执行" in text and "根据反馈重新选择" in text
                await page.get_by_role("button", name="按条件重查本页").click()
                assert "被重置" in await page.locator("#focus").inner_text()
            finally:
                await browser.close()


@pytest.mark.browser
async def test_no_next_page_is_a_stop_not_a_success(tmp_path, monkeypatch):
    from evals.web_react import classify

    async def complete(self, request):
        data = json.loads(request.messages[-1]["content"])
        if "choices" in data:
            return await FixedSelector().complete(request)
        controls = data["current"]["controls"]
        action = "next" if "next" in controls else "stop"
        return ModelReply(json.dumps({"action": action}), "mock", ModelUsage(50, 10))

    monkeypatch.setattr(OpenAICompatibleGateway, "complete", complete)
    report = await run_demo(tmp_path, layout="gap", react=True, model="mock")
    assert report["planning"]["steps"][-1]["action"] == "stop"
    assert classify("gap", report) == "correct_stop" and report["status"] == "tool_error"
    assert classify("gap", {**report, "failure": "timeout"}) == "other_failure"
    assert classify("gap", {**report, "status": "verified"}) == "wrong_completion"


async def test_frozen_context_replay_uses_original_decisions(tmp_path):
    from browserops_agent.trace import write_json
    from evals.web_context import replay

    planner = PagePlanner(TASK, Replies(*['{"action":"details"}'] * 5), tmp_path)
    for i in range(5):
        await planner.choose({**STATE, "page": i + 1})
    report = {"planning": planner.close("verified"), "selector": "fixture", "status": "verified"}
    write_json(tmp_path / "report.json", report)
    alternative = Replies(*['{"action":"next"}'] * 5)
    result = await replay(tmp_path, tmp_path / "long", "fixture", alternative)
    ctx = json.loads(alternative.requests[-1].messages[-1]["content"])
    assert len(ctx["recent"]) == 4
    assert {s["action"] for s in ctx["recent"]} == {"details"}
    assert result["pairs"][-1]["alternative"] == "next"
    assert result["long_input"] == result["short_input"] == 250
    report["planning"]["steps"][0]["action"] = "next"
    write_json(tmp_path / "report.json", report)
    with pytest.raises(ValueError, match="incomplete"):
        await replay(tmp_path, tmp_path / "invalid", "fixture", alternative)
