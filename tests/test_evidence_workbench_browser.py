"""Chromium acceptance for evidence downloads and administrator retention controls.

The host seeds closed diagnostic attempts. These tests exercise the human UI;
the separate secure worker test and acceptance script exercise real isolated runs.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from playwright.async_api import Download, Page, Route, async_playwright, expect
from test_evidence_api import seed_archive
from test_secure_workbench_browser import (
    SecureWorkbench,
    login,
    screenshot_path,
)
from test_secure_workbench_browser import (
    secure_workbench as _secure_workbench,
)

from browserops_core.evidence import verify_evidence_archive

RUN_ID = "RUN-EVIDENCE-WORKBENCH-001"
# Register the shared live-server fixture without importing its test cases.
secure_workbench = _secure_workbench


async def open_evidence(page: Page, run_id: str = RUN_ID) -> None:
    await page.locator('.nav-item[data-view="agent-runs"]').click()
    await page.locator(f'[data-run-detail="{run_id}"]').click()
    await expect(page.locator('[data-evidence-status="ready"]')).to_have_text("Saved")


async def download_bytes(download: Download) -> bytes:
    assert await download.failure() is None
    path = await download.path()
    assert path is not None
    return Path(path).read_bytes()


@pytest.mark.browser
@pytest.mark.asyncio
async def test_admin_retention_preview_prune_and_audit_download(
    secure_workbench: SecureWorkbench, monkeypatch: pytest.MonkeyPatch
) -> None:
    workbench = secure_workbench
    context = workbench.registry.get("alpha")
    store = context.store
    real_clock = store._evidence_now
    # A fixture clock makes one genuinely expired vault record without waiting
    # 31 days. The current archive and the user's session keep their normal clocks.
    with monkeypatch.context() as clock:
        clock.setattr(store, "_evidence_now", lambda: real_clock() - 31 * 86400)
        old_run, old_content = seed_archive(
            context, workbench.operator_id, run_id="RUN-EVIDENCE-WORKBENCH-EXPIRED"
        )
    current_run, _content = seed_archive(context, workbench.operator_id, run_id=RUN_ID)
    scope = {"workspace_id": context.id, "data_binding": context.data_binding}
    current = store.get_evidence_status(current_run["id"], **scope)
    expired = store.get_evidence_status(old_run["id"], **scope)
    assert current["status"] == "ready" and expired["status"] == "expired"

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(
            executable_path=os.getenv("BROWSEROPS_CHROMIUM_EXECUTABLE") or None
        )
        page = await browser.new_page(viewport={"width": 1440, "height": 1100})
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        try:
            await login(page, workbench, "administrator")
            await page.locator('.nav-item[data-view="workspace"]').click()
            await expect(page.locator("#evidence-policy-summary")).to_contain_text(
                "Changes apply to newly saved archives"
            )
            await expect(page.locator("#evidence-retention-days")).to_have_value("30")
            await page.locator("#evidence-retention-days").fill("7")
            async with page.expect_response(
                lambda response: (
                    response.url.endswith("/api/evidence/policy")
                    and response.request.method == "PUT"
                )
            ) as changed:
                await page.locator('#evidence-retention-form button[type="submit"]').click()
            response = await changed.value
            assert response.status == 200
            assert response.request.post_data_json == {"retention_days": 7}
            await expect(page.locator("#notice")).to_contain_text("saved for future archives")
            assert store.evidence_policy(**scope)["retention_days"] == 7
            assert store.get_evidence_status(RUN_ID, **scope)["expires_at"] == current["expires_at"]
            await expect(page.locator("#evidence-prune-confirm")).to_be_hidden()

            async with page.expect_response(
                lambda response: response.url.endswith("/api/evidence/prune")
            ) as previewed:
                await page.locator("#evidence-prune-preview").click()
            preview = await previewed.value
            assert preview.status == 200
            assert preview.request.post_data_json == {"dry_run": True, "limit": 100}
            assert (await preview.json())["count"] == 1
            await expect(page.locator("#evidence-prune-confirm")).to_be_visible()
            await expect(page.locator("#evidence-prune-result")).to_contain_text("1 expired")
            assert store.get_evidence_status(old_run["id"], **scope)["stored_bytes"] == len(
                old_content
            )
            await page.screenshot(path=screenshot_path("evidence-prune-preview"), full_page=True)

            # A preview is local to the selected workspace and cannot leave a
            # removal button armed after the administrator changes workspaces.
            await page.locator("#workspace-select").select_option("beta")
            await expect(page.locator("#evidence-retention-days")).to_have_value("30")
            await expect(page.locator("#evidence-prune-confirm")).to_be_hidden()
            await expect(page.locator("#evidence-prune-result")).to_be_empty()
            await page.locator("#workspace-select").select_option("alpha")
            await expect(page.locator("#evidence-retention-days")).to_have_value("7")
            await expect(page.locator("#evidence-prune-confirm")).to_be_hidden()
            await page.locator("#evidence-prune-preview").click()
            await expect(page.locator("#evidence-prune-confirm")).to_be_enabled()

            async with page.expect_response(
                lambda response: response.url.endswith("/api/evidence/prune")
            ) as removed:
                await page.locator("#evidence-prune-confirm").click()
            removal = await removed.value
            assert removal.status == 200
            assert removal.request.post_data_json == {"dry_run": False, "limit": 100}
            result = await removal.json()
            assert result["count"] == 1 and result["freed_bytes"] == len(old_content)
            await expect(page.locator("#evidence-prune-confirm")).to_be_hidden()
            await expect(page.locator("#evidence-prune-result")).to_contain_text(
                "1 expired archives removed"
            )
            tombstone = store.get_evidence_status(old_run["id"], **scope)
            assert tombstone["status"] == "pruned" and tombstone["stored_bytes"] == 0
            assert tombstone["archive_sha256"] == expired["archive_sha256"]
            assert store.get_evidence_status(RUN_ID, **scope)["status"] == "ready"

            async with page.expect_download() as exported:
                await page.locator("#evidence-audit-export").click()
            download = await exported.value
            assert download.suggested_filename == "alpha-evidence-audit-0.json"
            audit = json.loads(await download_bytes(download))
            assert audit["format"] == "browserops.evidence-audit"
            assert audit["workspace_id"] == "alpha"
            assert audit["has_more"] is False
            actions = {item["action"] for item in audit["items"]}
            assert {
                "evidence.sealed",
                "evidence.policy",
                "evidence.prune_preview",
                "evidence.pruned",
                "evidence.prune",
            } <= actions
            identifiers = [item["id"] for item in audit["items"]]
            assert identifiers == sorted(set(identifiers))
            assert max(identifiers) <= audit["through_id"]
            await expect(page.locator("#evidence-audit-note")).to_contain_text(
                "Audit export complete"
            )
            await page.set_viewport_size({"width": 390, "height": 844})
            await page.locator("#evidence-controls").scroll_into_view_if_needed()
            assert await page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            await page.screenshot(path=screenshot_path("evidence-retention-mobile"), full_page=True)
            assert errors == []
        finally:
            await browser.close()


@pytest.mark.browser
@pytest.mark.asyncio
async def test_operator_can_repeat_download_and_viewer_has_metadata_only(
    secure_workbench: SecureWorkbench,
) -> None:
    workbench = secure_workbench
    _run, content = seed_archive(
        workbench.registry.get("alpha"), workbench.operator_id, run_id=RUN_ID
    )
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(
            executable_path=os.getenv("BROWSEROPS_CHROMIUM_EXECUTABLE") or None
        )
        page = await browser.new_page(viewport={"width": 1280, "height": 1000})
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        try:
            await login(page, workbench)
            await expect(page.locator('.nav-item[data-view="workspace"]')).to_be_hidden()
            await open_evidence(page)
            await expect(page.locator(".evidence-card")).to_contain_text("Diagnostic record")
            button = page.locator("[data-evidence-download]")
            for _ in range(2):
                async with page.expect_download() as exported:
                    await button.click()
                download = await exported.value
                assert download.suggested_filename == f"{RUN_ID}-evidence.zip"
                saved = await download_bytes(download)
                assert saved == content
                manifest = verify_evidence_archive(saved)
                assert manifest["evidence_kind"] == "diagnostic"
                assert manifest["terminal_status"] == "failed"
                await expect(page.locator("#notice")).to_contain_text("verified and downloaded")
                # Rendering caches must not leave the directly-disabled DOM
                # button stuck after the in-memory downloading state is cleared.
                await expect(button).to_be_enabled()
            await page.screenshot(path=screenshot_path("evidence-diagnostic"), full_page=True)
            await page.locator("#logout-button").click()
            await expect(page.locator("#auth-panel")).to_be_visible()
            await login(page, workbench, "viewer")
            await open_evidence(page)
            await expect(page.locator("[data-evidence-download]")).to_have_count(0)
            await expect(page.locator(".evidence-card")).to_contain_text(
                "An operator, approver, or administrator can download"
            )
            await expect(page.locator('.nav-item[data-view="workspace"]')).to_be_hidden()
            assert errors == []
        finally:
            await browser.close()


@pytest.mark.browser
@pytest.mark.asyncio
async def test_browser_refuses_altered_download_bytes(secure_workbench: SecureWorkbench) -> None:
    workbench = secure_workbench
    seed_archive(workbench.registry.get("alpha"), workbench.operator_id, run_id=RUN_ID)
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(
            executable_path=os.getenv("BROWSEROPS_CHROMIUM_EXECUTABLE") or None
        )
        page = await browser.new_page()
        downloads: list[Download] = []
        page.on("download", lambda download: downloads.append(download))
        try:
            await login(page, workbench)
            await open_evidence(page)

            async def alter_response(route: Route) -> None:
                response = await route.fetch()
                assert response.status == 200
                altered = bytearray(await response.body())
                altered[len(altered) // 2] ^= 1
                # Preserve the genuine SHA-256 response header so the client
                # must hash the received bytes instead of trusting that header.
                await route.fulfill(response=response, body=bytes(altered))

            await page.route(f"**/api/agent/runs/{RUN_ID}/evidence/download", alter_response)
            await page.locator("[data-evidence-download]").click()
            await expect(page.locator("#notice")).to_contain_text(
                "Archive verification failed. No file was saved."
            )
            await expect(page.locator("[data-evidence-download]")).to_be_enabled()
            assert downloads == []
        finally:
            await browser.close()


@pytest.mark.browser
@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ("headers", "body", "digest"))
async def test_workspace_switch_discards_late_download_at_each_async_boundary(
    secure_workbench: SecureWorkbench, phase: str
) -> None:
    workbench = secure_workbench
    seed_archive(
        workbench.registry.get("alpha"),
        workbench.operator_id,
        run_id=RUN_ID,
        marker="Alpha evidence instruction",
    )
    _run, beta_content = seed_archive(
        workbench.registry.get("beta"),
        workbench.operator_id,
        run_id=RUN_ID,
        marker="Beta evidence instruction",
    )
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(
            executable_path=os.getenv("BROWSEROPS_CHROMIUM_EXECUTABLE") or None
        )
        page = await browser.new_page()
        downloads: list[Download] = []
        errors: list[str] = []
        page.on("download", lambda download: downloads.append(download))
        page.on("pageerror", lambda error: errors.append(str(error)))
        try:
            await login(page, workbench)
            await open_evidence(page)
            # Hold a genuine authorized Alpha response after its request is sent,
            # ignoring AbortController on purpose. The workspace-generation fence
            # must still reject it after the user has selected Beta.
            await page.evaluate(
                """({path, phase}) => {
                    const originalFetch = window.fetch.bind(window);
                    const originalDigest = crypto.subtle.digest.bind(crypto.subtle);
                    window.releaseEvidence = null;
                    let holdDigest = false;
                    const hold = release => {
                        window.releaseEvidence = release;
                        document.documentElement.dataset.heldEvidence = phase;
                    };
                    if (phase === 'digest') {
                        crypto.subtle.digest = async (...args) => {
                            const result = await originalDigest(...args);
                            if (!holdDigest) return result;
                            holdDigest = false;
                            return new Promise(resolve => hold(() => resolve(result)));
                        };
                    }
                    window.fetch = async (url, options = {}) => {
                        const headers = new Headers(options.headers);
                        if (String(url) !== path || headers.get('X-Workspace-ID') !== 'alpha') {
                            return originalFetch(url, options);
                        }
                        const response = await originalFetch(url, {...options, signal: undefined});
                        if (phase === 'headers') {
                            return new Promise(resolve => hold(() => resolve(response)));
                        }
                        if (phase === 'digest') {
                            holdDigest = true;
                            return response;
                        }
                        const bytes = new Uint8Array(await response.arrayBuffer());
                        let waiting = false;
                        const stream = new ReadableStream({
                            pull(controller) {
                                if (waiting) return;
                                waiting = true;
                                hold(() => { controller.enqueue(bytes); controller.close(); });
                            }
                        });
                        return new Response(stream, {
                            status: response.status, headers: response.headers
                        });
                    };
                }""",
                {"path": f"/api/agent/runs/{RUN_ID}/evidence/download", "phase": phase},
            )
            await page.locator("[data-evidence-download]").click()
            await expect(page.locator("html")).to_have_attribute("data-held-evidence", phase)
            await page.locator("#workspace-select").select_option("beta")
            await expect(page.locator("#agent-detail-content")).to_be_empty()
            await page.locator(f'[data-run-detail="{RUN_ID}"]').click()
            await expect(page.locator(".agent-instruction-copy")).to_have_text(
                "Beta evidence instruction"
            )
            await expect(page.locator("[data-evidence-download]")).to_be_enabled()
            await page.evaluate(
                """async () => {
                    window.releaseEvidence();
                    await new Promise(resolve => requestAnimationFrame(
                        () => requestAnimationFrame(resolve)
                    ));
                }"""
            )
            assert downloads == []
            await expect(page.locator("#notice")).to_be_hidden()
            async with page.expect_download() as exported:
                await page.locator("[data-evidence-download]").click()
            assert await download_bytes(await exported.value) == beta_content
            await expect(page.locator("[data-evidence-download]")).to_be_enabled()
            assert len(downloads) == 1
            assert errors == []
        finally:
            await browser.close()


@pytest.mark.browser
async def test_refresh_preserves_unsaved_retention_only_in_current_workspace(
    secure_workbench: SecureWorkbench,
) -> None:
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(
            executable_path=os.getenv("BROWSEROPS_CHROMIUM_EXECUTABLE") or None,
        )
        try:
            page = await browser.new_page()
            await login(page, secure_workbench, "administrator")
            await page.locator('.nav-item[data-view="workspace"]').click()
            field = page.locator("#evidence-retention-days")
            await expect(field).to_have_value("30")
            await field.fill("7")
            # Join the page's asynchronous refresh before inspecting the draft.
            await page.evaluate("() => refreshAll()")
            assert await field.input_value() == "7"
            await page.locator("#workspace-select").select_option("beta")
            await expect(field).to_have_value("30")
            await page.locator("#workspace-select").select_option("alpha")
            await expect(field).to_have_value("30")
        finally:
            await browser.close()
