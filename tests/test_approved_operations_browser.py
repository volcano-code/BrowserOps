"""Human approval, explicit execution and lost-ack recovery in real Chromium."""

from __future__ import annotations

import os
import socket
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
import uvicorn
from playwright.async_api import Page, Route, async_playwright, expect

from browserops_demo.app import create_app
from browserops_demo.identity import IdentityStore
from browserops_demo.security import SecurityConfig
from browserops_demo.workspaces import WorkspaceRegistry

PASSWORD = "operation-browser-test-password"
TITLE = "Schedule the approved customer follow-up"
REASON = "Review the open support ticket with the customer before scheduling the next call."


@dataclass(frozen=True)
class OperationWorkbench:
    origin: str
    registry: WorkspaceRegistry
    users: dict[str, str]


@pytest.fixture
def operation_workbench(tmp_path: Path) -> Iterator[OperationWorkbench]:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    origin = f"http://127.0.0.1:{sock.getsockname()[1]}"
    config = SecurityConfig(
        mode="secure",
        data_dir=tmp_path / "secure",
        public_origin=origin,
        allow_insecure_http=True,
    )
    identity = IdentityStore(config.identity_path)
    registry = WorkspaceRegistry(config, identity)
    registry.provision("alpha", "Alpha workspace")
    users = {}
    for role in ("admin", "operator", "approver"):
        user = identity.create_user(role, PASSWORD, f"Operations {role.title()}")
        identity.set_membership(user["id"], "alpha", role)
        users[role] = user["id"]
    server = uvicorn.Server(
        uvicorn.Config(create_app(config, identity, registry), log_level="error")
    )
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started and thread.is_alive() and time.monotonic() < deadline:
        time.sleep(0.01)
    try:
        assert server.started, "approved operations workbench server did not start"
        yield OperationWorkbench(origin, registry, users)
    finally:
        server.should_exit = True
        thread.join(timeout=5)
        sock.close()
        registry.close()
        identity.close()


def screenshot_path(name: str) -> str:
    directory = Path("artifacts")
    directory.mkdir(exist_ok=True)
    return str(directory / f"operations-{name}.png")


async def login(page: Page, workbench: OperationWorkbench, role: str = "admin") -> None:
    await page.goto(workbench.origin)
    await expect(page.locator("#login-submit")).to_be_enabled()
    await page.locator("#login-username").fill(role)
    await page.locator("#login-password").fill(PASSWORD)
    await page.locator("#login-submit").click()
    await expect(page.locator("#workspace-shell")).to_be_visible()
    await expect(page.locator("#workspace-role")).to_have_text(role)


async def logout(page: Page) -> None:
    await page.locator("#logout-button").click()
    await expect(page.locator("#auth-panel")).to_be_visible()
    await expect(page.locator("#approval-list")).to_be_empty()


async def propose(page: Page) -> dict[str, Any]:
    await page.locator('#overview-customer-rows [data-propose="CUST-0005"]').click()
    await expect(page.locator("#proposal-intro")).to_contain_text(
        "Approval and execution are separate"
    )
    await page.locator("#proposal-title").fill(TITLE)
    await page.locator("#proposal-reason").fill(REASON)
    async with page.expect_response(
        lambda response: response.url.endswith("/approvals") and response.request.method == "POST"
    ) as submitted:
        await page.locator("#submit-proposal").click()
    response = await submitted.value
    assert response.status == 201
    result = await response.json()
    assert result["created"] is True
    await expect(page.locator("#proposal-dialog")).not_to_be_visible()
    await page.locator('.nav-item[data-view="approvals"]').click()
    return result["approval"]


async def approve(page: Page, approval: dict[str, Any]) -> dict[str, Any]:
    card = page.locator(f'[data-approval-id="{approval["id"]}"]')
    async with page.expect_response(
        lambda response: response.url.endswith(f'/approvals/{approval["id"]}/approve')
    ) as decision:
        await card.locator('[data-decision="approve"]').click()
    response = await decision.value
    assert response.status == 200
    assert response.request.post_data_json == {
        "payload_sha256": approval["operation"]["payload_sha256"]
    }
    body = await response.json()
    assert body["changed"] is True
    assert "followup" not in body
    await expect(card.locator("[data-operation-status]")).to_have_text("Ready to execute")
    return body["operation"]


@pytest.mark.browser
@pytest.mark.asyncio
async def test_human_review_and_execution_are_separate_and_survive_reload(
    operation_workbench: OperationWorkbench,
) -> None:
    workbench = operation_workbench
    store = workbench.registry.get("alpha").store
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(
            executable_path=os.getenv("BROWSEROPS_CHROMIUM_EXECUTABLE") or None
        )
        page = await browser.new_page(viewport={"width": 1440, "height": 1100})
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        try:
            await login(page, workbench, "operator")
            approval = await propose(page)
            operation = approval["operation"]
            card = page.locator(f'[data-approval-id="{approval["id"]}"]')
            assert operation["payload"]["title"] == TITLE
            assert operation["payload"]["reason"] == REASON
            assert operation["payload"]["customer_snapshot"]["id"] == "CUST-0005"
            assert operation["created_by"] == workbench.users["operator"]
            assert store.list_followups() == []
            await expect(card.locator("[data-operation-status]")).to_have_text("Awaiting approval")
            await expect(card.locator(".operation-facts")).to_contain_text("CUST-0005")
            await expect(card.locator(".operation-facts")).to_contain_text("Approval expires")
            await expect(card.locator("[data-decision]")).to_have_count(0)
            await expect(card.locator("[data-operation-action]")).to_have_count(0)

            await logout(page)
            await login(page, workbench, "approver")
            await page.locator('.nav-item[data-view="approvals"]').click()
            await expect(card).to_contain_text(TITLE)
            await expect(card).to_contain_text(REASON)
            await page.screenshot(path=screenshot_path("review-desktop"), full_page=True)
            ready = await approve(page, approval)
            assert ready["approved_by"] == workbench.users["approver"]
            assert ready["id"] == operation["id"]
            assert ready["payload_sha256"] == operation["payload_sha256"]
            assert store.list_followups() == []
            await expect(card.locator('[data-operation-action="execute"]')).to_have_count(0)
            await expect(card.locator('[data-operation-action="revoke"]')).to_be_enabled()

            await logout(page)
            await login(page, workbench, "operator")
            await page.locator('.nav-item[data-view="approvals"]').click()
            await expect(card.locator('[data-operation-action="revoke"]')).to_have_count(0)
            async with page.expect_response(
                lambda response: response.url.endswith(f'/api/operations/{operation["id"]}/execute')
            ) as execution:
                await card.locator('[data-operation-action="execute"]').click()
            response = await execution.value
            assert response.status == 200
            assert response.request.post_data_json == {
                "payload_sha256": operation["payload_sha256"]
            }
            receipt = await response.json()
            assert receipt["created"] is True and receipt["verified"] is True
            assert receipt["operation"]["executed_by"] == workbench.users["operator"]
            followups = store.list_followups()
            assert len(followups) == 1 and followups[0]["title"] == TITLE
            await expect(card.locator("[data-operation-status]")).to_have_text("Verified")
            await expect(card.locator(".operation-result")).to_contain_text(followups[0]["id"])
            await expect(card.locator('[data-operation-action="execute"]')).to_have_count(0)
            await card.locator("[data-operation-history]").click()
            await expect(card.locator(".operation-history ol")).to_contain_text("committed")
            await expect(card.locator(".operation-history ol")).to_contain_text("verified")
            await page.screenshot(path=screenshot_path("verified-desktop"), full_page=True)
            await page.set_viewport_size({"width": 390, "height": 844})
            await page.screenshot(path=screenshot_path("verified-mobile"), full_page=True)
            assert await page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")

            await page.reload()
            await expect(page.locator("#workspace-shell")).to_be_visible()
            await page.locator('.nav-item[data-view="approvals"]').click()
            await expect(card.locator("[data-operation-status]")).to_have_text("Verified")
            await expect(card.locator('[data-operation-action="execute"]')).to_have_count(0)
            assert len(store.list_followups()) == 1
            assert errors == []
        finally:
            await browser.close()


@pytest.mark.browser
@pytest.mark.asyncio
async def test_lost_execution_ack_recovers_same_operation_without_duplicate_write(
    operation_workbench: OperationWorkbench,
) -> None:
    workbench = operation_workbench
    store = workbench.registry.get("alpha").store
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(
            executable_path=os.getenv("BROWSEROPS_CHROMIUM_EXECUTABLE") or None
        )
        page = await browser.new_page(viewport={"width": 1280, "height": 1000})
        try:
            await login(page, workbench)
            approval = await propose(page)
            operation = await approve(page, approval)
            card = page.locator(f'[data-approval-id="{approval["id"]}"]')
            execute_path = f'/api/operations/{operation["id"]}/execute'
            acknowledgements: list[dict[str, Any]] = []

            async def lose_ack(route: Route) -> None:
                response = await route.fetch()
                acknowledgements.append(await response.json())
                await route.abort("failed")

            await page.route(f"**{execute_path}", lose_ack)
            await card.locator('[data-operation-action="execute"]').click()
            await expect(card.locator("[data-operation-status]")).to_have_text("Verified")
            assert len(acknowledgements) == 1
            assert acknowledgements[0]["created"] is True
            assert len(store.list_followups()) == 1
            followup_id = store.list_followups()[0]["id"]
            await expect(card.locator(".operation-result")).to_contain_text(followup_id)
            await page.screenshot(path=screenshot_path("lost-ack-recovered"), full_page=True)
            await page.unroute(f"**{execute_path}", lose_ack)

            await page.reload()
            await expect(page.locator("#workspace-shell")).to_be_visible()
            await page.locator('.nav-item[data-view="approvals"]').click()
            await expect(card.locator("[data-operation-status]")).to_have_text("Verified")
            session = await (await page.request.get(f"{workbench.origin}/api/auth/session")).json()
            replay = await page.request.post(
                f"{workbench.origin}{execute_path}",
                headers={
                    "Origin": workbench.origin,
                    "X-Workspace-ID": "alpha",
                    "X-CSRF-Token": session["csrf_token"],
                },
                data={"payload_sha256": operation["payload_sha256"]},
            )
            assert replay.status == 200
            receipt = await replay.json()
            assert receipt["created"] is False and receipt["verified"] is True
            assert receipt["followup"]["id"] == followup_id
            assert len(store.list_followups()) == 1
        finally:
            await browser.close()


@pytest.mark.browser
@pytest.mark.asyncio
async def test_pending_confirmation_offers_verification_without_another_execution(
    operation_workbench: OperationWorkbench, monkeypatch: pytest.MonkeyPatch
) -> None:
    workbench = operation_workbench
    store = workbench.registry.get("alpha").store
    verify_saved = store.verify_operation
    checks = 0

    def unavailable_once(*args: Any, **kwargs: Any) -> dict[str, Any]:
        nonlocal checks
        checks += 1
        if checks == 1:
            raise OSError("synthetic readback interruption")
        return verify_saved(*args, **kwargs)

    monkeypatch.setattr(store, "verify_operation", unavailable_once)
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(
            executable_path=os.getenv("BROWSEROPS_CHROMIUM_EXECUTABLE") or None
        )
        page = await browser.new_page(viewport={"width": 1280, "height": 1000})
        try:
            await login(page, workbench)
            approval = await propose(page)
            operation = await approve(page, approval)
            card = page.locator(f'[data-approval-id="{approval["id"]}"]')
            async with page.expect_response(
                lambda response: response.url.endswith(f'/api/operations/{operation["id"]}/execute')
            ) as execution:
                await card.locator('[data-operation-action="execute"]').click()
            receipt = await (await execution.value).json()
            assert receipt["created"] is True and receipt["verified"] is False
            assert receipt["verification_status"] == "pending"
            await expect(card.locator("[data-operation-status]")).to_have_text(
                "Saved · confirmation pending"
            )
            await expect(card.locator('[data-operation-action="execute"]')).to_have_count(0)
            await expect(card.locator('[data-operation-action="verify"]')).to_be_enabled()
            assert len(store.list_followups()) == 1
            await page.screenshot(path=screenshot_path("confirmation-pending"), full_page=True)
            async with page.expect_response(
                lambda response: response.url.endswith(f'/api/operations/{operation["id"]}/verify')
            ) as confirmation:
                await card.locator('[data-operation-action="verify"]').click()
            rechecked = await (await confirmation.value).json()
            assert rechecked["created"] is False and rechecked["verified"] is True
            await expect(card.locator("[data-operation-status]")).to_have_text("Verified")
            assert checks == 2
            assert len(store.list_followups()) == 1
        finally:
            await browser.close()
