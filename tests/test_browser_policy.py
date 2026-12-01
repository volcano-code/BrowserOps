from __future__ import annotations

import socket
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
import uvicorn
from fastapi import FastAPI, WebSocket
from fastapi.responses import HTMLResponse, RedirectResponse
from playwright.async_api import Error as PlaywrightError

from browserops_browser.actions import BrowserAction
from browserops_browser.policy import (
    DEMO_READ_ONLY_POLICY,
    NavigationBlocked,
    QueryParameter,
    ReadEndpoint,
    ReadOnlyBrowserPolicy,
    normalize_origin,
)
from browserops_browser.session import ControlledBrowserSession


@pytest.mark.parametrize(
    "payload",
    [
        {"type": "navigate"},
        {"type": "navigate", "url": "http://localhost/", "value": "extra"},
        {"type": "read_text", "selector": "body", "value": "extra"},
        {"type": "read_text", "selector": ""},
        {"type": "select_option", "selector": "#filter"},
        {"type": "observe", "selector": "body"},
        {"type": "screenshot", "url": "http://localhost/"},
        {"type": "click", "selector": "#delete"},
        {"type": "observe", "unexpected": True},
    ],
)
def test_actions_reject_invalid_shapes_during_parsing(payload) -> None:
    with pytest.raises(ValueError):
        BrowserAction.model_validate(payload)


@pytest.mark.parametrize(
    "url",
    [
        "http://user:password@localhost",
        "http://localhost:0",
        "http://localhost:",
        "http://localhost/path",
        "http://localhost?query=value",
        "http://localhost#fragment",
        " http://localhost",
        "http://local\nhost",
        "http://localhost\\@evil.example",
        "ftp://localhost",
        "http://localhost:99999",
        "http://local%68ost",
        "http://localhost.",
    ],
)
def test_origins_reject_ambiguous_addresses(url: str) -> None:
    with pytest.raises(ValueError):
        normalize_origin(url)


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("HTTP://LOCALHOST:80/", "http://localhost"),
        ("https://example.test:443", "https://example.test"),
        ("http://[::1]:3100", "http://[::1]:3100"),
        ("http://[0:0:0:0:0:0:0:1]", "http://[::1]"),
    ],
)
def test_origin_normalization_preserves_ipv6_and_nondefault_ports(url, expected) -> None:
    assert normalize_origin(url) == expected


@pytest.mark.parametrize(
    ("path", "method"),
    [
        ("/approvals", "POST"),
        ("/crm/customers", "DELETE"),
        ("/approvals/a/approve", "GET"),
        ("/admin/reset", "GET"),
        ("/crm/customers?priority=high&priority=low", "GET"),
        ("/crm/customers?priority=high&execute=delete", "GET"),
        ("/crm/customers?inactive_days=366", "GET"),
        ("/crm/customers?inactive_days=-1", "GET"),
        ("/crm/customers?inactive_days=1.5", "GET"),
        ("/crm/%63ustomers", "GET"),
        ("/crm/../crm/customers", "GET"),
        ("/tickets?customer_id=CUST-0005/approve", "GET"),
    ],
)
def test_demo_policy_denies_unreviewed_requests(path, method) -> None:
    with pytest.raises(NavigationBlocked):
        DEMO_READ_ONLY_POLICY.assert_request(f"http://localhost{path}", method)


def test_demo_policy_allows_only_known_filters_and_read_queries() -> None:
    DEMO_READ_ONLY_POLICY.assert_request(
        "http://localhost/crm/customers?priority=high&inactive_days=14", "HEAD"
    )
    DEMO_READ_ONLY_POLICY.assert_request(
        "http://localhost/tickets?customer_id=CUST-0005&status=open"
    )
    DEMO_READ_ONLY_POLICY.assert_filter("http://localhost/", "#overview-priority", "high")
    with pytest.raises(NavigationBlocked):
        DEMO_READ_ONLY_POLICY.assert_filter("http://localhost/", "#approve", "true")
    with pytest.raises(NavigationBlocked):
        DEMO_READ_ONLY_POLICY.assert_filter("http://localhost/", "#overview-priority", "delete")
    with pytest.raises(NavigationBlocked):
        DEMO_READ_ONLY_POLICY.assert_filter(
            "http://localhost/approvals", "#overview-priority", "high"
        )


def test_policy_defensively_copies_nested_collections() -> None:
    choices = {"read"}
    query = QueryParameter("mode", choices)  # type: ignore[arg-type]
    choices.add("write")
    assert not query.accepts("write")
    entries = [ReadEndpoint("/")]
    policy = ReadOnlyBrowserPolicy(entries)  # type: ignore[arg-type]
    entries.append(ReadEndpoint("/delete"))
    with pytest.raises(NavigationBlocked):
        policy.assert_request("http://localhost/delete")


@contextmanager
def serve(app: FastAPI) -> Iterator[str]:
    # Keep the socket bound between allocation and uvicorn startup.
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, log_level="error", access_log=False))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 10
        while not server.started and thread.is_alive() and time.monotonic() < deadline:
            time.sleep(0.01)
        if not server.started:
            raise RuntimeError("test server did not start")
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=5)
        sock.close()


@pytest.mark.browser
@pytest.mark.asyncio
async def test_page_scripts_cannot_send_writes_unknown_reads_or_websockets(tmp_path: Path) -> None:
    app = FastAPI()
    received: list[str] = []

    @app.get("/")
    def index() -> HTMLResponse:
        return HTMLResponse("""<!doctype html><body><p id="state">running</p><script>
        const writes = [
          fetch('/approvals', {method: 'POST', body: '{}'}),
          fetch('/danger'),
          new Promise(resolve => {
            const socket = new WebSocket(location.origin.replace('http', 'ws') + '/ws');
            socket.onclose = resolve; socket.onerror = resolve;
          })
        ];
        Promise.allSettled(writes).then(() => {
          document.querySelector('#state').textContent = 'done';
        });
        </script></body>""")

    @app.post("/approvals")
    def write() -> dict[str, str]:
        received.append("POST /approvals")
        return {"status": "written"}

    @app.get("/danger")
    def dangerous_read() -> dict[str, str]:
        received.append("GET /danger")
        return {"status": "side effect"}

    @app.websocket("/ws")
    async def websocket(socket: WebSocket) -> None:
        received.append("WEBSOCKET /ws")
        await socket.accept()
        await socket.close()

    with serve(app) as origin:
        async with ControlledBrowserSession({origin}, tmp_path) as session:
            await session.execute(BrowserAction(type="navigate", url=f"{origin}/"))
            assert session.page is not None
            await session.page.locator("#state").filter(has_text="done").wait_for()
            assert received == []
            methods = {entry["method"] for entry in session.blocked_requests}
            assert {"POST", "GET", "WEBSOCKET"} <= methods


@pytest.mark.browser
@pytest.mark.asyncio
async def test_redirect_is_rejected_before_any_target_request(tmp_path: Path) -> None:
    target = FastAPI()
    hits: list[str] = []

    @target.get("/danger")
    def danger() -> dict[str, bool]:
        hits.append("external")
        return {"reached": True}

    with serve(target) as external_origin:
        source = FastAPI()

        @source.get("/health")
        def redirect_external() -> RedirectResponse:
            return RedirectResponse(f"{external_origin}/danger", status_code=302)

        @source.get("/api/health")
        def redirect_same_origin() -> RedirectResponse:
            return RedirectResponse("/danger", status_code=307)

        @source.get("/danger")
        def same_origin_danger() -> dict[str, bool]:
            hits.append("same-origin")
            return {"reached": True}

        with serve(source) as origin:
            async with ControlledBrowserSession({origin}, tmp_path) as session:
                for path in ("/health", "/api/health"):
                    with pytest.raises(PlaywrightError):
                        await session.execute(BrowserAction(type="navigate", url=origin + path))
                assert hits == []
                assert sum("redirect" in entry["reason"] for entry in session.blocked_requests) == 2


@pytest.mark.browser
@pytest.mark.asyncio
async def test_text_truncation_is_explicit_and_selectors_are_denied(tmp_path: Path) -> None:
    app = FastAPI()

    @app.get("/")
    def index() -> HTMLResponse:
        return HTMLResponse("<body>abcdefghijklmnopqrstuvwxyz</body>")

    with serve(app) as origin:
        async with ControlledBrowserSession({origin}, tmp_path, max_text_chars=8) as session:
            await session.execute(BrowserAction(type="navigate", url=f"{origin}/"))
            for action in (
                BrowserAction(type="observe"),
                BrowserAction(type="read_text", selector="body"),
            ):
                result = await session.execute(action)
                assert result["text"] == "abcdefgh"
                assert result["truncated"] is True
            with pytest.raises(NavigationBlocked):
                await session.execute(BrowserAction(type="read_text", selector="input"))
            with pytest.raises(NavigationBlocked):
                await session.execute(
                    BrowserAction(type="select_option", selector="#dangerous", value="yes")
                )
