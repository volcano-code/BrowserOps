"""Host-owned, bounded HTTP reads for a network-isolated Chromium process.

The trusted host chooses origins, reviewed endpoint policies, and credentials.
The browser supplies only a URL and method; no browser headers, cookies, proxy,
authentication, request body, or redirect state crosses this boundary. Origin
configuration is a trust decision: this is not an arbitrary-URL SSRF proxy, and
does not make an operator-controlled hostname's DNS records immutable.
"""

from __future__ import annotations

import asyncio
import zlib
from collections.abc import Mapping
from dataclasses import dataclass
from http.cookiejar import CookieJar
from types import MappingProxyType
from typing import Any

import httpx

from .policy import (
    DEMO_READ_ONLY_POLICY,
    NavigationBlocked,
    ReadOnlyBrowserPolicy,
    normalize_origin,
    url_origin,
)

_RESPONSE_HEADERS = frozenset(
    {
        "content-type",
        "content-language",
        "cache-control",
        "expires",
        "etag",
        "last-modified",
        "content-security-policy",
        "x-content-type-options",
        "x-frame-options",
        "referrer-policy",
        "permissions-policy",
        "cross-origin-resource-policy",
        "cross-origin-opener-policy",
        "cross-origin-embedder-policy",
        "access-control-allow-origin",
        "access-control-allow-credentials",
        "access-control-expose-headers",
        "vary",
    }
)


class BrokerError(Exception):
    """A fixed diagnostic code, with no request, credentials, or upstream text."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class BrokerResponse:
    status: int
    headers: dict[str, str]
    body: bytes


class _DiscardCookies(CookieJar):
    def extract_cookies(self, response: Any, request: Any) -> None:
        # Do not even retain upstream cookies. Each Request is also constructed
        # directly, without merging AsyncClient defaults or its cookie jar.
        return


class ReadOnlyEgressBroker:
    """One host-side HTTP session with immutable, independently checked policy.

    The total deadline includes waiting for a concurrency slot and reading the
    complete response. Both the wire body and decoded body are bounded. A single
    gzip or zlib-wrapped deflate encoding is supported despite asking servers for
    identity; other encodings and concatenated compressed streams fail closed.
    """

    def __init__(
        self,
        allowed_origins: set[str],
        origin_policies: Mapping[str, ReadOnlyBrowserPolicy] | None = None,
        origin_headers: Mapping[str, Mapping[str, str]] | None = None,
        timeout_ms: int = 10_000,
        max_response_bytes: int = 2_000_000,
        max_concurrent: int = 8,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if not allowed_origins:
            raise ValueError("at least one allowed origin is required")
        for name, value, maximum in (
            ("timeout_ms", timeout_ms, 120_000),
            ("max_response_bytes", max_response_bytes, 16_000_000),
            ("max_concurrent", max_concurrent, 64),
        ):
            if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= maximum:
                raise ValueError(f"{name} must be an integer between 1 and {maximum}")
        self.allowed_origins = frozenset(normalize_origin(origin) for origin in allowed_origins)
        policies: dict[str, ReadOnlyBrowserPolicy] = {}
        for origin, policy in (
            origin_policies.items()
            if origin_policies is not None
            else ((origin, DEMO_READ_ONLY_POLICY) for origin in self.allowed_origins)
        ):
            normalized = normalize_origin(origin)
            if normalized in policies or not isinstance(policy, ReadOnlyBrowserPolicy):
                raise ValueError("origin policies must be unique reviewed read policies")
            policies[normalized] = policy
        if set(policies) != self.allowed_origins:
            raise ValueError("origin_policies must contain exactly the allowed origins")
        self.origin_policies = MappingProxyType(policies)
        headers_by_origin: dict[str, Mapping[str, str]] = {}
        for origin, headers in (origin_headers or {}).items():
            normalized = normalize_origin(origin)
            if normalized not in self.allowed_origins or normalized in headers_by_origin:
                raise ValueError("credential headers require a unique allowed origin")
            checked: dict[str, str] = {}
            for name, value in headers.items():
                if not isinstance(name, str):
                    raise ValueError("invalid credential header")
                key = name.lower()
                if key not in {"authorization", "x-workspace-id"} or key in checked:
                    raise ValueError("unsupported or duplicate credential header")
                if (
                    not isinstance(value, str)
                    or not 1 <= len(value) <= 512
                    or any(ord(char) < 32 or ord(char) > 126 for char in value)
                ):
                    raise ValueError("invalid credential header")
                checked[key] = value
            headers_by_origin[normalized] = MappingProxyType(checked)
        self._origin_headers = MappingProxyType(headers_by_origin)
        self.timeout_ms = timeout_ms
        self.max_response_bytes = max_response_bytes
        self.max_concurrent = max_concurrent
        self._transport = transport
        self._client: httpx.AsyncClient | None = None
        self._semaphore = asyncio.Semaphore(max_concurrent)
        self._entered = False

    async def __aenter__(self) -> ReadOnlyEgressBroker:
        if self._entered:
            raise BrokerError("egress_lifecycle_error")
        self._entered = True
        limits = httpx.Limits(
            max_connections=self.max_concurrent,
            max_keepalive_connections=self.max_concurrent,
        )
        self._client = httpx.AsyncClient(
            transport=self._transport
            or httpx.AsyncHTTPTransport(trust_env=False, retries=0, limits=limits),
            trust_env=False,
            follow_redirects=False,
            timeout=self.timeout_ms / 1000,
            limits=limits,
            cookies=_DiscardCookies(),
        )
        await self._client.__aenter__()
        return self

    async def __aexit__(self, *exc: object) -> None:
        client, self._client = self._client, None
        if client is not None:
            await client.aclose()

    def _check_target(self, url: str, method: str) -> str:
        try:
            if not isinstance(url, str) or len(url) > 8192 or method not in {"GET", "HEAD"}:
                raise ValueError("invalid target")
            origin = url_origin(url)
            if origin not in self.allowed_origins:
                raise ValueError("unapproved origin")
            self.origin_policies[origin].assert_request(url, method)
            return origin
        except (ValueError, NavigationBlocked):
            raise BrokerError("egress_policy_denied") from None

    async def fetch(self, url: str, method: str = "GET") -> BrokerResponse:
        origin = self._check_target(url, method)
        client = self._client
        if client is None:
            raise BrokerError("egress_lifecycle_error")
        deadline = asyncio.get_running_loop().time() + self.timeout_ms / 1000
        try:
            async with asyncio.timeout_at(deadline):
                async with self._semaphore:
                    # No page-supplied headers and no client cookie/default-header
                    # merge. HTTPX generates Host from this already checked URL.
                    request = httpx.Request(
                        method,
                        url,
                        headers={
                            "accept": "*/*",
                            "accept-encoding": "identity",
                            **self._origin_headers.get(origin, {}),
                        },
                    )
                    # Recheck HTTPX's serialized target as well as the browser URL,
                    # so a parser normalization cannot broaden the policy.
                    if self._check_target(str(request.url), method) != origin:
                        raise BrokerError("egress_policy_denied")
                    response = await client.send(
                        request, stream=True, follow_redirects=False, auth=None
                    )
                    try:
                        if 300 <= response.status_code < 400:
                            raise BrokerError("egress_redirect_denied")
                        if not 200 <= response.status_code <= 599:
                            raise BrokerError("egress_invalid_response")
                        headers = self._response_headers(response)
                        body = (
                            b""
                            if method == "HEAD" or response.status_code in {204, 205}
                            else await self._read_body(response)
                        )
                        headers["content-length"] = str(len(body))
                        return BrokerResponse(response.status_code, headers, body)
                    finally:
                        # Cancellation has already been delivered when a read
                        # times out. Bound cleanup separately by the same
                        # deadline so a slow close cannot extend that timeout.
                        async with asyncio.timeout_at(deadline):
                            await response.aclose()
        except (TimeoutError, httpx.TimeoutException):
            raise BrokerError("egress_timeout") from None
        except (httpx.InvalidURL, httpx.UnsupportedProtocol):
            raise BrokerError("egress_policy_denied") from None
        except (httpx.DecodingError, zlib.error):
            raise BrokerError("egress_invalid_response") from None
        except httpx.HTTPError:
            raise BrokerError("egress_unavailable") from None

    @staticmethod
    def _response_headers(response: httpx.Response) -> dict[str, str]:
        # A short allowlist also excludes Set-Cookie, Location, Refresh, Alt-Svc,
        # auth challenges, content/transfer encoding and proxy control headers.
        # Honor Connection nominations even when they name an allowed header.
        raw = response.headers.raw
        if len(raw) > 100 or sum(len(name) + len(value) for name, value in raw) > 32_768:
            raise BrokerError("egress_invalid_response")
        connection = {
            name.strip().lower() for name in response.headers.get("connection", "").split(",")
        }
        headers = {}
        for name, value in response.headers.items():
            if name in _RESPONSE_HEADERS and name not in connection:
                if any(ord(char) < 32 and char != "\t" or ord(char) == 127 for char in value):
                    raise BrokerError("egress_invalid_response")
                headers[name] = value
        return headers

    async def _read_body(self, response: httpx.Response) -> bytes:
        # Injected test transports may return an already consumed Response.
        # Production AsyncHTTPTransport returns an unconsumed raw byte stream.
        if response.is_stream_consumed:
            body = response.content
            if len(body) > self.max_response_bytes:
                raise BrokerError("egress_response_too_large")
            return body
        encoding = response.headers.get("content-encoding", "identity").strip().lower()
        if encoding not in {"identity", "gzip", "deflate"}:
            raise BrokerError("egress_invalid_response")
        decoder = (
            zlib.decompressobj(31 if encoding == "gzip" else zlib.MAX_WBITS)
            if encoding != "identity"
            else None
        )
        body = bytearray()
        wire_bytes = 0
        # Bound compressed input too, including streams which produce little or
        # no decoded output. The allowance covers ordinary compression framing.
        wire_limit = self.max_response_bytes + 65_536
        content_length = response.headers.get("content-length")
        if content_length is not None:
            if not content_length.isascii() or not content_length.isdecimal():
                raise BrokerError("egress_invalid_response")
            if len(content_length) > 20 or int(content_length) > wire_limit:
                raise BrokerError("egress_response_too_large")
        async for chunk in response.aiter_raw():
            wire_bytes += len(chunk)
            if wire_bytes > wire_limit:
                raise BrokerError("egress_response_too_large")
            remaining = self.max_response_bytes - len(body)
            # Never call HTTPX's unbounded decompressor before checking the
            # decoded limit: a tiny gzip bomb must not allocate its full output.
            decoded = decoder.decompress(chunk, remaining + 1) if decoder else chunk
            if len(decoded) > remaining:
                raise BrokerError("egress_response_too_large")
            body.extend(decoded)
            if decoder and (decoder.unused_data or decoder.unconsumed_tail):
                raise BrokerError("egress_invalid_response")
        if decoder and not decoder.eof:
            raise BrokerError("egress_invalid_response")
        return bytes(body)
