"""R22. No model download or model service required."""

import json
from pathlib import Path

import pytest
from playwright.async_api import async_playwright

from browserops_agent.gateway import ModelReply, ModelUsage, OpenAICompatibleGateway
from browserops_agent.grounding import Candidate, Grounder, TextResolver
from browserops_agent.tools import ToolExecutionError
from browserops_agent.trace import verify_journal
from browserops_agent.webdemo import run_demo


class Recorder:
    def __init__(self, response):
        self.response = response
        self.requests = []

    async def complete(self, request):
        self.requests.append(request)
        return ModelReply(self.response, "fixture", ModelUsage(20, 4))


@pytest.mark.parametrize(
    "bad",
    [
        "{}",
        "None",
        '{"choice": "C"}',
        '{"choice":1}',
        '{"choice":"A","extra":"ignore"}',
        '{"choice":"A","choice":"B"}',
    ],
)
async def test_only_one_member_of_visible_set(bad):
    data = [Candidate("A", "名称", "columnheader", "客户名称")]
    with pytest.raises(ToolExecutionError):
        await TextResolver(Recorder(bad)).choose("field", data, [])


@pytest.mark.browser
async def test_aria_and_cache_and_ambiguous_controls(tmp_path):
    recorder = Recorder('{"choice":"B"}')
    grounder = Grounder(TextResolver(recorder), tmp_path, max_calls=2)
    async with async_playwright() as pw:
        browser = await pw.chromium.launch()
        try:
            page = await browser.new_page()
            await page.set_content("""<table><thead><tr><th>客户编号</th>
            <th aria-label="客户名称">档案名</th></tr></thead>
            <tbody><tr><td>CUST-4101</td><td>private-record</td></tr></tbody></table>""")
            table = page.get_by_role("table")
            for _ in range(2):
                assert await grounder.headers(
                    "customers", table, ["客户编号", "档案名"], ["客户名称", "客户编号"]
                ) == ["客户编号", "客户名称"]
            assert len(recorder.requests) == 1 and grounder.hits == 1
            prompt = recorder.requests[0].messages[-1]["content"]
            assert "客户名称" in prompt and "private-record" not in prompt and "CUST-" not in prompt
            await page.set_content('<footer><a href="/a">更多</a><a href="/b">更多</a></footer>')
            with pytest.raises(ToolExecutionError, match="ambiguous_controls"):
                await grounder.control(page, "tickets", "details")
            assert len(recorder.requests) == 1
        finally:
            await browser.close()


@pytest.mark.browser
@pytest.mark.parametrize("choice,reason", [("B", "column_collision"), ("X", "no_unique_match")])
async def test_grounding_cannot_replace_known_columns(tmp_path, choice, reason):
    rec = Recorder(json.dumps({"choice": choice}))
    grounder = Grounder(TextResolver(rec), tmp_path)
    async with async_playwright() as pw:
        browser = await pw.chromium.launch()
        try:
            page = await browser.new_page()
            await page.set_content("<table><tr><th>代号</th><th>客户名称</th></tr></table>")
            with pytest.raises(ToolExecutionError, match=reason):
                await grounder.headers(
                    "customers",
                    page.get_by_role("table"),
                    ["代号", "客户名称"],
                    ["客户编号", "客户名称"],
                )
        finally:
            await browser.close()


@pytest.mark.browser
async def test_hybrid_identifies_new_header_and_details(tmp_path, monkeypatch):
    async def complete(self, req):
        data = req.messages[-1]["content"]
        index = "A" if "明细" in data else ("B" if "工单编号" in data else "A")
        return ModelReply(json.dumps({"choice": index}), "fixture", ModelUsage(18, 5))

    monkeypatch.setattr(OpenAICompatibleGateway, "complete", complete)
    report = await run_demo(tmp_path, task="overview", layout="semantic", model="mock", hybrid=True)
    assert report["status"] == "verified"
    assert len(report["results"]) == 5
    assert report["inference_calls"] == 3 and report["input_tokens"] == 54
    trace = verify_journal(tmp_path / "grounding" / "events.jsonl")
    assert report["grounding"]["trace_sha256"] == trace[-1]["sha256"]
    assert all(
        (tmp_path / "grounding" / f).is_file()
        for step in trace
        if step["event"] == "request"
        for f in step["payload"]["crops"]
    )


@pytest.mark.browser
async def test_no_model_needed_on_known_layout(tmp_path, monkeypatch):
    async def reject(*args):
        raise AssertionError("unexpected model call")

    monkeypatch.setattr(OpenAICompatibleGateway, "complete", reject)
    report = await run_demo(tmp_path, task="lookup", model="mock", hybrid=True)
    assert report["status"] == "verified" and report["inference_calls"] == 0


async def test_cannot_silently_switch_model_modes(tmp_path: Path):
    with pytest.raises(ValueError):
        await run_demo(tmp_path, model="mock", react=True, hybrid=True)
    with pytest.raises(ValueError):
        await run_demo(tmp_path, hybrid=True)


@pytest.mark.browser
async def test_transfer_rejects_missing_crop_and_bad_cache_count(tmp_path):
    from evals.webbench.check_transfer import verify_grounding

    rec = Recorder('{"choice":"A"}')
    grounder = Grounder(TextResolver(rec), tmp_path, capture=True, max_calls=1)
    async with async_playwright() as pw:
        browser = await pw.chromium.launch()
        try:
            page = await browser.new_page()
            await page.set_content("<footer><a href='https://example.org'>翻一页</a></footer>")
            with pytest.raises(ToolExecutionError, match="outside_current_table"):
                await grounder.control(page, "customers", "next")
            with pytest.raises(ToolExecutionError, match="grounding_limit"):
                await grounder.control(page, "tickets", "next")
        finally:
            await browser.close()
    info = grounder.close("tool_error")
    verify_grounding(tmp_path, info)
    with pytest.raises(ValueError):
        verify_grounding(tmp_path, {**info, "cache_hits": 4})
    (tmp_path / "grounding" / "01-A.png").unlink()
    with pytest.raises(ValueError):
        verify_grounding(tmp_path, info)


def test_differentiate_raw_from_guarded_intent():
    from evals.webbench.check_transfer import language_row

    case = dict(id="demo", text="他的工单", action="clarify", goal=None)
    result = dict(action="clarify", goal=None, raw={"action": "execute", "goal": {}})
    row = language_row("test", "fresh", case, result)
    assert row["match"] and not row["raw_match"]


@pytest.mark.browser
async def test_replay_of_unread_header_does_not_count_page_as_read(tmp_path):
    from browserops_agent.webdemo import export_replay

    report = await run_demo(tmp_path, layout="semantic", recover=True)
    assert report["failure"] == "unexpected_page_data" and report["pages"] == 0
    export_replay(tmp_path, report)
    async with async_playwright() as pw:
        browser = await pw.chromium.launch()
        try:
            page = await browser.new_page()
            await page.goto((tmp_path / "replay.html").as_uri())
            assert "未计入结果" in await page.locator("#focus").inner_text()
            assert "已读 0 页" in await page.locator("#summary").inner_text()
            assert await page.locator("#screen").is_visible()
            await page.locator("#screen").evaluate("image => image.decode()")
        finally:
            await browser.close()
