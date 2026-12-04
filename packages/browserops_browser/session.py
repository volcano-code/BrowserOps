"""Per-run Playwright session with origin, endpoint, method, and control policies."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import MappingProxyType
from typing import Literal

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
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from .actions import BrowserAction
from .egress import BrokerError, ReadOnlyEgressBroker
from .executable import resolve_chromium_executable
from .policy import (
    DEMO_READ_ONLY_POLICY,
    NavigationBlocked,
    ReadOnlyBrowserPolicy,
    normalize_origin,
    url_origin,
)
from .resources import resource_snapshot
from .sandbox import BrowserIsolationUnavailable, BubblewrapBrowserLaunch


def _startup_failure_diagnostics(
    exc: BaseException, stage: str, browser: Browser | None
) -> dict[str, object]:
    """Capture fixed categories and resource counts without retaining error text."""
    classes: tuple[tuple[type[BaseException], str, str], ...] = (
        (asyncio.CancelledError, "CancelledError", "cancelled"),
        (BrowserIsolationUnavailable, "BrowserIsolationUnavailable", "isolation"),
        (PlaywrightTimeoutError, "PlaywrightTimeoutError", "timeout"),
        (PlaywrightError, "PlaywrightError", "browser"),
        (TimeoutError, "TimeoutError", "timeout"),
        (BrokerError, "BrokerError", "broker"),
        (OSError, "OSError", "os"),
        (ValueError, "ValueError", "validation"),
        (RuntimeError, "RuntimeError", "runtime"),
    )
    exception_type, category = "OtherException", "other"
    for error_class, name, classification in classes:
        if isinstance(exc, error_class):
            exception_type, category = name, classification
            break

    # A launch PlaywrightError is intentionally wrapped in a stable isolation
    # error. Its immediate context can still supply a fixed resource marker.
    markers: set[str] = set()
    for candidate in (exc, exc.__cause__ or exc.__context__):
        if candidate is None:
            continue
        try:
            message = str(candidate)[:65_536].casefold()
        except Exception:
            continue
        if "pthread_create" in message or "failed to create thread" in message:
            markers.add("thread_creation_failed")
        if "resource temporarily unavailable" in message or "eagain" in message:
            markers.add("resource_temporarily_unavailable")
        if "too many open files" in message or "emfile" in message:
            markers.add("too_many_open_files")
        if any(value in message for value in ("out of memory", "oom-kill", "oom_kill")):
            markers.add("out_of_memory")
        if any(
            value in message
            for value in (
                "target closed",
                "target page, context or browser has been closed",
                "browser has been closed",
            )
        ):
            markers.add("target_closed")
        if "page crashed" in message:
            markers.add("page_crashed")
        del message
    connection_observed = True
    try:
        connected = browser.is_connected() if browser is not None else False
    except Exception:
        connected, connection_observed = False, False
    try:
        resources = resource_snapshot()
    except Exception:
        # Diagnostics must not mask the original startup failure or skip cleanup.
        resources = {"status": "unavailable", "reason": "collection_failed"}
    return {
        "startup_stage": stage,
        "exception_type": exception_type,
        "exception_category": category,
        "error_markers": sorted(markers),
        "browser_connected": connected,
        "browser_connection_observed": connection_observed,
        "resource_snapshot": resources,
    }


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
    configured policy is required for another application. All HTTP reads pass
    through the independent host broker. Secure workers require the bubblewrap
    profile, which isolates Chromium; the Python/Playwright host stays trusted.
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
        isolation: Literal["none", "bubblewrap"] = "none",
        protected_paths: Sequence[str | Path] = (),
    ) -> None:
        if not allowed_origins:
            raise ValueError("at least one allowed origin is required")
        if not 1 <= timeout_ms <= 120_000:
            raise ValueError("timeout_ms must be between 1 and 120000")
        if not 1 <= max_text_chars <= 200_000:
            raise ValueError("max_text_chars must be between 1 and 200000")
        if isolation not in {"none", "bubblewrap"}:
            raise ValueError("unsupported browser isolation profile")
        self.max_text_chars = max_text_chars
        self.allowed_origins = frozenset(normalize_origin(x) for x in allowed_origins)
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
                if not isinstance(name, str):
                    raise ValueError("invalid credential header")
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
        self._protected_paths = (self.artifact_dir, Path.cwd(), *map(Path, protected_paths))
        self.headless = headless
        self.executable_path = executable_path or os.environ.get("BROWSEROPS_CHROMIUM_EXECUTABLE")
        self.timeout_ms = timeout_ms
        self.isolation = isolation
        self.isolation_report: dict[str, object] = {
            "schema_version": 1,
            "requested": isolation,
            "enforced": False,
            "status": "not_started",
            "boundary": "chromium_process_tree",
            "egress": "host_read_only_broker",
        }
        self._sandbox: BubblewrapBrowserLaunch | None = None
        self._egress: ReadOnlyEgressBroker | None = None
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
            try:
                await route.abort("blockedbyclient")
            except PlaywrightError:
                pass  # Context shutdown may have disposed a denied route.
            return
        # The broker accepts URL/method only, rechecks its own immutable policy,
        # and owns credentials. Neither page headers nor Chromium's network stack
        # are used to reach the application. Never continue/fetch this route.
        try:
            if self._egress is None:
                raise BrokerError("egress_lifecycle_error")
            response = await self._egress.fetch(request.url, request.method)
            await route.fulfill(
                status=response.status, headers=response.headers, body=response.body
            )
        except (BrokerError, PlaywrightError) as exc:
            code = exc.code if isinstance(exc, BrokerError) else "egress_route_failed"
            self._record_block(request.url, request.method, code)
            try:
                await route.abort("blockedbyclient")
            except PlaywrightError:
                pass  # A closing context may already have disposed the route.

    async def _block_websocket(self, route: WebSocketRoute) -> None:
        self._record_block(route.url, "WEBSOCKET", "WebSocket connections are blocked")
        # No connect_to_server call: Playwright never opens the server connection.
        await route.close(code=1008, reason="read-only browser policy")

    async def __aenter__(self) -> ControlledBrowserSession:
        if self._playwright is not None or self._egress is not None:
            raise RuntimeError("browser session is already started")
        self.artifact_dir.mkdir(parents=True, exist_ok=True)
        startup_stage = "broker_start"
        try:
            self._egress = ReadOnlyEgressBroker(
                allowed_origins=set(self.allowed_origins),
                origin_policies=self.origin_policies,
                origin_headers=self._origin_headers,
                timeout_ms=self.timeout_ms,
            )
            await self._egress.__aenter__()
            startup_stage = "driver_start"
            self._playwright = await async_playwright().start()
            launch_path = self.executable_path
            launch_env: dict[str, str | float | bool] | None = None
            if self.isolation == "bubblewrap":
                startup_stage = "browser_executable_resolve"
                browser_executable = await asyncio.to_thread(
                    resolve_chromium_executable,
                    self._playwright.chromium.executable_path,
                    headless=self.headless,
                    explicit_path=launch_path,
                )
                startup_stage = "profile_prepare"
                self._sandbox = BubblewrapBrowserLaunch(
                    chromium_executable=browser_executable,
                    protected_paths=self._protected_paths,
                )
                self._sandbox.prepare()
                launch_path = self._sandbox.executable_path
                launch_env = dict(self._sandbox.env)
                self.isolation_report["profile"] = self._sandbox.evidence
            startup_stage = "browser_launch"
            try:
                self._browser = await self._playwright.chromium.launch(
                    headless=self.headless,
                    executable_path=launch_path,
                    env=launch_env,
                )
            except PlaywrightError:
                if self.isolation == "bubblewrap":
                    raise BrowserIsolationUnavailable("chromium_launch_failed") from None
                raise
            # Enforced records a successful isolated launch. Setup can still fail
            # below; only status=launched after the complete entry is ready proof.
            self.isolation_report.update(enforced=self.isolation == "bubblewrap", status="launched")
            startup_stage = "context_create"
            self._context = await self._browser.new_context(
                accept_downloads=False,
                service_workers="block",
            )
            startup_stage = "http_route_install"
            await self._context.route("**/*", self._guard_request)
            startup_stage = "websocket_route_install"
            await self._context.route_web_socket("**/*", self._block_websocket)
            startup_stage = "page_create"
            self.page = await self._context.new_page()
            startup_stage = "page_timeout_configure"
            self.page.set_default_timeout(self.timeout_ms)
            startup_stage = "isolation_report_write"
            self._save_isolation_report()
            return self
        except BaseException as exc:
            self.isolation_report.update(
                status="failed",
                error_code=(
                    exc.code
                    if isinstance(exc, BrowserIsolationUnavailable)
                    else "browser_session_start_failed"
                ),
                failure_diagnostics=_startup_failure_diagnostics(exc, startup_stage, self._browser),
            )
            try:
                self._save_isolation_report()
            finally:
                await self._close()
            raise

    def _save_isolation_report(self) -> None:
        # Host-written diagnostics contain configuration and stable codes only.
        # A prepared profile alone never counts as an enforced browser launch.
        (self.artifact_dir / "isolation-report.json").write_text(
            json.dumps(self.isolation_report, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )

    async def _close(self) -> None:
        # Every handle is attempted even when an earlier close operation fails.
        context, browser, playwright = self._context, self._browser, self._playwright
        broker, sandbox = self._egress, self._sandbox
        self.page = None
        self._context = None
        self._browser = None
        self._playwright = None
        self._egress = None
        self._sandbox = None
        try:
            if context is not None:
                await context.close()
        finally:
            try:
                if browser is not None:
                    await browser.close()
            finally:
                try:
                    if playwright is not None:
                        await playwright.stop()
                finally:
                    try:
                        if broker is not None:
                            await broker.__aexit__(None, None, None)
                    finally:
                        if sandbox is not None:
                            sandbox.close()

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
