"""The CI replay is offline. Only an explicit local switch permits real inference."""
import asyncio
import hashlib
import json
import os
import sqlite3
from pathlib import Path

import pytest
from playwright.async_api import async_playwright, expect
from test_secure_workbench_browser import login, screenshot_path
from test_secure_workbench_browser import secure_workbench as secure_workbench

from browserops_agent.evaluation_data import _SUPPORT_TICKETS
from browserops_agent.gateway import GatewayConfig, ModelReply, ModelUsage, OpenAICompatibleGateway
from browserops_agent.grader import DemoReadOnlyGrader
from browserops_agent.intent import INTENT_PROMPT
from browserops_agent.worker import process_one_run

REPLAY = json.loads((Path(__file__).parent / "data/qwen3-local-intents.json").read_bytes())
CASES = REPLAY["cases"]


@pytest.fixture
def intent_provider(monkeypatch):
    assert hashlib.sha256(INTENT_PROMPT.encode()).hexdigest() == REPLAY["prompt_sha256"]
    monkeypatch.setenv("BROWSEROPS_INTENT_ENABLED", "1")
    if os.getenv("BROWSEROPS_TEST_LOCAL_OLLAMA") == "1":
        cfg = GatewayConfig.from_env()
        assert cfg.protocol == "ollama" and cfg.model == CASES[0]["model"]
        return
    for key in tuple(os.environ):
        if key.startswith("BROWSEROPS_MODEL_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("BROWSEROPS_MODEL_BASE_URL", "http://127.0.0.1:9/v1")
    monkeypatch.setenv("BROWSEROPS_MODEL_NAME", "replay")

    async def complete(self, request):
        payload = json.loads(request.messages[-1]["content"])
        case, = [c for c in CASES if c["text"] == payload["instruction"]
                 and c["clarification"] == payload.get("clarification")]
        return ModelReply(json.dumps(case["response"]), case["model"], ModelUsage(**case["usage"]))

    monkeypatch.setattr(OpenAICompatibleGateway, "complete", complete)


async def submit(page, route):
    async with page.expect_response(
        lambda r: r.url.endswith("/api/agent/intents/" + route) and r.request.method == "POST",
    ) as response:
        await page.locator("#intent-confirm" if route == "confirm" else "#intent-parse").click()
    reply = await response.value
    assert reply.ok
    return await reply.json()


@pytest.mark.browser
@pytest.mark.parametrize("isolated", [False, pytest.param(True, marks=pytest.mark.isolation)])
async def test_chinese_request_to_verified_rows(secure_workbench, intent_provider, isolated):
    wb = secure_workbench
    alpha, beta = wb.registry.get("alpha"), wb.registry.get("beta")
    with sqlite3.connect(alpha.database_path) as db:
        db.executemany("INSERT INTO tickets VALUES (?,?,?,?,?,?)", _SUPPORT_TICKETS)
    grader = DemoReadOnlyGrader(alpha.database_path)
    baseline = grader.capture()
    other = DemoReadOnlyGrader(beta.database_path).capture()
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(
            executable_path=os.getenv("BROWSEROPS_CHROMIUM_EXECUTABLE") or None,
        )
        try:
            page = await browser.new_page(viewport={"width": 1440, "height": 1040})
            await login(page, wb)
            await page.locator('[data-view="agent-runs"]').click()
            for index, pos in enumerate([0, 1, 2, 4]):
                await page.locator("#intent-instruction").fill(CASES[pos]["text"])
                data = await submit(page, "preview")
                assert len(alpha.store.list_agent_runs()) == index
                if pos == 4:
                    assert data["action"] == "refuse" and "preview_id" not in data
                    await expect(page.locator("#intent-confirm")).to_be_hidden()
                    break
                if pos == 2:
                    assert data["action"] == "clarify"
                    await page.locator("#intent-reply").fill(CASES[3]["clarification"])
                    data = await submit(page, "clarify")
                    assert len(alpha.store.list_agent_runs()) == index
                assert data["action"] == "execute"
                assert data["goal"] == {
                    "kind": "customer_followup_candidates",
                    "priority": "high" if pos == 0 else None,
                    "inactive_days": 14, "min_open_tickets": 1, "high_priority_only": pos == 1,
                }
                preview = page.locator("#intent-result")
                await expect(preview).to_contain_text(
                    "仅高优先级工单" if pos == 1 else "工单优先级不限",
                    timeout=1500,
                )
                created = await submit(page, "confirm")
                run = created["run"]
                assert created["created"] and run["task"]["goal"] == data["goal"]
                assert run["provider"] == "fixture" and run["submitted_by"] == wb.operator_id
                assert len(alpha.store.list_agent_runs()) == index + 1
                if not isolated:
                    continue
                result = await asyncio.to_thread(
                    process_one_run, run_id=run["id"], workspace_id="alpha",
                    registry=wb.registry, identity=wb.identity,
                )
                assert result and result["status"] == "verified"
                assert result["evidence"]["status"] == "ready"
                saved = alpha.store.get_agent_run(run["id"])
                folder = Path(saved["artifact_dir"])
                assert json.loads((folder / "isolation-report.json").read_bytes())["enforced"]
                outcome = json.loads(saved["result_json"])
                ids = {row["id"] for row in outcome["answer"]["rows"]}
                assert len(ids) == (8, 4, 32)[pos]
                if pos < 2:
                    assert ("CUST-0020" in ids) == (pos == 0)
                    assert ("CUST-0016" in ids) == (pos == 1)
                card = page.locator(f'[data-run-id="{run["id"]}"]')
                await expect(card.locator("[data-run-status]")).to_have_text(
                    "Verified", timeout=15000,
                )
                await card.locator("[data-run-detail]").click()
                await expect(page.locator(".agent-result-table tbody tr")).to_have_count(len(ids))
                await expect(page.locator(".agent-grade")).to_contain_text("Passed")
                await page.screenshot(path=screenshot_path(f"zh-verified-{pos}"), full_page=True)
        finally:
            await browser.close()
    assert grader.capture().sha256 == baseline.sha256
    assert DemoReadOnlyGrader(beta.database_path).capture().sha256 == other.sha256
    assert not beta.store.list_agent_runs()
