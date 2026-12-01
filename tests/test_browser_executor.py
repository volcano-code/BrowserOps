from __future__ import annotations

import socket
import threading
import time
from collections.abc import Iterator

import pytest
import uvicorn
from playwright.async_api import async_playwright

from browserops_browser.actions import BrowserAction
from browserops_browser.runner import BoundedReadOnlyRunner
from browserops_browser.session import ControlledBrowserSession, NavigationBlocked
from browserops_demo.app import app


@pytest.fixture
def demo_server() -> Iterator[str]:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]

    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        log_level="error",
        access_log=False,
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if server.started:
            break
        if not thread.is_alive():
            raise RuntimeError("demo server stopped before startup")
        time.sleep(0.05)
    if not server.started:
        server.should_exit = True
        thread.join(timeout=3)
        raise RuntimeError("demo server did not start")
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=5)


def test_browser_action_contract_rejects_unlisted_actions() -> None:
    with pytest.raises(ValueError):
        BrowserAction.model_validate({"type": "click", "selector": "#delete"})
    with pytest.raises(ValueError):
        BrowserAction.model_validate({"type": "navigate"}).validate_shape()


@pytest.mark.asyncio
async def test_controlled_browser_reads_crm_and_records_evidence(
    demo_server: str, tmp_path
) -> None:
    async with ControlledBrowserSession(
        allowed_origins={demo_server},
        artifact_dir=tmp_path,
        headless=True,
    ) as session:
        runner = BoundedReadOnlyRunner(max_steps=5)
        result = await runner.run(
            session,
            [
                BrowserAction(type="navigate", url=f"{demo_server}/"),
                BrowserAction(type="select_option", selector="#overview-priority", value="high"),
                BrowserAction(type="select_option", selector="#overview-inactive", value="14"),
                BrowserAction(type="read_text", selector="#overview-customer-rows"),
                BrowserAction(type="screenshot"),
            ],
        )

        assert result.status == "completed"
        assert result.steps_executed == 5
        table_text = str(result.observations[3]["text"])
        assert "CUST-0005" in table_text
        assert "Customer 0005" in table_text
        assert len(session.evidence) == 5
        assert '"action_type": "screenshot"' in result.evidence_json
        assert list(tmp_path.glob("step-005.png"))


@pytest.mark.asyncio
async def test_controlled_browser_blocks_unapproved_origin(tmp_path) -> None:
    async with ControlledBrowserSession(
        allowed_origins={"http://127.0.0.1:3100"},
        artifact_dir=tmp_path,
    ) as session:
        with pytest.raises(NavigationBlocked):
            await session.execute(
                BrowserAction(type="navigate", url="https://example.org/")
            )


@pytest.mark.asyncio
async def test_runner_enforces_step_budget(tmp_path) -> None:
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        context = await browser.new_context()
        page = await context.new_page()
        session = ControlledBrowserSession(
            allowed_origins={"http://127.0.0.1"},
            artifact_dir=tmp_path,
        )
        session.page = page
        try:
            runner = BoundedReadOnlyRunner(max_steps=1)
            with pytest.raises(ValueError, match="maximum"):
                await runner.run(
                    session,
                    [
                        BrowserAction(type="observe"),
                        BrowserAction(type="observe"),
                    ],
                )
        finally:
            await context.close()
            await browser.close()
