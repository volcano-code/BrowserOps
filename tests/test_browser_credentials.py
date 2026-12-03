"""Credential injection is behind the real request guard, without starting Chromium."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from playwright.async_api import Error as PlaywrightError

from browserops_browser.session import ControlledBrowserSession

ORIGIN_A = "https://alpha.example"
ORIGIN_B = "https://beta.example"
TOKEN_A = "bow_" + "A" * 43
TOKEN_B = "bow_" + "B" * 43


class RequestStub:
    def __init__(self, url: str, method: str, headers: dict[str, str], events: list[str]):
        self.url, self.method = url, method
        self._headers, self.events = headers, events

    @property
    def headers(self) -> dict[str, str]:
        self.events.append("headers_read")
        return self._headers


class ResponseStub:
    def __init__(self, status: int, events: list[str]):
        self.status, self.events = status, events

    async def dispose(self) -> None:
        self.events.append("disposed")


class RouteStub:
    def __init__(
        self,
        url: str,
        *,
        method: str = "GET",
        headers: dict[str, str] | None = None,
        status: int = 200,
        failure: PlaywrightError | None = None,
    ):
        self.events: list[str] = []
        self.request = RequestStub(url, method, headers or {}, self.events)
        self.status, self.failure = status, failure
        self.fetch_options: list[dict[str, Any]] = []
        self.aborts: list[str] = []

    async def fetch(self, **kwargs):
        self.events.append("fetch")
        self.fetch_options.append(kwargs)
        if self.failure:
            raise self.failure
        return ResponseStub(self.status, self.events)

    async def abort(self, reason: str) -> None:
        self.events.append("abort")
        self.aborts.append(reason)

    async def fulfill(self, *, response) -> None:
        assert response.status == self.status
        self.events.append("fulfill")

    async def continue_(self, **_kwargs):
        self.events.append("continue")
        raise AssertionError("unguarded redirect-capable network path must never be used")


def _session(tmp_path: Path) -> ControlledBrowserSession:
    return ControlledBrowserSession(
        {ORIGIN_A, ORIGIN_B},
        tmp_path,
        origin_headers={
            ORIGIN_A: {"Authorization": "Bearer " + TOKEN_A, "X-Workspace-ID": "alpha"},
            ORIGIN_B: {"Authorization": "Bearer " + TOKEN_B, "X-Workspace-ID": "beta"},
        },
    )


@pytest.mark.parametrize(
    ("url", "method"),
    [
        ("https://outside.example/crm/customers", "GET"),
        (ORIGIN_A + "/api/agent/runs", "GET"),
        (ORIGIN_A + "/api/auth/session", "GET"),
        (ORIGIN_A + "/api/workspace", "GET"),  # The host handshake is not a browser capability.
        (ORIGIN_A + "/api/workspace/members", "GET"),
        (ORIGIN_A + "/approvals", "POST"),
        (ORIGIN_A + "/crm/customers", "DELETE"),
        (ORIGIN_A + "/crm/%63ustomers", "GET"),
    ],
)
async def test_guard_denies_origin_endpoint_or_method_before_touching_credentials(
    tmp_path: Path,
    url: str,
    method: str,
) -> None:
    session = _session(tmp_path)
    route = RouteStub(url, method=method, headers={"Authorization": "page-controlled"})
    await session._guard_request(route)
    assert route.events == ["abort"]  # Even input headers were never consulted.
    assert route.fetch_options == []
    assert route.aborts == ["blockedbyclient"]
    audit = json.dumps(session.blocked_requests) + session.evidence_json()
    assert TOKEN_A not in audit and TOKEN_B not in audit


@pytest.mark.parametrize(
    ("origin", "token", "workspace"),
    [
        (ORIGIN_A, TOKEN_A, "alpha"),
        (ORIGIN_B, TOKEN_B, "beta"),
    ],
)
async def test_credential_is_scoped_to_exact_origin_and_overrides_page_headers(
    tmp_path: Path,
    origin: str,
    token: str,
    workspace: str,
) -> None:
    session = _session(tmp_path)
    route = RouteStub(
        origin + "/crm/customers/CUST-0005",
        headers={
            "Authorization": "page-controlled-auth",
            "X-WORKSPACE-ID": "attacker-workspace",
            "Cookie": "browserops-session=ambient-session",
            "accept": "application/json",
        },
    )
    await session._guard_request(route)
    assert route.events == ["headers_read", "fetch", "fulfill", "disposed"]
    assert len(route.fetch_options) == 1
    options = route.fetch_options[0]
    assert options["headers"] == {
        "accept": "application/json",
        "authorization": "Bearer " + token,
        "x-workspace-id": workspace,
    }
    assert options["max_redirects"] == 0
    assert options["max_retries"] == 0
    assert route.aborts == []
    other_token = TOKEN_B if token == TOKEN_A else TOKEN_A
    assert other_token not in json.dumps(options)
    assert token not in session.evidence_json() + json.dumps(session.blocked_requests)


async def test_allowed_origin_without_credential_never_borrows_another_origins_token(
    tmp_path: Path,
) -> None:
    session = ControlledBrowserSession(
        {ORIGIN_A, ORIGIN_B},
        tmp_path,
        origin_headers={ORIGIN_A: {"Authorization": "Bearer " + TOKEN_A}},
    )
    route = RouteStub(
        ORIGIN_B + "/health",
        headers={
            "authorization": "page-secret",
            "x-workspace-id": "page-workspace",
            "cookie": "ambient",
        },
    )
    await session._guard_request(route)
    assert route.fetch_options[0]["headers"] == {}


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
async def test_redirect_response_is_aborted_without_forwarding_credentials(
    tmp_path: Path,
    status: int,
) -> None:
    session = _session(tmp_path)
    route = RouteStub(ORIGIN_A + "/health", status=status)
    await session._guard_request(route)
    assert route.events == ["headers_read", "fetch", "abort", "disposed"]
    assert len(route.fetch_options) == 1
    assert route.fetch_options[0]["max_redirects"] == 0
    assert route.aborts == ["blockedbyclient"]
    assert "redirect responses are blocked" in session.blocked_requests[0]["reason"]
    assert TOKEN_A not in json.dumps(session.blocked_requests)


async def test_fetch_failure_has_no_unguarded_fallback_and_redacts_error_text(
    tmp_path: Path,
) -> None:
    session = _session(tmp_path)
    route = RouteStub(ORIGIN_A + "/health", failure=PlaywrightError("secret: " + TOKEN_A))
    await session._guard_request(route)
    assert route.events == ["headers_read", "fetch", "abort"]
    assert route.aborts == ["failed"]
    assert TOKEN_A not in json.dumps(session.blocked_requests)
    assert session.blocked_requests[0]["reason"] == "request fetch failed"


@pytest.mark.parametrize(
    "headers",
    [
        {"Cookie": "ambient-session"},
        {"Authorization": "Bearer first", "authorization": "Bearer second"},
        {"Authorization": "Bearer token\r\nX-Evil: injected"},
        {"Authorization": "x" * 513},
    ],
)
def test_credential_configuration_rejects_ambiguous_or_injectable_headers(
    tmp_path, headers
) -> None:
    with pytest.raises(ValueError):
        ControlledBrowserSession({ORIGIN_A}, tmp_path, origin_headers={ORIGIN_A: headers})


def test_credential_configuration_rejects_non_allowlisted_origin(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        ControlledBrowserSession(
            {ORIGIN_A},
            tmp_path,
            origin_headers={ORIGIN_B: {"Authorization": "Bearer " + TOKEN_B}},
        )


async def test_mutating_input_header_mapping_cannot_replace_trusted_identity(
    tmp_path: Path,
) -> None:
    headers = {"Authorization": "Bearer " + TOKEN_A, "X-Workspace-ID": "alpha"}
    mapping = {ORIGIN_A: headers}
    session = ControlledBrowserSession({ORIGIN_A}, tmp_path, origin_headers=mapping)
    headers["Authorization"] = "Bearer attacker"
    mapping[ORIGIN_A] = {"Authorization": "replacement"}
    route = RouteStub(ORIGIN_A + "/health")
    await session._guard_request(route)
    assert route.fetch_options[0]["headers"]["authorization"] == "Bearer " + TOKEN_A
