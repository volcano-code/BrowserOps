"""Workspace page reads, portable evidence and an offline Ollama protocol fixture."""

import asyncio
import json
import os
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from playwright.async_api import async_playwright, expect
from test_intent_end_to_end import submit
from test_secure_workbench_browser import login, screenshot_path
from test_secure_workbench_browser import secure_workbench as secure_workbench

from browserops_agent.contracts import FindTickets
from browserops_agent.demo import DemoSandbox
from browserops_agent.webreader import PageReader
from browserops_agent.workbench_pages import page_policy
from browserops_agent.worker import process_one_run
from browserops_browser import ControlledBrowserSession
from browserops_browser.policy import NavigationBlocked
from browserops_core.evidence import EvidenceError, build_evidence_archive
from browserops_demo.store import DemoStore


def test_legacy_read_path_is_preserved(tmp_path):
    path = tmp_path / "queue.db"
    db = DemoStore(path)
    args = dict(
        run_id="old",
        task_id="A",
        task_json=json.dumps(
            dict(
                task_id="A",
                instruction="lookup",
                goal=dict(kind="customer_lookup", customer_id="CUST-0005"),
            )
        ),
        idempotency_key="same-query",
        provider="fixture",
        workspace_id="alpha",
        submitted_by="operator",
    )
    db.create_agent_run(**args)
    db.close()
    with sqlite3.connect(path) as c:
        c.execute("ALTER TABLE agent_runs DROP COLUMN read_path")
        c.execute("UPDATE browserops_schema_meta SET version=3 WHERE name='agent_queue'")
    db = DemoStore(path)
    try:
        assert db.get_agent_run("old")["read_path"] == "api"
        with pytest.raises(ValueError, match="idempotency"):
            db.create_agent_run(**args, read_path="pages")
    finally:
        db.close()


@pytest.mark.browser
async def test_rendered_ticket_read_through_host_broker(tmp_path):
    with DemoSandbox(tmp_path / "server") as site:
        origin = site.origin
        policy = page_policy("fixture")
        with pytest.raises(NavigationBlocked):
            policy.assert_request(origin + "/tickets")
        async with ControlledBrowserSession(
            {origin}, tmp_path / "run", origin_policies={origin: policy}
        ) as session:
            reader = PageReader(
                session.page, origin, "classic", tmp_path / "run", controlled=session
            )
            actual = await reader.execute(
                FindTickets(name="support.find_tickets", customer_id=None, status="open")
            )
            assert len(actual["rows"]) > 10 and len(reader.pages) > 1
            assert all(p["opened_details"] for p in reader.pages)
            assert not session.blocked_requests


@pytest.fixture
def local_protocol(monkeypatch):
    class Reply(BaseHTTPRequestHandler):
        def do_POST(self):
            req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            data = req["messages"][-1]["content"]
            if "instruction" in data:
                reply = dict(
                    action="execute",
                    goal=dict(kind="customer_lookup", customer_id="CUST-0005"),
                    missing_fields=[],
                    message="",
                )
            else:
                assert "客户代码" in data and "CUST-0005" not in data
                reply = dict(choice="A")
            body = json.dumps(
                dict(
                    done=True,
                    done_reason="stop",
                    model=req["model"],
                    message=dict(role="assistant", content=json.dumps(reply)),
                    prompt_eval_count=20,
                    eval_count=6,
                )
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    for key in tuple(os.environ):
        if key.startswith("BROWSEROPS_MODEL_"):
            monkeypatch.delenv(key)
    with ThreadingHTTPServer(("127.0.0.1", 0), Reply) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        monkeypatch.setenv("BROWSEROPS_MODEL_PROTOCOL", "ollama")
        monkeypatch.setenv("BROWSEROPS_MODEL_BASE_URL", f"http://127.0.0.1:{server.server_port}")
        monkeypatch.setenv("BROWSEROPS_MODEL_NAME", "offline-fixture")
        monkeypatch.setenv("BROWSEROPS_AGENT_ALLOW_COMPATIBLE", "1")
        monkeypatch.setenv("BROWSEROPS_INTENT_ENABLED", "1")
        try:
            yield
        finally:
            server.shutdown()
            thread.join(timeout=3)


@pytest.mark.browser
@pytest.mark.isolation
async def test_isolated_semantic_read_and_archive_replay(
    secure_workbench, local_protocol, tmp_path
):
    wb = secure_workbench
    async with async_playwright() as pw:
        browser = await pw.chromium.launch()
        try:
            page = await browser.new_page(viewport=dict(width=1400, height=1000))
            await login(page, wb)
            await page.locator('[data-view="agent-runs"]').click()
            await expect(page.locator("#intent-form")).to_be_visible()
            await page.locator("#intent-provider").select_option("compatible")
            await page.locator("#intent-instruction").fill("请打开 CUST-0005 的客户档案")
            assert (await submit(page, "preview"))["action"] == "execute"
            run = (await submit(page, "confirm"))["run"]
            assert run["read_path"] == "pages"
            rid = run["id"]
            outcome = await asyncio.to_thread(
                process_one_run,
                run_id=rid,
                workspace_id="alpha",
                registry=wb.registry,
                identity=wb.identity,
            )
            assert outcome["status"] == "verified" and outcome["evidence"]["status"] == "ready"
            record = wb.registry.get("alpha").store.get_agent_run(rid)
            web = json.loads(record["result_json"])["web"]
            assert web["grounding"]["calls"] == 1 and web["verified_rows"] == 1
            assert json.loads((Path(record["artifact_dir"]) / "isolation-report.json").read_text())[
                "enforced"
            ]
            await page.locator("#refresh-agent-runs").click()
            card = page.locator(f'[data-run-id="{rid}"]')
            await expect(card.locator("[data-run-status]")).to_have_text("Verified", timeout=15000)
            await card.locator("[data-run-detail]").click()
            await expect(page.locator(".page-read-summary")).to_contain_text("SQL 匹配 1 条")
            async with page.expect_download() as download:
                await page.locator("[data-page-replay]").click()
            html = tmp_path / "verified.html"
            await (await download.value).save_as(html)
            await page.screenshot(path=screenshot_path("page-workbench"), full_page=True)
            replay = await browser.new_page()
            await replay.goto(html.as_uri())
            await replay.get_by_role("button", name="CUST-0005", exact=True).click()
            await expect(replay.locator("#focus")).to_contain_text("CUST-0005")
            await replay.locator("#screen").evaluate("i=>i.decode()")
            assert "客户代码" in await replay.locator("#decisions").inner_text()
            await replay.screenshot(path=screenshot_path("page-replay"), full_page=True)
            # Once sealed the replay uses the archive. Damaged raw screenshots
            # must fail a new capture without invalidating the stored download.
            ctx = wb.registry.get("alpha")
            attempt = Path(record["artifact_dir"])
            (attempt / "customers-01.png").write_bytes(b"damaged")
            with pytest.raises(EvidenceError, match="evidence_artifact_mismatch"):
                build_evidence_archive(
                    directory=attempt, artifact_root=ctx.artifact_root, run=record,
                    workspace_id="alpha", data_binding=ctx.data_binding,
                )
            repeat = await page.request.get(
                f"{wb.origin}/api/agent/runs/{rid}/evidence/replay",
                headers={"X-Workspace-ID": "alpha"},
            )
            assert repeat.ok and await repeat.body() == html.read_bytes()
            wb.identity.set_membership(wb.operator_id, "alpha", "viewer")
            denied = await page.request.get(
                f"{wb.origin}/api/agent/runs/{rid}/evidence/replay",
                headers={"X-Workspace-ID": "alpha"},
            )
            assert denied.status == 403
        finally:
            await browser.close()
