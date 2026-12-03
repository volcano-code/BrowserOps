"""Per-run Playwright session with origin, endpoint, method, and control policies."""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import MappingProxyType

from playwright.async_api import (
    Browser,
    BrowserContext,
    Page,
    Playwright,
    Route,
    WebSocketRoute,
    async_playwright,
)
from playwright.async_api import Error as PlaywrightError

from .actions import BrowserAction
from .policy import (
    DEMO_READ_ONLY_POLICY,
    NavigationBlocked,
    ReadOnlyBrowserPolicy,
    normalize_origin,
    url_origin,
)


@dataclass(frozen=True)
class ActionEvidence:
    action_type: str
    timestamp: str
    page_url: str
    result_summary: str
    result_sha256: str | None


class ControlledBrowserSession:
    """A throwaway BrowserContext restricted to audited application read endpoints.

    The default policy supports only BrowserOps' synthetic CRM demo. An explicitly
    configured policy is required for another application. This is not a hardened
    OS/network sandbox: untrusted pages require an isolated browser worker.
    """

    def __init__(
        self,
        allowed_origins: set[str],
        artifact_dir: str | Path,
        headless: bool = True,
        timeout_ms: int = 10_000,
        origin_policies: Mapping[str, ReadOnlyBrowserPolicy] | None = None,
        max_text_chars: int = 64_000,
        executable_path: str | None = None,
        origin_headers: Mapping[str, Mapping[str, str]] | None = None,
    ) -> None:
        if not allowed_origins:
            raise ValueError("at least one allowed origin is required")
        if not 1 <= timeout_ms <= 120_000:
            raise ValueError("timeout_ms must be between 1 and 120000")
        if not 1 <= max_text_chars <= 200_000:
            raise ValueError("max_text_chars must be between 1 and 200000")
        self.max_text_chars = max_text_chars
        self.allowed_origins = frozenset(normalize_origin(x) for x in allowed_origins)
        policies = (
            {normalize_origin(origin): policy for origin, policy in origin_policies.items()}
            if origin_policies is not None
            else {origin: DEMO_READ_ONLY_POLICY for origin in self.allowed_origins}
        )
        if set(policies) != self.allowed_origins:
            raise ValueError("origin_policies must contain exactly the allowed origins")
        self.origin_policies = MappingProxyType(policies)
        # These host-supplied capabilities are added only after the exact
        # origin/endpoint/method guard. They never enter page JS, task/model
        # messages, browser-wide headers, action evidence or redirect requests.
        headers_by_origin: dict[str, Mapping[str, str]] = {}
        for origin, headers in (origin_headers or {}).items():
            normalized = normalize_origin(origin)
            if normalized not in self.allowed_origins or normalized in headers_by_origin:
                raise ValueError("credential headers require a unique allowed origin")
            checked: dict[str, str] = {}
            for name, value in headers.items():
                key = name.lower()
                if key not in {"authorization", "x-workspace-id"} or key in checked:
                    raise ValueError("unsupported or duplicate credential header")
                if not isinstance(value, str) or not 1 <= len(value) <= 512:
                    raise ValueError("invalid credential header")
                if any(ord(char) < 32 or ord(char) > 126 for char in value):
                    raise ValueError("invalid credential header")
                checked[key] = value
            headers_by_origin[normalized] = MappingProxyType(checked)
        self._origin_headers = MappingProxyType(headers_by_origin)
        self.artifact_dir = Path(artifact_dir)
        self.headless = headless
        self.executable_path = executable_path or os.environ.get("BROWSEROPS_CHROMIUM_EXECUTABLE")
        self.timeout_ms = timeout_ms
        self._playwright: Playwright | None = None
        self._browser: Browser | None = None
        self._context: BrowserContext | None = None
        self.page: Page | None = None
        self.evidence: list[ActionEvidence] = []
        self.blocked_requests: list[dict[str, str]] = []

    _normalize_origin = staticmethod(normalize_origin)

    def _assert_allowed(self, url: str, method: str = "GET") -> ReadOnlyBrowserPolicy:
        try:
            origin = url_origin(url)
        except ValueError as exc:
            raise NavigationBlocked("invalid URL for the read-only browser") from exc
        if origin not in self.allowed_origins:
            raise NavigationBlocked(f"origin {origin!r} is not allowlisted")
        policy = self.origin_policies[origin]
        policy.assert_request(url, method)
        return policy

    def _record_block(self, url: str, method: str, reason: str) -> None:
        # Bounded: a noisy page cannot grow this audit list without limit.
        if len(self.blocked_requests) < 200:
            self.blocked_requests.append(
                {
                    "url": url[:2048],
                    "method": method,
                    "reason": reason,
                    "timestamp": datetime.now(UTC).isoformat(),
                }
            )

    async def _guard_request(self, route: Route) -> None:
        request = route.request
        try:
            self._assert_allowed(request.url, request.method)
        except (ValueError, NavigationBlocked) as exc:
            self._record_block(request.url, request.method, str(exc))
            await route.abort("blockedbyclient")
            return
        # route.continue_() may follow a redirect without another route callback.
        # Fetch exactly one response and never send a redirected request.
        response = None
        try:
            headers = dict(request.headers)
            # Page-controlled authentication must never override the worker's
            # identity. The clean context also receives no ambient cookies.
            for name in list(headers):
                if name.lower() in {"authorization", "x-workspace-id", "cookie"}:
                    del headers[name]
            headers.update(self._origin_headers.get(url_origin(request.url), {}))
            response = await route.fetch(
                headers=headers,
                max_redirects=0,
                max_retries=0,
                timeout=self.timeout_ms,
            )
            if 300 <= response.status < 400:
                self._record_block(request.url, request.method, "redirect responses are blocked")
                await route.abort("blockedbyclient")
            else:
                await route.fulfill(response=response)
        except PlaywrightError:
            # Fail closed if the upstream fetch fails; no fallback network path.
            self._record_block(request.url, request.method, "request fetch failed")
            try:
                await route.abort("failed")
            except PlaywrightError:
                pass  # A closing context may already have disposed the route.
        finally:
            if response is not None:
                try:
                    await response.dispose()
                except PlaywrightError:
                    pass  # Context cleanup may already have released the response.

    async def _block_websocket(self, route: WebSocketRoute) -> None:
        self._record_block(route.url, "WEBSOCKET", "WebSocket connections are blocked")
        # No connect_to_server call: Playwright never opens the server connection.
        await route.close(code=1008, reason="read-only browser policy")

    async def __aenter__(self) -> ControlledBrowserSession:
        if self._playwright is not None:
            raise RuntimeError("browser session is already started")
        self.artifact_dir.mkdir(parents=True, exist_ok=True)
        try:
            self._playwright = await async_playwright().start()
            self._browser = await self._playwright.chromium.launch(
                headless=self.headless,
                executable_path=self.executable_path,
            )
            self._context = await self._browser.new_context(
                accept_downloads=False,
                service_workers="block",
            )
            await self._context.route("**/*", self._guard_request)
            await self._context.route_web_socket("**/*", self._block_websocket)
            self.page = await self._context.new_page()
            self.page.set_default_timeout(self.timeout_ms)
            return self
        except BaseException:
            await self._close()
            raise

    async def _close(self) -> None:
        # Every handle is attempted even when an earlier close operation fails.
        context, browser, playwright = self._context, self._browser, self._playwright
        self.page = None
        self._context = None
        self._browser = None
        self._playwright = None
        try:
            if context is not None:
                await context.close()
        finally:
            try:
                if browser is not None:
                    await browser.close()
            finally:
                if playwright is not None:
                    await playwright.stop()

    async def __aexit__(self, exc_type, exc, traceback) -> None:
        await self._close()

    def _require_page(self) -> Page:
        if self.page is None:
            raise RuntimeError("browser session is not started")
        return self.page

    def _record(
        self,
        action_type: str,
        summary: str,
        payload: str | None = None,
        result_sha256: str | None = None,
    ) -> None:
        page = self._require_page()
        digest = result_sha256 or (
            hashlib.sha256(payload.encode("utf-8")).hexdigest() if payload is not None else None
        )
        self.evidence.append(
            ActionEvidence(
                action_type=action_type,
                timestamp=datetime.now(UTC).isoformat(),
                page_url=page.url,
                result_summary=summary,
                result_sha256=digest,
            )
        )

    async def execute(self, action: BrowserAction) -> dict[str, object]:
        """Execute one shaped action after independently checking application policy."""
        # Revalidate even model_construct instances supplied by an untrusted caller.
        action = BrowserAction.model_validate(action.model_dump())
        page = self._require_page()

        if action.type == "navigate":
            assert action.url is not None
            self._assert_allowed(action.url)
            response = await page.goto(action.url, wait_until="domcontentloaded")
            self._assert_allowed(page.url)
            status = response.status if response else None
            self._record("navigate", f"HTTP {status}" if status else "navigation completed")
            return {"url": page.url, "http_status": status}

        policy = self._assert_allowed(page.url)
        if action.type == "observe":
            policy.assert_read_selector("body")
            title = await page.title()
            text = await page.locator("body").inner_text()
            bounded = text[: self.max_text_chars]
            self._record("observe", f"title={title!r}; chars={len(text)}", bounded)
            return {
                "url": page.url,
                "title": title,
                "text": bounded,
                "truncated": len(text) > self.max_text_chars,
            }

        if action.type == "read_text":
            assert action.selector is not None
            policy.assert_read_selector(action.selector)
            text = await page.locator(action.selector).inner_text()
            bounded = text[: self.max_text_chars]
            self._record("read_text", f"selector={action.selector}; chars={len(text)}", bounded)
            return {
                "selector": action.selector,
                "text": bounded,
                "truncated": len(text) > self.max_text_chars,
            }

        if action.type == "select_option":
            assert action.selector is not None and action.value is not None
            policy.assert_filter(page.url, action.selector, action.value)
            await page.locator(action.selector).select_option(action.value)
            await page.wait_for_load_state("networkidle", timeout=self.timeout_ms)
            text = await page.locator("body").inner_text()
            self._record(
                "select_option",
                f"selector={action.selector}; value={action.value}",
                text[: self.max_text_chars],
            )
            return {"selector": action.selector, "selected": action.value}

        if action.type == "screenshot":
            path = self.artifact_dir / f"step-{len(self.evidence) + 1:03d}.png"
            await page.screenshot(path=str(path), full_page=True)
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            self._record("screenshot", str(path), result_sha256=digest)
            return {"artifact": str(path), "sha256": digest}

        raise ValueError(f"unsupported action: {action.type}")

    def evidence_json(self) -> str:
        return json.dumps([asdict(item) for item in self.evidence], indent=2)
