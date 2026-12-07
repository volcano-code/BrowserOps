"""Real browser coverage for session, role and workspace boundaries in the workbench."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import socket
import sqlite3
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
import uvicorn
from playwright.async_api import Page, Route, async_playwright, expect

from browserops_agent.grader import DemoReadOnlyGrader
from browserops_agent.trace import verify_journal
from browserops_agent.worker import process_one_run
from browserops_core.evidence import verify_evidence_archive
from browserops_demo.app import create_app
from browserops_demo.identity import IdentityStore
from browserops_demo.security import SecurityConfig
from browserops_demo.workspaces import WorkspaceRegistry

PASSWORD = "browser-test-password-2026"


@dataclass(frozen=True)
class SecureWorkbench:
    origin: str
    identity: IdentityStore
    registry: WorkspaceRegistry
    operator_id: str


@pytest.fixture
def secure_workbench(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[SecureWorkbench]:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    origin = f"http://127.0.0.1:{port}"
    config = SecurityConfig(
        mode="secure",
        data_dir=tmp_path / "secure",
        public_origin=origin,
        allow_insecure_http=True,
    )
    identity = IdentityStore(config.identity_path)
    registry = WorkspaceRegistry(config, identity)
    admin = identity.create_user("administrator", PASSWORD, "Workspace Administrator")
    operator = identity.create_user("operator", PASSWORD, "Olivia Operator")
    viewer = identity.create_user("viewer", PASSWORD, "Vera Viewer")
    for workspace_id, name in (("alpha", "Alpha workspace"), ("beta", "Beta workspace")):
        workspace = registry.provision(workspace_id, name)
        identity.set_membership(admin["id"], workspace_id, "admin")
        identity.set_membership(operator["id"], workspace_id, "operator")
        with sqlite3.connect(workspace.database_path) as database:
            database.execute("UPDATE customers SET name = ? || name", (f"{name.split()[0]} | ",))
    identity.set_membership(viewer["id"], "alpha", "viewer")
    monkeypatch.setenv("BROWSEROPS_AUTH_MODE", "secure")
    monkeypatch.setenv("BROWSEROPS_DATA_DIR", str(config.data_dir))
    monkeypatch.setenv("BROWSEROPS_PUBLIC_ORIGIN", origin)
    monkeypatch.setenv("BROWSEROPS_AGENT_ORIGIN", origin)
    monkeypatch.setenv("BROWSEROPS_ALLOW_INSECURE_HTTP", "1")
    monkeypatch.delenv("BROWSEROPS_AGENT_ALLOW_COMPATIBLE", raising=False)
    server = uvicorn.Server(
        uvicorn.Config(create_app(config, identity, registry), log_level="error")
    )
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started and thread.is_alive() and time.monotonic() < deadline:
        time.sleep(0.01)
    try:
        assert server.started, "secure workbench server did not start"
        yield SecureWorkbench(origin, identity, registry, operator["id"])
    finally:
        server.should_exit = True
        thread.join(timeout=5)
        sock.close()
        registry.close()
        identity.close()


def screenshot_path(name: str) -> str:
    directory = Path("artifacts")
    directory.mkdir(exist_ok=True)
    return str(directory / f"security-{name}.png")


async def login(
    page: Page,
    workbench: SecureWorkbench,
    username: str = "operator",
    *,
    capture_login: bool = False,
) -> None:
    await page.goto(workbench.origin)
    await expect(page.locator("#auth-panel")).to_be_visible()
    await expect(page.locator("#workspace-shell")).to_be_hidden()
    await expect(page.locator("#login-submit")).to_be_enabled()
    if capture_login:
        await page.screenshot(path=screenshot_path("login"), full_page=True)
    await page.locator("#login-username").fill(username)
    await page.locator("#login-password").fill(PASSWORD)
    await page.locator("#login-submit").click()
    await expect(page.locator("#workspace-shell")).to_be_visible()
    await expect(page.locator("#auth-panel")).to_be_hidden()
    await expect(page.locator("#workspace-select")).to_have_value("alpha")
    await expect(page.locator("#login-password")).to_have_value("")


@pytest.mark.browser
@pytest.mark.asyncio
async def test_secure_workbench_login_queue_verified_result_and_logout(
    secure_workbench: SecureWorkbench,
) -> None:
    workbench = secure_workbench
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(
            executable_path=os.getenv("BROWSEROPS_CHROMIUM_EXECUTABLE") or None
        )
        page = await browser.new_page(viewport={"width": 1440, "height": 1100})
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        try:
            await login(page, workbench)
            await expect(page.locator("#workspace-role")).to_have_text("operator")
            await expect(page.locator("#session-display-name")).to_have_text("Olivia Operator")
            assert await page.evaluate(
                "localStorage.length === 0 && sessionStorage.length === 0 && document.cookie === ''"
            )
            cookies = await page.context.cookies()
            session_cookie = next(
                item for item in cookies if item["name"] == "browserops-dev-session"
            )
            assert session_cookie["httpOnly"] and session_cookie["sameSite"] == "Strict"
            await page.locator('[data-view="agent-runs"]').click()
            await page.locator("#agent-task-id").fill("SECURE-WORKBENCH-001")
            await page.locator("#agent-task-kind").select_option("customer_lookup")
            async with page.expect_response(
                lambda response: (
                    response.url.endswith("/api/agent/runs") and response.request.method == "POST"
                )
            ) as submission:
                await page.locator("#agent-submit").click()
            response = await submission.value
            assert response.status == 202
            run = (await response.json())["run"]
            assert run["workspace_id"] == "alpha"
            assert run["submitted_by"] == workbench.operator_id
            card = page.locator(f'[data-run-id="{run["id"]}"]')
            await expect(card.locator("[data-run-status]")).to_have_text("Queued")
            result = await asyncio.to_thread(
                process_one_run,
                run_id=run["id"],
                workspace_id="alpha",
                registry=workbench.registry,
                identity=workbench.identity,
            )
            assert result is not None and result["status"] == "verified"
            assert result["evidence"]["status"] == "ready", result["evidence"]
            await expect(card.locator("[data-run-status]")).to_have_text("Verified", timeout=10000)
            await card.locator("[data-run-detail]").click()
            await expect(page.locator(".agent-result-table tbody tr")).to_have_count(1)
            await expect(page.locator(".agent-result-table tbody")).to_contain_text("Alpha | ")
            await expect(page.locator(".agent-result-table tbody")).not_to_contain_text("Beta | ")
            await expect(page.locator(".agent-grade")).to_contain_text("Passed")
            await expect(page.locator('[data-evidence-status="ready"]')).to_have_text("Saved")
            async with page.expect_download() as download_event:
                await page.locator("[data-evidence-download]").click()
            download = await download_event.value
            evidence_output = Path("artifacts/evidence-vault")
            evidence_output.mkdir(parents=True, exist_ok=True)
            exported = evidence_output / "verified-ui.zip"
            await download.save_as(str(exported))
            exported_bytes = exported.read_bytes()
            assert hashlib.sha256(exported_bytes).hexdigest() == result["evidence"][
                "archive_sha256"
            ]
            manifest = verify_evidence_archive(exported_bytes)
            assert manifest["run_id"] == run["id"] and manifest["terminal_status"] == "verified"
            assert manifest["evidence_kind"] == "completed"
            assert manifest["business_reverified"] is False
            (evidence_output / "verified-ui-manifest.json").write_text(
                json.dumps(manifest, indent=2, sort_keys=True) + "\n"
            )
            await expect(page.locator("#notice")).to_contain_text("verified and downloaded")
            await page.screenshot(path=screenshot_path("verified-desktop"), full_page=True)
            await page.set_viewport_size({"width": 390, "height": 844})
            await page.screenshot(path=screenshot_path("verified-mobile"), full_page=True)
            assert await page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            await page.locator("#logout-button").click()
            await expect(page.locator("#auth-panel")).to_be_visible()
            await expect(page.locator("#workspace-shell")).to_be_hidden()
            await expect(page.locator("#agent-run-list")).to_be_empty()
            await expect(page.locator("#agent-detail-content")).to_be_empty()
            unauthenticated = await page.request.get(
                f"{workbench.origin}/api/summary", headers={"X-Workspace-ID": "alpha"}
            )
            assert unauthenticated.status == 401
            assert not await page.context.cookies()
            assert errors == []
        finally:
            await browser.close()


@pytest.mark.browser
@pytest.mark.asyncio
async def test_viewer_controls_cannot_submit_cancel_propose_or_decide(
    secure_workbench: SecureWorkbench,
) -> None:
    workbench = secure_workbench
    queue = workbench.registry.get("alpha").store
    queue.create_agent_run(
        run_id="RUN-VIEWER-READONLY",
        task_id="VIEWER-READONLY-001",
        task_json='{"task_id":"VIEWER-READONLY-001","instruction":"Find customer CUST-0005.",'
        '"goal":{"kind":"customer_lookup","customer_id":"CUST-0005"}}',
        provider="fixture",
        idempotency_key="viewer-pending-task",
        submitted_by=workbench.operator_id,
        workspace_id="alpha",
    )
    queue.create_approval(
        customer_id="CUST-0005",
        title="A pending follow-up",
        reason="Review before any write.",
        idempotency_key="viewer-pending-approval",
        created_by=workbench.operator_id,
    )
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(
            executable_path=os.getenv("BROWSEROPS_CHROMIUM_EXECUTABLE") or None
        )
        page = await browser.new_page(viewport={"width": 1280, "height": 1000})
        try:
            await login(page, workbench, "viewer")
            await expect(page.locator("#workspace-role")).to_have_text("viewer")
            await expect(page.locator("[data-propose]").first).to_be_disabled()
            await page.locator('[data-view="agent-runs"]').click()
            await expect(page.locator("#agent-submit")).to_be_disabled()
            await expect(page.locator("#agent-task-id")).to_be_disabled()
            await expect(page.locator('[data-run-id="RUN-VIEWER-READONLY"]')).to_be_visible()
            await expect(page.locator("[data-cancel-run]")).to_have_count(0)
            await page.locator("[data-run-detail]").first.click()
            await expect(page.locator("[data-evidence-download]")).to_have_count(0)
            await expect(page.locator(".evidence-card")).to_contain_text(
                "An operator, approver, or administrator"
            )
            await page.locator("#agent-task-form").dispatch_event("submit")
            assert len(queue.list_agent_runs()) == 1
            session = await (await page.request.get(f"{workbench.origin}/api/auth/session")).json()
            forbidden = await page.request.post(
                f"{workbench.origin}/api/agent/runs/RUN-VIEWER-READONLY/cancel",
                headers={
                    "Origin": workbench.origin,
                    "X-Workspace-ID": "alpha",
                    "X-CSRF-Token": session["csrf_token"],
                },
            )
            assert forbidden.status == 403
            await page.locator('.nav-item[data-view="approvals"]').click()
            await expect(page.locator(".approval-card")).to_have_count(1)
            await expect(page.locator("[data-decision]")).to_have_count(0)
            await expect(page.locator('[data-view="workspace"]')).to_be_hidden()
            await page.screenshot(path=screenshot_path("viewer"), full_page=True)
        finally:
            await browser.close()


@pytest.mark.browser
@pytest.mark.asyncio
async def test_workspace_switch_rejects_late_old_workspace_response(
    secure_workbench: SecureWorkbench,
) -> None:
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(
            executable_path=os.getenv("BROWSEROPS_CHROMIUM_EXECUTABLE") or None
        )
        page = await browser.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        try:
            await login(page, secure_workbench)
            await expect(page.locator("#overview-customer-rows")).to_contain_text("Alpha | ")
            # This adversarial wrapper ignores abort and holds a genuine Alpha response.
            # A generation check must reject it even after Beta has already rendered.
            await page.evaluate("""() => {
                const original = window.fetch.bind(window);
                window.heldAlphaResponses = [];
                window.fetch = async (url, options = {}) => {
                    const headers = new Headers(options.headers);
                    if (String(url).startsWith('/crm/customers') &&
                        headers.get('X-Workspace-ID') === 'alpha') {
                        const response = await original(url, {...options, signal: undefined});
                        return new Promise(resolve => {
                            window.heldAlphaResponses.push(() => resolve(response));
                            document.documentElement.setAttribute(
                                'data-test-alpha-response-held', 'true'
                            );
                        });
                    }
                    return original(url, options);
                };
            }""")
            await page.locator('.nav-item[data-view="customers"]').click()
            await expect(page.locator("html")).to_have_attribute(
                "data-test-alpha-response-held", "true"
            )
            await page.locator("#workspace-select").select_option("beta")
            await expect(page.locator("#customer-rows")).to_contain_text("Beta | ")
            await expect(page.locator("#customer-rows")).not_to_contain_text("Alpha | ")
            await page.evaluate("window.heldAlphaResponses.splice(0).forEach(release => release())")
            await page.evaluate(
                "() => new Promise(resolve => "
                "requestAnimationFrame(() => requestAnimationFrame(resolve)))"
            )
            await expect(page.locator("#customer-rows")).to_contain_text("Beta | ")
            await expect(page.locator("#customer-rows")).not_to_contain_text("Alpha | ")
            await expect(page.locator("#overview-customer-rows")).not_to_contain_text("Alpha | ")
            await expect(page.locator("#workspace-select")).to_have_value("beta")
            await page.screenshot(path=screenshot_path("workspace-switch"), full_page=True)
            assert errors == []
        finally:
            await browser.close()


@pytest.mark.browser
@pytest.mark.asyncio
async def test_workspace_switch_clears_uncertain_submission_and_proposal_cancel_is_inert(
    secure_workbench: SecureWorkbench,
) -> None:
    workbench = secure_workbench
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(
            executable_path=os.getenv("BROWSEROPS_CHROMIUM_EXECUTABLE") or None
        )
        page = await browser.new_page()
        submissions: list[tuple[str, str]] = []

        async def lose_alpha_response(route: Route) -> None:
            if route.request.method != "POST":
                await route.continue_()
                return
            headers = route.request.headers
            submissions.append((headers["x-workspace-id"], headers["idempotency-key"]))
            response = await route.fetch()
            if headers["x-workspace-id"] == "alpha":
                await route.abort("failed")
            else:
                await route.fulfill(response=response)

        try:
            await login(page, workbench)
            await page.locator("[data-propose]").first.click()
            await expect(page.locator("#proposal-dialog")).to_be_visible()
            await page.locator("#proposal-dialog [data-close-proposal]").last.click()
            await expect(page.locator("#proposal-dialog")).not_to_be_visible()
            assert workbench.registry.get("alpha").store.list_approvals() == []
            await page.route("**/api/agent/runs", lose_alpha_response)
            await page.locator('[data-view="agent-runs"]').click()
            await page.locator("#agent-task-id").fill("UNCERTAIN-SUBMISSION-001")
            await page.locator("#agent-submit").click()
            await expect(page.locator("#notice")).to_have_class("notice error")
            assert len(workbench.registry.get("alpha").store.list_agent_runs()) == 1
            await page.locator("#workspace-select").select_option("beta")
            await expect(page.locator("#agent-task-id")).to_have_value("CRM-WORKLIST-001")
            await expect(page.locator("#agent-run-list")).to_contain_text("No tasks yet")
            await page.locator("#agent-task-id").fill("UNCERTAIN-SUBMISSION-001")
            await page.locator("#agent-submit").click()
            await expect(page.locator("#notice")).to_contain_text("Task queued")
            assert len(workbench.registry.get("beta").store.list_agent_runs()) == 1
            assert [workspace for workspace, _key in submissions] == ["alpha", "beta"]
            assert submissions[0][1] != submissions[1][1]
            await page.screenshot(path=screenshot_path("submission-switch"), full_page=True)
        finally:
            await browser.close()


@pytest.mark.browser
@pytest.mark.asyncio
async def test_admin_changes_member_role_and_keeps_last_administrator(
    secure_workbench: SecureWorkbench,
) -> None:
    workbench = secure_workbench
    admin = workbench.identity.get_user("administrator")
    viewer = workbench.identity.get_user("viewer")
    assert admin is not None and viewer is not None
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(
            executable_path=os.getenv("BROWSEROPS_CHROMIUM_EXECUTABLE") or None
        )
        page = await browser.new_page(viewport={"width": 1440, "height": 1100})
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        try:
            await login(page, workbench, "administrator", capture_login=True)
            await page.locator('.nav-item[data-view="workspace"]').click()
            viewer_role = page.locator(f'[data-member-role="{viewer["id"]}"]')
            await expect(viewer_role).to_have_value("viewer")
            await viewer_role.select_option("operator")
            async with page.expect_response(
                lambda response: (
                    response.url.endswith(f"/api/workspace/members/{viewer['id']}")
                    and response.request.method == "PUT"
                )
            ) as changed:
                await page.locator(f'[data-member-save="{viewer["id"]}"]').click()
            assert (await changed.value).status == 200
            assert workbench.identity.membership(viewer["id"], "alpha") == "operator"
            change_event = (
                page.locator("#audit-rows tr")
                .filter(has_text="membership.changed")
                .filter(has_text=f"{viewer['id']}:operator")
            )
            await expect(change_event).to_have_count(1)
            await expect(change_event.locator("td").nth(2)).to_have_text(admin["id"])
            await expect(change_event.locator("td").nth(3)).to_have_text("allowed")
            await expect(change_event.locator("td").nth(4)).to_have_text(f"{viewer['id']}:operator")

            admin_role = page.locator(f'[data-member-role="{admin["id"]}"]')
            await admin_role.select_option("viewer")
            async with page.expect_response(
                lambda response: (
                    response.url.endswith(f"/api/workspace/members/{admin['id']}")
                    and response.request.method == "PUT"
                )
            ) as refused:
                await page.locator(f'[data-member-save="{admin["id"]}"]').click()
            assert (await refused.value).status == 409
            await expect(page.locator("#notice")).to_contain_text(
                "cannot remove the last active workspace administrator"
            )
            assert workbench.identity.membership(admin["id"], "alpha") == "admin"
            await page.locator("#refresh-button").click()
            await expect(admin_role).to_have_value("admin")
            await expect(viewer_role).to_have_value("operator")
            await expect(page.locator("#workspace-role")).to_have_text("admin")
            await page.screenshot(path=screenshot_path("admin-members"), full_page=True)
            assert errors == []
        finally:
            await browser.close()


@pytest.mark.browser
@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["customer_support_overview", "customer_followup_candidates"])
async def test_joined_business_task_through_secure_workbench_and_isolated_worker(
    secure_workbench: SecureWorkbench, kind: str,
) -> None:
    workbench = secure_workbench
    alpha = workbench.registry.get("alpha")
    beta = workbench.registry.get("beta")
    with sqlite3.connect(alpha.database_path) as connection:
        connection.executemany(
            "INSERT INTO tickets (id, customer_id, title, priority, status, created_at) "
            "VALUES (?, 'CUST-0005', ?, 'high', 'open', '2026-11-30')",
            [("TKT-0101", "Escalation one"), ("TKT-0102", "Escalation two")],
        )
    before = DemoReadOnlyGrader(alpha.database_path).capture()
    beta_before = DemoReadOnlyGrader(beta.database_path).capture()
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(
            executable_path=os.getenv("BROWSEROPS_CHROMIUM_EXECUTABLE") or None
        )
        page = await browser.new_page(viewport={"width": 1440, "height": 1100})
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        try:
            await login(page, workbench)
            await page.locator('[data-view="agent-runs"]').click()
            await page.locator("#agent-task-id").fill(f"SECURE-{kind.upper()}")
            await page.locator("#agent-task-kind").select_option(kind)
            await expect(page.locator("#agent-ticket-customer-id")).to_be_disabled()
            if kind == "customer_followup_candidates":
                await expect(page.locator("#agent-customer-id")).to_be_disabled()
                await page.locator("#agent-priority").select_option("high")
                await page.locator("#agent-inactive-days").fill("15")
                await page.locator("#agent-min-open-tickets").fill("2")
                await page.locator("#agent-high-priority-only").select_option("true")
                assert "at least 2 high-priority unresolved support tickets" in (
                    await page.locator("#agent-instruction").input_value()
                )
            else:
                await expect(page.locator("#agent-inactive-days")).to_be_disabled()
                await expect(page.locator("#agent-min-open-tickets")).to_be_disabled()
                await page.locator("#agent-customer-id").fill("CUST-0005")
            async with page.expect_response(
                lambda response: response.url.endswith("/api/agent/runs")
                and response.request.method == "POST"
            ) as submission:
                await page.locator("#agent-submit").click()
            response = await submission.value
            assert response.status == 202
            run = (await response.json())["run"]
            assert run["task"]["goal"]["kind"] == kind
            if kind == "customer_followup_candidates":
                assert run["task"]["goal"] == {
                    "kind": kind, "priority": "high", "inactive_days": 15,
                    "min_open_tickets": 2, "high_priority_only": True,
                }
            result = await asyncio.to_thread(
                process_one_run, run_id=run["id"], workspace_id="alpha",
                registry=workbench.registry, identity=workbench.identity,
            )
            assert result is not None and result["status"] == "verified", result
            saved = alpha.store.get_agent_run(run["id"])
            assert saved is not None
            outcome = json.loads(saved["result_json"])
            rows = outcome["answer"]["rows"]
            expected = {"CUST-0005"}
            if kind == "customer_support_overview":
                expected.update({"TKT-0005", "TKT-0101", "TKT-0102"})
                assert outcome["answer"]["as_of"] is None
            else:
                assert outcome["answer"]["as_of"] == "2026-11-30"
            assert {row["id"] for row in rows} == expected
            assert outcome["grade"]["acceptance_contract"] == f"browserops.{kind}.v1"
            assert outcome["model_calls"] == 4
            assert outcome["tools_executed"] == 3
            directory = Path(saved["artifact_dir"])
            isolation = json.loads((directory / "isolation-report.json").read_text())
            assert isolation["enforced"] is True
            assert isolation["status"] == "launched"
            events = verify_journal(directory / "events.jsonl")
            reads = [
                event["payload"]["action"]["name"] for event in events
                if event["event"] == "observation"
                and event["payload"]["action"]["name"].startswith(("crm.", "support."))
            ]
            assert len(reads) == 2 and reads[1] == "support.find_tickets"
            card = page.locator(f'[data-run-id="{run["id"]}"]')
            await expect(card.locator("[data-run-status]")).to_have_text("Verified", timeout=15000)
            await card.locator("[data-run-detail]").click()
            await expect(page.locator(".agent-result-table tbody tr")).to_have_count(len(expected))
            await expect(page.locator(".agent-result-table").first).to_contain_text("Alpha | ")
            if kind == "customer_support_overview":
                await expect(page.locator(".agent-result-table")).to_have_count(2)
                await expect(page.locator(".agent-result-table").nth(1)).to_contain_text(
                    "Escalation two"
                )
            else:
                await expect(page.locator("#agent-detail")).to_contain_text(
                    "Dataset date: 2026-11-30"
                )
            await page.set_viewport_size({"width": 390, "height": 844})
            assert await page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            await page.screenshot(path=screenshot_path(kind), full_page=True)
            assert errors == []
        finally:
            await browser.close()
    assert DemoReadOnlyGrader(alpha.database_path).capture().sha256 == before.sha256
    assert DemoReadOnlyGrader(beta.database_path).capture().sha256 == beta_before.sha256
    assert beta.store.list_agent_runs() == []
