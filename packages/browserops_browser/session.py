"""Per-run Playwright session with strict origin and action allowlists."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

from playwright.async_api import Browser, BrowserContext, Page, Playwright, async_playwright

from .actions import BrowserAction


class NavigationBlocked(PermissionError):
    """Raised when navigation leaves the configured origin allowlist."""


@dataclass(frozen=True)
class ActionEvidence:
    action_type: str
    timestamp: str
    page_url: str
    result_summary: str
    result_sha256: str | None


class ControlledBrowserSession:
    """A throwaway BrowserContext restricted to explicitly allowed origins.

    This is a controlled automation boundary, not a hardened OS sandbox. Run the
    browser process inside an isolated worker before exposing it to untrusted pages.
    """

    def __init__(
        self,
        allowed_origins: set[str],
        artifact_dir: str | Path,
        headless: bool = True,
        timeout_ms: int = 10_000,
    ) -> None:
        if not allowed_origins:
            raise ValueError("at least one allowed origin is required")
        self.allowed_origins = frozenset(self._normalize_origin(x) for x in allowed_origins)
        self.artifact_dir = Path(artifact_dir)
        self.headless = headless
        self.timeout_ms = timeout_ms
        self._playwright: Playwright | None = None
        self._browser: Browser | None = None
        self._context: BrowserContext | None = None
        self.page: Page | None = None
        self.evidence: list[ActionEvidence] = []

    @staticmethod
    def _normalize_origin(url: str) -> str:
        parsed = urlsplit(url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ValueError(f"invalid HTTP(S) origin: {url!r}")
        if parsed.path not in {"", "/"} or parsed.query or parsed.fragment:
            raise ValueError(f"allowed origin must not contain path/query: {url!r}")
        host = parsed.hostname.lower()
        port = parsed.port
        default_port = 443 if parsed.scheme == "https" else 80
        suffix = f":{port}" if port and port != default_port else ""
        return f"{parsed.scheme.lower()}://{host}{suffix}"

    def _assert_allowed(self, url: str) -> None:
        origin = self._normalize_origin(
            f"{urlsplit(url).scheme}://{urlsplit(url).netloc}"
        )
        if origin not in self.allowed_origins:
            raise NavigationBlocked(f"origin {origin!r} is not allowlisted")

    async def _guard_request(self, route) -> None:
        try:
            self._assert_allowed(route.request.url)
        except ValueError:
            # Non-HTTP resources such as data: URLs are not needed by this demo.
            await route.abort()
            return
        except NavigationBlocked:
            await route.abort()
            return
        await route.continue_()

    async def __aenter__(self) -> ControlledBrowserSession:
        self.artifact_dir.mkdir(parents=True, exist_ok=True)
        self._playwright = await async_playwright().start()
        self._browser = await self._playwright.chromium.launch(headless=self.headless)
        self._context = await self._browser.new_context(
            accept_downloads=False,
            service_workers="block",
        )
        await self._context.route("**/*", self._guard_request)
        self.page = await self._context.new_page()
        self.page.set_default_timeout(self.timeout_ms)
        return self

    async def __aexit__(self, exc_type, exc, traceback) -> None:
        if self._context is not None:
            await self._context.close()
        if self._browser is not None:
            await self._browser.close()
        if self._playwright is not None:
            await self._playwright.stop()
        self.page = None
        self._context = None
        self._browser = None
        self._playwright = None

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
            hashlib.sha256(payload.encode("utf-8")).hexdigest() if payload else None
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
        """Execute one typed action. Writes, arbitrary JS, and shell are not supported."""
        action.validate_shape()
        page = self._require_page()

        if action.type == "navigate":
            assert action.url is not None
            self._assert_allowed(action.url)
            response = await page.goto(action.url, wait_until="domcontentloaded")
            status = response.status if response else None
            self._record("navigate", f"HTTP {status}" if status else "navigation completed")
            return {"url": page.url, "http_status": status}

        if action.type == "observe":
            title = await page.title()
            text = await page.locator("body").inner_text()
            bounded = text[:20_000]
            self._record("observe", f"title={title!r}; chars={len(text)}", bounded)
            return {"url": page.url, "title": title, "text": bounded}

        if action.type == "read_text":
            assert action.selector is not None
            text = await page.locator(action.selector).inner_text()
            bounded = text[:20_000]
            self._record("read_text", f"selector={action.selector}; chars={len(text)}", bounded)
            return {"selector": action.selector, "text": bounded}

        if action.type == "select_option":
            assert action.selector is not None and action.value is not None
            # select_option changes only a local UI filter; it does not submit business data.
            await page.locator(action.selector).select_option(action.value)
            await page.wait_for_load_state("networkidle", timeout=self.timeout_ms)
            text = await page.locator("body").inner_text()
            self._record(
                "select_option",
                f"selector={action.selector}; value={action.value}",
                text[:20_000],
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
