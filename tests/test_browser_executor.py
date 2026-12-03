from __future__ import annotations

import asyncio
import socket
import threading
import time
from collections.abc import Iterator

import pytest
import uvicorn

from browserops_browser.actions import BrowserAction
from browserops_browser.runner import BoundedReadOnlyRunner
from browserops_browser.session import ControlledBrowserSession, NavigationBlocked
from browserops_demo.app import create_app
from browserops_demo.security import SecurityConfig

app = create_app(SecurityConfig(mode="demo"))


@pytest.fixture
def demo_server() -> Iterator[str]:
    sock = socket.socket()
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
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if server.started:
            break
        if not thread.is_alive():
            sock.close()
            raise RuntimeError("demo server stopped before startup")
        time.sleep(0.05)
    if not server.started:
        server.should_exit = True
        thread.join(timeout=3)
        sock.close()
        raise RuntimeError("demo server did not start")
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=5)
        sock.close()


def test_browser_action_contract_rejects_unlisted_actions() -> None:
    with pytest.raises(ValueError):
        BrowserAction.model_validate({"type": "click", "selector": "#delete"})
    with pytest.raises(ValueError):
        BrowserAction.model_validate({"type": "navigate"}).validate_shape()


@pytest.mark.browser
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


@pytest.mark.browser
@pytest.mark.asyncio
async def test_controlled_browser_blocks_unapproved_origin(tmp_path) -> None:
    async with ControlledBrowserSession(
        allowed_origins={"http://127.0.0.1:3100"},
        artifact_dir=tmp_path,
    ) as session:
        with pytest.raises(NavigationBlocked):
            await session.execute(BrowserAction(type="navigate", url="https://example.org/"))


@pytest.mark.asyncio
async def test_runner_enforces_step_budget_without_starting_browser(tmp_path) -> None:
    session = ControlledBrowserSession({"http://127.0.0.1"}, tmp_path)
    with pytest.raises(ValueError, match="maximum"):
        await BoundedReadOnlyRunner(max_steps=1).run(
            session,
            [BrowserAction(type="observe"), BrowserAction(type="observe")],
        )


@pytest.mark.asyncio
async def test_runner_cancels_a_slow_action_at_total_deadline() -> None:
    cancelled = asyncio.Event()

    class SlowSession:
        async def execute(self, action):
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

    with pytest.raises(TimeoutError):
        await BoundedReadOnlyRunner(timeout_seconds=0.01).run(
            SlowSession(),
            [BrowserAction(type="observe")],  # type: ignore[arg-type]
        )
    assert cancelled.is_set()
