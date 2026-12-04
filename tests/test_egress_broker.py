from __future__ import annotations

import asyncio
import gzip
import threading
import time
import zlib
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest

from browserops_browser.egress import BrokerError, ReadOnlyEgressBroker
from browserops_browser.policy import DEMO_READ_ONLY_POLICY, ReadEndpoint, ReadOnlyBrowserPolicy


@dataclass
class Received:
    method: str
    path: str
    headers: dict[str, str]


@contextmanager
def serve(
    responder: Callable[[Received], tuple[int, list[tuple[str, str]], bytes]],
) -> Iterator[tuple[str, list[Received]]]:
    received: list[Received] = []

    class Handler(BaseHTTPRequestHandler):
        def handle_read(self) -> None:
            request = Received(
                self.command,
                self.path,
                {name.lower(): value for name, value in self.headers.items()},
            )
            received.append(request)
            status, headers, body = responder(request)
            self.send_response(status)
            for name, value in headers:
                self.send_header(name, value)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        do_GET = handle_read
        do_HEAD = handle_read

        def log_message(self, *args: object) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", received
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


class Chunks(httpx.AsyncByteStream):
    def __init__(self, chunks: list[bytes], delay: float = 0) -> None:
        self.chunks = chunks
        self.delay = delay
        self.closed = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for chunk in self.chunks:
            if self.delay:
                await asyncio.sleep(self.delay)
            yield chunk

    async def aclose(self) -> None:
        self.closed = True


async def test_real_http_reads_inject_host_identity_and_discard_all_cookie_state() -> None:
    body = b'{"workspace":"fixed-workspace"}'

    def respond(request: Received) -> tuple[int, list[tuple[str, str]], bytes]:
        return (
            200,
            [
                ("Content-Type", "application/json"),
                ("Content-Length", str(len(body))),
                ("Set-Cookie", "session=upstream-cookie; Path=/"),
                ("Set-Cookie", "second=another-cookie; Path=/"),
                ("Refresh", "0; url=http://unapproved.invalid/"),
                ("Alt-Svc", 'h3=":9999"'),
            ],
            body,
        )

    with serve(respond) as (origin, received):
        async with ReadOnlyEgressBroker(
            {origin},
            origin_headers={
                origin: {"Authorization": "Bearer host-capability", "X-Workspace-Id": "fixed"}
            },
        ) as broker:
            first = await broker.fetch(f"{origin}/api/summary", "GET")
            second = await broker.fetch(f"{origin}/api/summary", "GET")
            head = await broker.fetch(f"{origin}/api/summary", "HEAD")
            assert broker._client is not None
            assert list(broker._client.cookies.jar) == []
        assert first.body == second.body == body
        assert head.body == b""
        assert first.headers == {
            "content-type": "application/json",
            "content-length": str(len(body)),
        }
        assert [request.method for request in received] == ["GET", "GET", "HEAD"]
        for request in received:
            assert request.headers["authorization"] == "Bearer host-capability"
            assert request.headers["x-workspace-id"] == "fixed"
            assert request.headers["accept-encoding"] == "identity"
            assert "cookie" not in request.headers
            assert "proxy-authorization" not in request.headers


async def test_real_http_ignores_proxy_and_netrc_environment(monkeypatch, tmp_path) -> None:
    def respond(request: Received) -> tuple[int, list[tuple[str, str]], bytes]:
        return 200, [("Content-Length", "2")], b"ok"

    netrc = tmp_path / "ambient-netrc"
    netrc.write_text("machine 127.0.0.1 login ambient password must-not-be-sent\n")
    monkeypatch.setenv("NETRC", str(netrc))
    with serve(respond) as (origin, received), serve(respond) as (proxy, proxy_received):
        for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy"):
            monkeypatch.setenv(name, proxy)
        monkeypatch.setenv("NO_PROXY", "")
        monkeypatch.setenv("no_proxy", "")
        async with ReadOnlyEgressBroker({origin}) as broker:
            response = await broker.fetch(f"{origin}/api/health")
        assert response.body == b"ok"
        assert len(received) == 1
        assert "authorization" not in received[0].headers
        assert proxy_received == []


@pytest.mark.parametrize(
    ("url", "method"),
    [
        ("https://crm.test/approvals", "POST"),
        ("https://crm.test/api/health", "OPTIONS"),
        ("https://crm.test/", "get"),
        ("https://crm.test/admin/reset", "GET"),
        ("https://crm.test/crm/%63ustomers", "GET"),
        ("https://crm.test/crm/../crm/customers", "GET"),
        ("https://crm.test/crm/customers?priority=high&priority=low", "GET"),
        ("https://crm.test/crm/customers?priority=high&execute=delete", "GET"),
        ("https://crm.test/crm/customers?inactive_days=999", "GET"),
        ("https://crm.test/tickets?customer_id=CUST-0001/approve", "GET"),
        ("https://attacker.invalid/", "GET"),
        ("http://crm.test/", "GET"),
        ("https://crm.test:444/", "GET"),
        ("https://user:secret@crm.test/", "GET"),
        ("https://crm.test\\@attacker.invalid/", "GET"),
        ("https://crm.test/#secret", "GET"),
        ("file:///etc/passwd", "GET"),
        ("https://crm.test/\n", "GET"),
    ],
)
async def test_revalidates_page_targets_before_any_transport_call(url, method) -> None:
    sent = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200, content=b"must not be reached")

    async with ReadOnlyEgressBroker(
        {"https://crm.test"}, transport=httpx.MockTransport(handler)
    ) as broker:
        with pytest.raises(BrokerError, match="^egress_policy_denied$") as exc:
            await broker.fetch(url, method)
        assert exc.value.code == "egress_policy_denied"
        assert sent == []


async def test_httpx_serialized_target_is_independently_rechecked() -> None:
    origin = "https://crm.test"
    # A custom policy can review a literal Unicode path. HTTPX percent-encodes
    # it; the encoded path must still pass the broker's canonical-path check.
    policy = ReadOnlyBrowserPolicy((ReadEndpoint("/客户"),))
    sent = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200)

    async with ReadOnlyEgressBroker(
        {origin}, origin_policies={origin: policy}, transport=httpx.MockTransport(handler)
    ) as broker:
        with pytest.raises(BrokerError, match="^egress_policy_denied$"):
            await broker.fetch(f"{origin}/客户")
    assert sent == []


async def test_credentials_are_copied_and_scoped_to_the_exact_origin() -> None:
    primary, secondary = "https://crm.test", "https://reports.test"
    credentials = {
        primary: {"Authorization": "Bearer primary", "X-Workspace-Id": "workspace-one"},
        secondary: {"Authorization": "Bearer secondary"},
    }
    policies = {primary: DEMO_READ_ONLY_POLICY, secondary: DEMO_READ_ONLY_POLICY}
    received = []

    def handler(request: httpx.Request) -> httpx.Response:
        received.append(request)
        return httpx.Response(200, content=b"ok")

    broker = ReadOnlyEgressBroker(
        {primary, secondary}, policies, credentials, transport=httpx.MockTransport(handler)
    )
    credentials[primary]["Authorization"] = "Bearer mutated"
    credentials[secondary]["X-Workspace-Id"] = "cross-origin-workspace"
    policies[primary] = ReadOnlyBrowserPolicy((ReadEndpoint("/write"),))
    async with broker:
        await broker.fetch(f"{primary}/api/health")
        await broker.fetch(f"{secondary}/api/health")
    assert received[0].headers["authorization"] == "Bearer primary"
    assert received[0].headers["x-workspace-id"] == "workspace-one"
    assert received[1].headers["authorization"] == "Bearer secondary"
    assert "x-workspace-id" not in received[1].headers
    assert set(received[0].headers) == {
        "host",
        "accept",
        "accept-encoding",
        "authorization",
        "x-workspace-id",
    }


@pytest.mark.parametrize("status", [300, 301, 302, 303, 304, 307, 308])
async def test_redirects_do_not_trigger_second_request_or_forward_credentials(status) -> None:
    received = []
    stream = Chunks([b"redirect body"])

    def handler(request: httpx.Request) -> httpx.Response:
        received.append(request)
        return httpx.Response(
            status, headers={"Location": "https://attacker.invalid/stolen"}, stream=stream
        )

    async with ReadOnlyEgressBroker(
        {"https://crm.test"},
        origin_headers={"https://crm.test": {"Authorization": "Bearer fixed"}},
        transport=httpx.MockTransport(handler),
    ) as broker:
        with pytest.raises(BrokerError, match="^egress_redirect_denied$"):
            await broker.fetch("https://crm.test/")
    assert len(received) == 1
    assert received[0].url.host == "crm.test"
    assert stream.closed


async def test_real_http_redirect_cannot_reach_another_approved_origin() -> None:
    def other(request: Received) -> tuple[int, list[tuple[str, str]], bytes]:
        return 200, [], b"not reached"

    with serve(other) as (second, second_received):

        def redirect(request: Received) -> tuple[int, list[tuple[str, str]], bytes]:
            return 302, [("Location", f"{second}/api/health")], b""

        with serve(redirect) as (first, first_received):
            async with ReadOnlyEgressBroker({first, second}) as broker:
                with pytest.raises(BrokerError, match="egress_redirect_denied"):
                    await broker.fetch(f"{first}/api/health")
            assert len(first_received) == 1
            assert second_received == []


@pytest.mark.parametrize("status", [100, 101, 199, 600])
async def test_upgrade_and_invalid_status_are_rejected(status) -> None:
    stream = Chunks([b"raw upgraded bytes"])
    async with ReadOnlyEgressBroker(
        {"https://crm.test"},
        transport=httpx.MockTransport(lambda request: httpx.Response(status, stream=stream)),
    ) as broker:
        with pytest.raises(BrokerError, match="^egress_invalid_response$"):
            await broker.fetch("https://crm.test/")
    assert stream.closed


async def test_safe_headers_are_forwarded_without_connection_nominated_headers() -> None:
    headers = {
        "Content-Type": "text/html",
        "Content-Security-Policy": "default-src 'self'",
        "X-Frame-Options": "DENY",
        "Cache-Control": "no-store",
        "Connection": "keep-alive, x-frame-options",
        "Keep-Alive": "timeout=5",
        "Transfer-Encoding": "chunked",
        "Set-Cookie": "page=untrusted",
        "Location": "https://attacker.invalid/",
        "Proxy-Authenticate": "Basic",
        "WWW-Authenticate": "Basic",
        "X-Internal-Credential": "must not be forwarded",
    }
    async with ReadOnlyEgressBroker(
        {"https://crm.test"},
        transport=httpx.MockTransport(
            lambda request: httpx.Response(200, headers=headers, content=b"ok")
        ),
    ) as broker:
        response = await broker.fetch("https://crm.test/")
    assert response.headers == {
        "content-type": "text/html",
        "content-security-policy": "default-src 'self'",
        "cache-control": "no-store",
        "content-length": "2",
    }


@pytest.mark.parametrize("encoding", ["gzip", "deflate", "identity"])
async def test_streamed_response_is_decoded_with_correct_length(encoding) -> None:
    body = b"hello from a reviewed read endpoint" * 10
    packed = gzip.compress(body) if encoding == "gzip" else zlib.compress(body)
    if encoding == "identity":
        packed = body
    stream = Chunks([packed[:7], packed[7:]])
    async with ReadOnlyEgressBroker(
        {"https://crm.test"},
        max_response_bytes=len(body),
        transport=httpx.MockTransport(
            lambda request: httpx.Response(
                200,
                headers={"Content-Encoding": encoding, "Content-Length": str(len(packed))},
                stream=stream,
            )
        ),
    ) as broker:
        response = await broker.fetch("https://crm.test/api/summary")
    assert response.body == body
    assert response.headers == {"content-length": str(len(body))}
    assert stream.closed


async def test_small_compressed_bomb_exceeds_decoded_limit_and_closes_stream() -> None:
    packed = gzip.compress(b"x" * 20_000_000)
    assert len(packed) < 65_536
    stream = Chunks([packed])
    async with ReadOnlyEgressBroker(
        {"https://crm.test"},
        max_response_bytes=65_536,
        transport=httpx.MockTransport(
            lambda request: httpx.Response(200, headers={"Content-Encoding": "gzip"}, stream=stream)
        ),
    ) as broker:
        with pytest.raises(BrokerError, match="^egress_response_too_large$"):
            await broker.fetch("https://crm.test/")
    assert stream.closed


@pytest.mark.parametrize(
    ("headers", "chunks", "code"),
    [
        ({}, [b"1234", b"56789"], "egress_response_too_large"),
        ({"Content-Length": "900000000000"}, [b""], "egress_response_too_large"),
        ({"Content-Length": "not a length"}, [b""], "egress_invalid_response"),
        ({"Content-Encoding": "gzip"}, [b"not gzip"], "egress_invalid_response"),
        ({"Content-Encoding": "gzip"}, [gzip.compress(b"ok")[:-2]], "egress_invalid_response"),
        (
            {"Content-Encoding": "gzip"},
            [gzip.compress(b"a") + gzip.compress(b"b")],
            "egress_invalid_response",
        ),
        ({"Content-Encoding": "gzip, deflate"}, [b""], "egress_invalid_response"),
        ({"Content-Encoding": "br"}, [b""], "egress_invalid_response"),
        ({"Content-Type": "x" * 33_000}, [b""], "egress_invalid_response"),
        ({"Content-Type": "text/html\nX-Injected: value"}, [b""], "egress_invalid_response"),
    ],
)
async def test_malformed_or_oversized_response_fails_closed(headers, chunks, code) -> None:
    stream = Chunks(chunks)
    async with ReadOnlyEgressBroker(
        {"https://crm.test"},
        max_response_bytes=8,
        transport=httpx.MockTransport(
            lambda request: httpx.Response(200, headers=headers, stream=stream)
        ),
    ) as broker:
        with pytest.raises(BrokerError) as exc:
            await broker.fetch("https://crm.test/")
        assert exc.value.code == code
    assert stream.closed


async def test_head_does_not_consume_response_body() -> None:
    stream = Chunks([b"body must not be read"], delay=10)
    async with ReadOnlyEgressBroker(
        {"https://crm.test"},
        timeout_ms=100,
        transport=httpx.MockTransport(
            lambda request: httpx.Response(
                200, headers={"Content-Length": "999999999"}, stream=stream
            )
        ),
    ) as broker:
        response = await broker.fetch("https://crm.test/", "HEAD")
    assert response.body == b""
    assert stream.closed


async def test_transport_errors_are_not_retried_and_expose_only_fixed_diagnostics() -> None:
    attempts = 0

    def fail(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        raise httpx.ConnectError("Bearer secret-server-detail", request=request)

    async with ReadOnlyEgressBroker(
        {"https://crm.test"}, transport=httpx.MockTransport(fail)
    ) as broker:
        with pytest.raises(BrokerError) as exc:
            await broker.fetch("https://crm.test/")
    assert attempts == 1
    assert exc.value.code == str(exc.value) == "egress_unavailable"
    assert exc.value.__suppress_context__


async def test_concurrency_is_bounded_and_cancellation_releases_a_slot() -> None:
    running = 0
    peak = 0
    started = asyncio.Event()
    release = asyncio.Event()

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        if running == 2:
            started.set()
        try:
            await release.wait()
            return httpx.Response(200, content=b"ok")
        finally:
            running -= 1

    async with ReadOnlyEgressBroker(
        {"https://crm.test"}, max_concurrent=2, transport=httpx.MockTransport(handler)
    ) as broker:
        pending = [asyncio.create_task(broker.fetch("https://crm.test/")) for _ in range(6)]
        try:
            await asyncio.wait_for(started.wait(), timeout=1)
            await asyncio.sleep(0)
            assert running == peak == 2
            pending[0].cancel()
            with pytest.raises(asyncio.CancelledError):
                await pending[0]
            release.set()
            responses = await asyncio.gather(*pending[1:])
            assert all(response.body == b"ok" for response in responses)
            assert peak == 2
        finally:
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)


async def test_deadline_includes_waiting_for_a_concurrency_slot() -> None:
    sent = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200)

    async with ReadOnlyEgressBroker(
        {"https://crm.test"},
        max_concurrent=1,
        timeout_ms=60,
        transport=httpx.MockTransport(handler),
    ) as broker:
        # Simulate a connection occupied by another in-flight read, and verify
        # this request cannot gain a new timeout after waiting in the queue.
        await broker._semaphore.acquire()
        start = time.monotonic()
        try:
            with pytest.raises(BrokerError, match="^egress_timeout$"):
                await asyncio.wait_for(broker.fetch("https://crm.test/"), timeout=0.5)
        finally:
            broker._semaphore.release()
        assert time.monotonic() - start < 0.5
        assert sent == []


async def test_total_deadline_stops_slow_drip_even_if_each_chunk_is_timely() -> None:
    stream = Chunks([b"a"] * 100, delay=0.02)
    async with ReadOnlyEgressBroker(
        {"https://crm.test"},
        timeout_ms=65,
        transport=httpx.MockTransport(lambda request: httpx.Response(200, stream=stream)),
    ) as broker:
        with pytest.raises(BrokerError, match="^egress_timeout$"):
            await asyncio.wait_for(broker.fetch("https://crm.test/"), timeout=0.5)
    assert stream.closed


async def test_response_cleanup_cannot_extend_an_expired_total_deadline() -> None:
    close_started = asyncio.Event()
    close_cancelled = asyncio.Event()

    class SlowClose(Chunks):
        async def aclose(self) -> None:
            close_started.set()
            try:
                await asyncio.sleep(10)
            finally:
                close_cancelled.set()

    stream = SlowClose([b"late"], delay=10)
    async with ReadOnlyEgressBroker(
        {"https://crm.test"},
        timeout_ms=50,
        transport=httpx.MockTransport(lambda request: httpx.Response(200, stream=stream)),
    ) as broker:
        with pytest.raises(BrokerError, match="^egress_timeout$"):
            await asyncio.wait_for(broker.fetch("https://crm.test/"), timeout=0.5)
    assert close_started.is_set()
    assert close_cancelled.is_set()


async def test_real_timed_out_response_releases_connection_and_next_read_succeeds() -> None:
    disconnected = asyncio.Event()
    writers: list[asyncio.StreamWriter] = []

    async def upstream(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writers.append(writer)
        try:
            request = await reader.readuntil(b"\r\n\r\n")
            if request.startswith(b"GET /api/health "):
                writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
                await writer.drain()
            else:
                writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 100\r\n\r\na")
                await writer.drain()
                assert await reader.read() == b""
                disconnected.set()
        finally:
            writer.close()
            await writer.wait_closed()

    server = await asyncio.start_server(upstream, "127.0.0.1", 0)
    origin = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"
    try:
        async with (
            server,
            ReadOnlyEgressBroker({origin}, timeout_ms=100, max_concurrent=1) as broker,
        ):
            with pytest.raises(BrokerError, match="^egress_timeout$"):
                await broker.fetch(f"{origin}/")
            await asyncio.wait_for(disconnected.wait(), timeout=0.5)
            response = await broker.fetch(f"{origin}/api/health")
            assert response.body == b"ok"
    finally:
        for writer in writers:
            writer.close()
        await asyncio.gather(*(writer.wait_closed() for writer in writers))


@pytest.mark.parametrize(
    "kwargs",
    [
        {"allowed_origins": set()},
        {"timeout_ms": 0},
        {"timeout_ms": True},
        {"max_concurrent": 0},
        {"max_response_bytes": 0},
        {"origin_policies": {}},
        {
            "origin_policies": {
                "https://crm.test": DEMO_READ_ONLY_POLICY,
                "https://crm.test:443": DEMO_READ_ONLY_POLICY,
            }
        },
        {"origin_headers": {"https://attacker.invalid": {"Authorization": "Bearer stolen"}}},
        {"origin_headers": {"https://crm.test": {"Cookie": "ambient=forbidden"}}},
        {"origin_headers": {"https://crm.test": {"Host": "attacker.invalid"}}},
        {"origin_headers": {"https://crm.test": {"Authorization": "a", "authorization": "b"}}},
        {"origin_headers": {"https://crm.test": {"Authorization": "x\r\nHost: attacker"}}},
    ],
)
def test_configuration_rejects_ambiguous_policy_or_capability_binding(kwargs) -> None:
    options = {"allowed_origins": {"https://crm.test"}, **kwargs}
    with pytest.raises(ValueError):
        ReadOnlyEgressBroker(**options)


async def test_broker_lifecycle_fails_closed_outside_its_single_context() -> None:
    broker = ReadOnlyEgressBroker(
        {"https://crm.test"}, transport=httpx.MockTransport(lambda request: httpx.Response(200))
    )
    with pytest.raises(BrokerError, match="^egress_lifecycle_error$"):
        await broker.fetch("https://crm.test/")
    async with broker:
        response = await broker.fetch("https://crm.test/")
        assert response.status == 200
    with pytest.raises(BrokerError, match="^egress_lifecycle_error$"):
        await broker.fetch("https://crm.test/")
    with pytest.raises(BrokerError, match="^egress_lifecycle_error$"):
        await broker.__aenter__()
