"""Real session-to-broker credential boundary, without starting Chromium."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from browserops_browser.egress import ReadOnlyEgressBroker
from browserops_browser.session import ControlledBrowserSession

ORIGIN_A = "https://alpha.example"
ORIGIN_B = "https://beta.example"
TOKEN_A = "bow_" + "A" * 43
TOKEN_B = "bow_" + "B" * 43


class RequestStub:
    def __init__(self, url: str, method: str):
        self.url, self.method = url, method

    @property
    def headers(self):
        raise AssertionError("the host broker must never consult page-controlled headers")


class RouteStub:
    def __init__(self, url: str, *, method: str = "GET"):
        self.events: list[str] = []
        self.request = RequestStub(url, method)
        self.aborts: list[str] = []
        self.responses: list[dict] = []

    async def fetch(self, **_kwargs):
        raise AssertionError("Playwright's network path must never be used")

    async def abort(self, reason: str) -> None:
        self.events.append("abort")
        self.aborts.append(reason)

    async def fulfill(self, **response) -> None:
        self.events.append("fulfill")
        self.responses.append(response)

    async def continue_(self, **_kwargs):
        raise AssertionError("Chromium's direct network path must never be used")


def _session(tmp_path: Path) -> ControlledBrowserSession:
    return ControlledBrowserSession(
        {ORIGIN_A, ORIGIN_B},
        tmp_path,
        origin_headers={
            ORIGIN_A: {"Authorization": "Bearer " + TOKEN_A, "X-Workspace-ID": "alpha"},
            ORIGIN_B: {"Authorization": "Bearer " + TOKEN_B, "X-Workspace-ID": "beta"},
        },
    )


async def _guard_with_real_broker(
    session: ControlledBrowserSession,
    route: RouteStub,
    *,
    status: int = 200,
    failure: httpx.HTTPError | None = None,
) -> list[httpx.Request]:
    requests: list[httpx.Request] = []

    def upstream(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if failure is not None:
            raise failure
        return httpx.Response(
            status,
            content=b'{"status":"ok"}',
            headers={
                "content-type": "application/json",
                "set-cookie": "host-session=not-for-browser",
                "location": ORIGIN_B + "/danger",
            },
        )

    async with ReadOnlyEgressBroker(
        allowed_origins=set(session.allowed_origins),
        origin_policies=session.origin_policies,
        origin_headers=session._origin_headers,
        transport=httpx.MockTransport(upstream),
    ) as broker:
        session._egress = broker
        try:
            await session._guard_request(route)
        finally:
            session._egress = None
    return requests


@pytest.mark.parametrize(
    ("url", "method"),
    [
        ("https://outside.example/crm/customers", "GET"),
        (ORIGIN_A + "/api/agent/runs", "GET"),
        (ORIGIN_A + "/api/auth/session", "GET"),
        (ORIGIN_A + "/api/workspace", "GET"),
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
    route = RouteStub(url, method=method)
    requests = await _guard_with_real_broker(session, route)
    assert route.events == ["abort"]
    assert requests == []
    assert route.aborts == ["blockedbyclient"]
    audit = json.dumps(session.blocked_requests) + session.evidence_json()
    assert TOKEN_A not in audit and TOKEN_B not in audit


@pytest.mark.parametrize(
    ("origin", "token", "workspace"),
    [(ORIGIN_A, TOKEN_A, "alpha"), (ORIGIN_B, TOKEN_B, "beta")],
)
async def test_credential_is_scoped_to_exact_origin_and_ignores_page_headers(
    tmp_path: Path, origin: str, token: str, workspace: str
) -> None:
    session = _session(tmp_path)
    route = RouteStub(origin + "/crm/customers/CUST-0005")
    requests = await _guard_with_real_broker(session, route)
    assert route.events == ["fulfill"]
    assert len(requests) == 1
    headers = requests[0].headers
    assert headers["authorization"] == "Bearer " + token
    assert headers["x-workspace-id"] == workspace
    assert "cookie" not in headers
    assert route.aborts == []
    assert route.responses[0]["body"] == b'{"status":"ok"}'
    assert "set-cookie" not in route.responses[0]["headers"]
    assert "location" not in route.responses[0]["headers"]
    other_token = TOKEN_B if token == TOKEN_A else TOKEN_A
    assert other_token not in str(headers)
    assert token not in session.evidence_json() + json.dumps(session.blocked_requests)


async def test_allowed_origin_without_credential_never_borrows_another_origins_token(
    tmp_path: Path,
) -> None:
    session = ControlledBrowserSession(
        {ORIGIN_A, ORIGIN_B},
        tmp_path,
        origin_headers={ORIGIN_A: {"Authorization": "Bearer " + TOKEN_A}},
    )
    requests = await _guard_with_real_broker(session, RouteStub(ORIGIN_B + "/health"))
    assert len(requests) == 1
    assert all(
        name not in requests[0].headers for name in ("authorization", "x-workspace-id", "cookie")
    )


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
async def test_redirect_response_is_aborted_without_forwarding_credentials(
    tmp_path: Path, status: int
) -> None:
    session = _session(tmp_path)
    route = RouteStub(ORIGIN_A + "/health")
    requests = await _guard_with_real_broker(session, route, status=status)
    assert route.events == ["abort"]
    assert len(requests) == 1
    assert str(requests[0].url) == ORIGIN_A + "/health"
    assert route.aborts == ["blockedbyclient"]
    assert session.blocked_requests[0]["reason"] == "egress_redirect_denied"
    assert TOKEN_A not in json.dumps(session.blocked_requests)


async def test_fetch_failure_has_no_unguarded_fallback_and_redacts_error_text(
    tmp_path: Path,
) -> None:
    session = _session(tmp_path)
    route = RouteStub(ORIGIN_A + "/health")
    requests = await _guard_with_real_broker(
        session, route, failure=httpx.ConnectError("secret: " + TOKEN_A)
    )
    assert len(requests) == 1
    assert route.events == ["abort"]
    assert route.aborts == ["blockedbyclient"]
    assert TOKEN_A not in json.dumps(session.blocked_requests)
    assert session.blocked_requests[0]["reason"] == "egress_unavailable"


async def test_guard_without_running_broker_fails_closed(tmp_path: Path) -> None:
    session = _session(tmp_path)
    route = RouteStub(ORIGIN_A + "/health")
    await session._guard_request(route)
    assert route.aborts == ["blockedbyclient"]
    assert session.blocked_requests[0]["reason"] == "egress_lifecycle_error"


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
    requests = await _guard_with_real_broker(session, RouteStub(ORIGIN_A + "/health"))
    assert requests[0].headers["authorization"] == "Bearer " + TOKEN_A
