"""Real workbench form, cancellation, refresh, and lost-response retry flows."""

from __future__ import annotations

import asyncio
import os
import socket
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
import uvicorn
from playwright.async_api import Route, async_playwright, expect

import browserops_demo.app as app_module
from browserops_agent.worker import process_one_run
from browserops_demo.security import SecurityConfig
from browserops_demo.store import DemoStore


@pytest.fixture(autouse=True)
def explicit_demo_worker_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BROWSEROPS_AUTH_MODE", "demo")


@pytest.fixture
def workbench_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[str, DemoStore]]:
    queue = DemoStore(tmp_path / "workbench.sqlite3")
    monkeypatch.setattr(app_module, "store", queue)
    monkeypatch.delenv("BROWSEROPS_AGENT_ALLOW_COMPATIBLE", raising=False)
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(
            app_module.create_app(SecurityConfig(mode="demo")),
            host="127.0.0.1",
            port=port,
            log_level="error",
        )
    )
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started and thread.is_alive() and time.monotonic() < deadline:
        time.sleep(0.01)
    if not server.started:
        server.should_exit = True
        thread.join(timeout=5)
        sock.close()
        queue.close()
        raise RuntimeError("workbench server did not start")
    origin = f"http://127.0.0.1:{port}"
    monkeypatch.setenv("BROWSEROPS_AGENT_ORIGIN", origin)
    try:
        yield origin, queue
    finally:
        server.should_exit = True
        thread.join(timeout=5)
        sock.close()
        queue.close()


def screenshot_path(name: str) -> str:
    directory = Path("artifacts")
    directory.mkdir(exist_ok=True)
    return str(directory / f"workbench-{name}.png")


@pytest.mark.browser
@pytest.mark.asyncio
async def test_workbench_submits_executes_and_auto_refreshes_verified_result(
    workbench_server: tuple[str, DemoStore], tmp_path: Path
) -> None:
    origin, queue = workbench_server
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(
            executable_path=os.getenv("BROWSEROPS_CHROMIUM_EXECUTABLE") or None
        )
        page = await browser.new_page(viewport={"width": 1440, "height": 1100})
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        try:
            await page.goto(origin)
            await page.locator('[data-view="agent-runs"]').click()
            await page.locator("#agent-task-id").fill("WORKBENCH-CUSTOMER-001")
            await page.locator("#agent-task-kind").select_option("customer_lookup")
            await expect(page.locator("#agent-inactive-days")).to_be_disabled()
            await expect(page.locator("#agent-ticket-customer-id")).to_be_disabled()
            async with page.expect_response(
                lambda response: (
                    response.url.endswith("/api/agent/runs") and response.request.method == "POST"
                )
            ) as submission:
                await page.locator("#agent-submit").click()
            response = await submission.value
            assert response.status == 202
            run_id = (await response.json())["run"]["id"]
            card = page.locator(f'[data-run-id="{run_id}"]')
            await expect(card.locator("[data-run-status]")).to_have_text("Queued")

            result = await asyncio.to_thread(
                process_one_run, run_id=run_id, output_root=tmp_path / "evidence", queue=queue
            )
            assert result is not None and result["status"] == "verified", result
            # No refresh click: the visible workbench must notice completion itself.
            await expect(card.locator("[data-run-status]")).to_have_text("Verified", timeout=15000)
            await expect(card.locator(".agent-attempts")).to_have_text("Attempts: 1 / 3")
            await card.locator("[data-run-detail]").click()
            detail = page.locator("#agent-detail")
            await expect(detail.locator(".agent-result-table tbody tr")).to_have_count(1)
            await expect(detail.locator(".agent-result-table tbody")).to_contain_text("CUST-0005")
            await expect(detail.locator(".agent-grade")).to_contain_text("Passed")
            await expect(detail.locator(".agent-timeline")).to_contain_text("Result verified")
            await page.screenshot(path=screenshot_path("verified-desktop"), full_page=True)
            await page.set_viewport_size({"width": 390, "height": 844})
            await page.screenshot(path=screenshot_path("verified-mobile"), full_page=True)
            assert await page.evaluate(
                "document.documentElement.scrollWidth <= window.innerWidth"
            ), "workbench overflows the mobile viewport"
            assert errors == []
        finally:
            await browser.close()


@pytest.mark.browser
@pytest.mark.asyncio
async def test_workbench_cancels_queued_task_and_disables_hidden_validation(
    workbench_server: tuple[str, DemoStore],
) -> None:
    origin, queue = workbench_server
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(
            executable_path=os.getenv("BROWSEROPS_CHROMIUM_EXECUTABLE") or None
        )
        page = await browser.new_page(viewport={"width": 1280, "height": 1000})
        try:
            await page.goto(origin)
            await page.locator('[data-view="agent-runs"]').click()
            # An invalid value in a previously active group must not block this form.
            await page.locator("#agent-inactive-days").fill("999")
            await page.locator("#agent-task-kind").select_option("ticket_lookup")
            await page.locator("#agent-task-id").fill("WORKBENCH-CANCEL-001")
            await expect(page.locator("#agent-instruction")).to_have_value(
                "Find all open support tickets and return complete ticket records."
            )
            async with page.expect_response(
                lambda response: (
                    response.url.endswith("/api/agent/runs") and response.request.method == "POST"
                )
            ) as submission:
                await page.locator("#agent-submit").click()
            response = await submission.value
            run_id = (await response.json())["run"]["id"]
            card = page.locator(f'[data-run-id="{run_id}"]')
            await card.locator("[data-cancel-run]").click()
            await expect(card.locator("[data-run-status]")).to_have_text("Cancelled")
            await expect(card.locator("[data-cancel-run]")).to_have_count(0)
            assert queue.claim_next_agent_run(worker_id="cancelled-ui-worker") is None
            await card.locator("[data-run-detail]").click()
            await expect(page.locator(".agent-timeline")).to_contain_text("Task cancelled")
            await page.screenshot(path=screenshot_path("cancelled"), full_page=True)
        finally:
            await browser.close()


@pytest.mark.browser
@pytest.mark.asyncio
async def test_workbench_reuses_idempotency_key_after_lost_submission_response(
    workbench_server: tuple[str, DemoStore],
) -> None:
    origin, queue = workbench_server
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(
            executable_path=os.getenv("BROWSEROPS_CHROMIUM_EXECUTABLE") or None
        )
        page = await browser.new_page()
        submitted_keys: list[str] = []

        async def lose_first_response(route: Route) -> None:
            if route.request.method != "POST":
                await route.continue_()
                return
            submitted_keys.append(route.request.headers["idempotency-key"])
            response = await route.fetch()
            if len(submitted_keys) == 1:
                # The server accepted this request; only its acknowledgement is lost.
                await route.abort("failed")
            else:
                await route.fulfill(response=response)

        try:
            await page.route("**/api/agent/runs", lose_first_response)
            await page.goto(origin)
            await page.locator('[data-view="agent-runs"]').click()
            await page.locator("#agent-task-id").fill("WORKBENCH-RETRY-001")
            await page.locator("#agent-submit").click()
            await expect(page.locator("#notice")).to_have_class("notice error")
            await expect(page.locator("#agent-submit")).to_be_enabled()
            assert len(queue.list_agent_runs()) == 1
            await page.locator("#agent-submit").click()
            await expect(page.locator("#notice")).to_contain_text("Task already queued")
            assert len(submitted_keys) == 2
            assert submitted_keys[0] == submitted_keys[1]
            assert len(queue.list_agent_runs()) == 1
        finally:
            await browser.close()
