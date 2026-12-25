"""Workspace-scoped CRM API and session-authenticated operations workbench."""

import hashlib
import hmac
import json
import os
import sqlite3
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from threading import RLock
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi import Path as PathParameter
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from browserops_agent.contracts import AgentTask

from .evidence_service import EvidenceService
from .evidence_store import EvidenceStoreError
from .identity import (
    AuthenticationError,
    AuthorizationError,
    IdentityStore,
    RateLimitError,
    SessionGrant,
)
from .intent_workbench import (
    IntentClarification,
    IntentConfirmation,
    IntentPreview,
    IntentWorkbench,
)
from .market import MarketLab, MarketQuestion
from .monitoring import MonitoringService, prometheus_metrics
from .operation_service import ApprovedOperationService
from .operational_store import OperationalError
from .operations import OperationError
from .security import SESSION_TTL_SECONDS, SecurityConfig, allows
from .store import DemoStore, get_default_store
from .workspaces import WorkspaceContext, WorkspaceRegistry

STATIC_DIR = Path(__file__).parent / "static"
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def _demo_store() -> DemoStore:
    """Keep explicit legacy overrides without opening a database at import time."""
    override = globals().get("store")
    return override if override is not None else get_default_store()


class FollowupProposal(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    customer_id: str = Field(min_length=1, max_length=100)
    title: str = Field(min_length=3, max_length=160)
    reason: str = Field(min_length=3, max_length=1000)
    # Compatibility inputs are never trusted as identity in secure mode.
    created_by: str | None = Field(default=None, min_length=1, max_length=80)


class ApprovalDecision(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    approver: str | None = Field(default=None, min_length=1, max_length=80)
    payload_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


class OperationConfirmation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    payload_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


class AgentRunSubmission(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    task: AgentTask
    provider: Literal["fixture", "compatible"] = "fixture"


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)


class MembershipUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    role: Literal["viewer", "operator", "approver", "admin"]


class EvidencePolicyUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    retention_days: int = Field(ge=1, le=365)


class EvidencePruneRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    dry_run: bool = True
    limit: int = Field(default=100, ge=1, le=100)


@dataclass(frozen=True)
class Authority:
    user_id: str
    workspace_id: str
    workspace_name: str
    role: str
    store: DemoStore
    data_binding: str
    mode: str
    session_token: str | None = field(default=None, repr=False)
    service_token: str | None = field(default=None, repr=False)
    context: WorkspaceContext | None = field(default=None, repr=False)


def _public_agent_run(record: dict[str, object]) -> dict[str, object]:
    result = record.get("result_json")
    return {
        "id": record["id"],
        "task_id": record["task_id"],
        "task": json.loads(str(record["task_json"])),
        "provider": record["provider"],
        "read_path": record.get("read_path", "api"),
        "status": record["status"],
        "created_at": record["created_at"],
        "started_at": record["started_at"],
        "finished_at": record["finished_at"],
        "result": json.loads(str(result)) if result else None,
        "error_code": record["error_code"],
        "attempt_count": record["attempt_count"],
        "max_attempts": record["max_attempts"],
        "last_heartbeat_at": record["last_heartbeat_at"],
        "lease_expires_at": record["lease_expires_at"],
        "cancel_requested_at": record["cancel_requested_at"],
        "submitted_by": record.get("submitted_by"),
        "workspace_id": record.get("workspace_id"),
    }


def _public_operation(record: dict) -> dict:
    # Keep the canonical reviewed payload intact so its digest can be checked.
    # The other authority snapshots are host-internal implementation details.
    return {
        key: value
        for key, value in record.items()
        if key not in {"proposer_stamp", "approver_stamp", "executor_stamp"}
    }


def _public_approval(record: dict) -> dict:
    operation = record.get("operation")
    return {**record, "operation": _public_operation(operation) if operation else None}


def _public_execution(record: dict) -> dict:
    return {**record, "operation": _public_operation(record["operation"])}


def _allowed_agent_providers() -> list[str]:
    providers = ["fixture"]
    if os.getenv("BROWSEROPS_AGENT_ALLOW_COMPATIBLE") == "1":
        providers.append("compatible")
    return providers


def create_app(
    config: SecurityConfig | None = None,
    identity: IdentityStore | None = None,
    registry: WorkspaceRegistry | None = None,
    *,
    market_lab: MarketLab | None = None,
) -> FastAPI:
    security = (
        config
        if config is not None
        else (registry.config if registry is not None else SecurityConfig.from_env())
    )
    if market_lab is not None and (
        security.mode != "secure" or not security.public_origin.startswith("http://127.0.0.1:")
    ):
        raise ValueError("market lab requires a secure loopback workbench")
    if registry is not None and registry.config != security:
        raise ValueError("application and registry security configurations must match")
    if registry is not None and identity is not None and identity is not registry.identity:
        raise ValueError("application and registry must share the same identity store")
    if security.mode == "demo":
        # Explicit demo startup owns its database. Health readiness must include
        # schema and fixture initialization for independent pre-request grading.
        _demo_store()
    identities = (
        identity
        if identity is not None
        else registry.identity
        if registry is not None
        else (IdentityStore(security.identity_path) if security.mode == "secure" else None)
    )
    workspaces = registry

    def close_owned_resources() -> None:
        try:
            if registry is None and workspaces is not None:
                workspaces.close()
        finally:
            if identity is None and registry is None and identities is not None:
                identities.close()

    try:
        if workspaces is None and identities is not None:
            workspaces = WorkspaceRegistry(security, identities)
    except BaseException:
        # No ASGI lifespan exists yet. Release the maintenance lease even if a
        # caller retains the startup exception and its frame-local resources.
        close_owned_resources()
        raise

    @asynccontextmanager
    async def lifespan(_application: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            if market_lab is not None:
                market_lab.close()
            # Factory-owned resources hold the deployment's maintenance guard
            # throughout service lifetime. Injected resources remain caller-owned.
            close_owned_resources()

    try:
        application = FastAPI(
            title="BrowserOps CRM Operations Workbench",
            version="0.3.0",
            description="Workspace-scoped operations with revocable sessions and role checks.",
            lifespan=lifespan,
        )
        application.state.security_config = security
        application.state.identity = identities
        application.state.registry = workspaces
        application.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    except BaseException:
        close_owned_resources()
        raise

    @application.middleware("http")
    async def response_policy(request: Request, call_next):
        response = await call_next(request)
        route_path = getattr(request.scope.get("route"), "path", None)
        if identities is not None and route_path not in {None, "/", "/health", "/api/health"}:
            denied = response.status_code >= 400
            service_read = getattr(request.state, "auth_kind", None) == "service"
            if denied or request.method not in SAFE_METHODS or service_read:
                try:
                    identities.audit(
                        "http.denied"
                        if denied
                        else "service.read"
                        if service_read
                        else "http.mutation",
                        user_id=getattr(request.state, "user_id", None),
                        workspace_id=getattr(request.state, "workspace_id", None),
                        target=f"{request.method} {route_path}",
                        outcome="denied" if denied else "allowed",
                    )
                except sqlite3.Error:
                    # Preserve an existing denial when its audit DB is unavailable.
                    # Do not deliver a successful service read without its audit.
                    if service_read and not denied:
                        response = JSONResponse(
                            status_code=503, content={"detail": "security_audit_unavailable"}
                        )
                    elif not denied:
                        raise
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self'; "
            "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; "
            "base-uri 'none'; form-action 'self'"
        )
        if security.secure_cookies:
            response.headers["Strict-Transport-Security"] = "max-age=31536000"
        return response

    @application.exception_handler(RequestValidationError)
    async def invalid_request(_request: Request, _exception: RequestValidationError):
        # Validation responses never echo passwords or submitted task content.
        return JSONResponse(status_code=422, content={"detail": "invalid request data"})

    @application.exception_handler(OperationError)
    async def invalid_operation(_request: Request, exception: OperationError):
        return JSONResponse(
            status_code=exception.status_code, content={"detail": exception.code}
        )

    @application.exception_handler(AuthorizationError)
    async def operation_authority_revoked(_request: Request, exception: AuthorizationError):
        return JSONResponse(
            status_code=exception.status_code, content={"detail": exception.code}
        )

    @application.exception_handler(EvidenceStoreError)
    async def invalid_evidence(_request: Request, exception: EvidenceStoreError):
        return JSONResponse(
            status_code=exception.status_code, content={"detail": exception.code}
        )

    @application.exception_handler(OperationalError)
    async def unavailable_operations(_request: Request, exception: OperationalError):
        return JSONResponse(
            status_code=exception.status_code, content={"detail": exception.code}
        )

    def exact_origin(request: Request) -> None:
        if request.headers.getlist("origin") != [security.public_origin]:
            raise HTTPException(status_code=403, detail="request origin is not allowed")

    def session_response(grant: SessionGrant | None = None) -> dict[str, object]:
        if security.mode == "demo":
            return {
                "mode": "demo",
                "authenticated": True,
                "user": {"id": "demo-user", "username": "demo", "display_name": "Demo Operator"},
                "csrf_token": None,
                "workspaces": [{"id": "demo", "name": "Demo workspace", "role": "admin"}],
            }
        assert grant is not None and identities is not None
        return {
            "mode": "secure",
            "authenticated": True,
            "user": {key: grant.user[key] for key in ("id", "username", "display_name")},
            "csrf_token": grant.csrf_token,
            "workspaces": identities.list_workspaces(str(grant.user["id"])),
        }

    def credentials(request: Request) -> tuple[str, str]:
        auth_headers = request.headers.getlist("authorization")
        cookie_count = sum(
            part.partition("=")[0].strip() == security.cookie_name
            for raw in request.headers.getlist("cookie")
            for part in raw.split(";")
        )
        if len(auth_headers) > 1 or cookie_count > 1 or (auth_headers and cookie_count):
            raise HTTPException(status_code=401, detail="ambiguous credentials")
        if auth_headers:
            parts = auth_headers[0].split(" ")
            if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1]:
                raise HTTPException(status_code=401, detail="invalid credentials")
            return "service", parts[1]
        token = request.cookies.get(security.cookie_name)
        if cookie_count != 1 or not token:
            raise HTTPException(status_code=401, detail="authentication required")
        return "session", token

    def cookie_session(request: Request) -> SessionGrant:
        assert identities is not None
        kind, token = credentials(request)
        if kind != "session":
            raise HTTPException(status_code=401, detail="a user session is required")
        grant = identities.authenticate_session(token)
        if grant is None:
            raise HTTPException(status_code=401, detail="session is expired or invalid")
        request.state.user_id = str(grant.user["id"])
        request.state.auth_kind = "session"
        if request.method not in SAFE_METHODS:
            exact_origin(request)
            csrf = request.headers.getlist("x-csrf-token")
            if len(csrf) != 1 or not hmac.compare_digest(
                csrf[0].encode("utf-8"), grant.csrf_token.encode("utf-8")
            ):
                raise HTTPException(status_code=403, detail="valid CSRF token is required")
        return grant

    def require(permission: str):
        def authorize(request: Request) -> Authority:
            if security.mode == "demo":
                return Authority(
                    "demo-user",
                    "demo",
                    "Demo workspace",
                    "admin",
                    _demo_store(),
                    "demo",
                    "demo",
                )
            assert identities is not None and workspaces is not None
            kind, token = credentials(request)
            service = None
            if kind == "session":
                grant = cookie_session(request)
                user_id = str(grant.user["id"])
            else:
                # Resolve the trusted workspace from identity metadata only.
                # Actual read authorization occurs inside business_read, under
                # the identity -> workspace guard in the endpoint's own thread.
                service = identities.identify_service_token(token)
                if service is None:
                    raise HTTPException(status_code=401, detail="invalid service credentials")
                user_id = str(service["user_id"])
                request.state.user_id = user_id
                request.state.auth_kind = "service"
            selected = request.headers.getlist("x-workspace-id")
            if len(selected) != 1 or not selected[0]:
                raise HTTPException(status_code=400, detail="one X-Workspace-ID header is required")
            workspace_id = selected[0]
            # Membership is refreshed for every request; client IDs never become paths.
            try:
                role = identities.membership(user_id, workspace_id)
            except sqlite3.Error as exc:
                if service is not None:
                    raise AuthorizationError("service_authority_unavailable", 503) from exc
                raise
            if role is None or (service is not None and service["workspace_id"] != workspace_id):
                raise HTTPException(status_code=404, detail="workspace not found")
            request.state.workspace_id = workspace_id
            if service is not None:
                route_path = getattr(request.scope.get("route"), "path", "")
                if request.method not in {"GET", "HEAD"} or route_path not in {
                    "/desk/{layout}/{view}",
                    "/api/summary",
                    "/api/workspace",
                    "/crm/customers",
                    "/crm/customers/{customer_id}",
                    "/tickets",
                    "/followups",
                    "/approvals",
                }:
                    raise HTTPException(status_code=403, detail="service capability is read-only")
            elif not allows(role, permission):
                raise HTTPException(
                    status_code=403, detail="workspace role does not permit this action"
                )
            try:
                workspace = workspaces.get(workspace_id)
            except (KeyError, ValueError) as exc:
                if service is not None and isinstance(exc.__cause__, sqlite3.Error):
                    raise AuthorizationError("service_authority_unavailable", 503) from exc
                raise HTTPException(status_code=404, detail="workspace not found") from exc
            except sqlite3.Error as exc:
                if service is not None:
                    raise AuthorizationError("service_authority_unavailable", 503) from exc
                raise
            return Authority(
                user_id,
                workspace.id,
                workspace.name,
                role,
                workspace.store,
                workspace.data_binding,
                "secure",
                session_token=token if kind == "session" else None,
                service_token=token if kind == "service" else None,
                context=workspace,
            )

        return authorize

    @contextmanager
    def business_read(auth: Authority) -> Iterator[None]:
        """Materialize a service response while its exact attempt is authorized.

        A sync yield dependency can enter/exit on different pool threads. Keep
        this short guard wholly inside each synchronous read endpoint instead.
        No network call, await or response delivery takes place under the locks.
        """
        if auth.service_token is None:
            yield
            return
        if identities is None or auth.context is None:
            raise AuthorizationError("invalid_service_credentials", 401)
        with identities.service_read_guard(auth.service_token, context=auth.context):
            yield

    def operation_service(auth: Authority) -> ApprovedOperationService:
        if auth.context is None or identities is None or auth.session_token is None:
            raise HTTPException(status_code=403, detail="secure_operation_required")
        return ApprovedOperationService(auth.context, identities)

    def evidence_service(auth: Authority) -> EvidenceService:
        if auth.context is None or identities is None or auth.session_token is None:
            raise HTTPException(status_code=403, detail="secure_evidence_required")
        return EvidenceService(auth.context, identities)

    def operations_authority(request: Request) -> Authority:
        try:
            return require("audit.read")(request)
        except sqlite3.Error:
            raise OperationalError("operations_identity_unavailable") from None
        except RuntimeError:
            if not getattr(request.state, "workspace_id", None):
                raise
            # Cold registry opens can reject a newer/inconsistent queue or
            # approval schema before producing an Authority. Keep that storage
            # failure inside monitoring's stable availability boundary.
            raise OperationalError("operations_workspace_unavailable") from None
        except HTTPException as exception:
            if exception.status_code == 404 and getattr(request.state, "workspace_id", None):
                # The authorized workspace is known, but its provisioned DB or
                # binding could not be opened. Unknown workspaces remain 404.
                raise OperationalError("operations_workspace_unavailable") from None
            raise

    def operational_snapshot(auth: Authority) -> dict[str, object]:
        if auth.context is None or identities is None or auth.session_token is None:
            raise HTTPException(status_code=403, detail="secure_monitoring_required")
        return MonitoringService(auth.context, identities).snapshot(
            actor_id=auth.user_id, session_token=auth.session_token,
        )

    def reviewed_digest(decision: ApprovalDecision) -> str:
        if decision.payload_sha256 is None:
            raise HTTPException(status_code=422, detail="payload_sha256 is required")
        return decision.payload_sha256

    def scoped_operation(auth: Authority, operation_id: str) -> dict:
        operation = auth.store.get_operation(operation_id)
        if (
            operation is None
            or operation["workspace_id"] != auth.workspace_id
            or operation["data_binding"] != auth.data_binding
        ):
            raise HTTPException(status_code=404, detail="operation not found")
        return operation

    if market_lab is not None:
        lab = market_lab

        def market_owner(auth: Authority):
            if not auth.session_token or not auth.context:
                raise HTTPException(403, "interactive account required")
            return auth.user_id, auth.workspace_id, auth.data_binding

        def market_permission(auth: Authority):
            owner = market_owner(auth)
            token = auth.session_token

            def permitted():
                if not identities or not workspaces or not token:
                    return False
                grant = identities.authenticate_session(token)
                return bool(
                    grant and grant.user["id"] == owner[0]
                    and workspaces.get(owner[1]).data_binding == owner[2]
                    and allows(identities.membership(owner[0], owner[1]), "agent.submit")
                )

            return permitted

        @application.get("/api/market")
        def list_market(auth: Annotated[Authority, Depends(require("agent.submit"))]):
            return lab.history(market_owner(auth))

        @application.post("/api/market/{uid}/resume", status_code=202)
        def resume_market(
            uid: str, auth: Annotated[Authority, Depends(require("agent.submit"))]
        ):
            return lab.resume(market_owner(auth), uid, market_permission(auth))

        @application.post("/api/market", status_code=202)
        def start_market(
            payload: MarketQuestion, auth: Annotated[Authority, Depends(require("agent.submit"))]
        ):
            return lab.start(market_owner(auth), payload, market_permission(auth))

        @application.get("/api/market/{uid}")
        def read_market(uid: str, auth: Annotated[Authority, Depends(require("agent.submit"))]):
            return lab.read(market_owner(auth), uid)

        @application.delete("/api/market/{uid}")
        def cancel_market(uid: str, auth: Annotated[Authority, Depends(require("agent.cancel"))]):
            return lab.read(market_owner(auth), uid, cancel=True)

    @application.get("/", include_in_schema=False)
    def index() -> HTMLResponse:
        # Only an explicit server-side demo configuration permits an auth-free
        # workbench bootstrap. The static template itself defaults to secure.
        mode = "demo" if security.mode == "demo" else "secure"
        markup = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
        if market_lab is not None:
            panel = (STATIC_DIR / "market.html").read_text(encoding="utf-8")
            markup = markup.replace('<form id="intent-form"', panel + '<form id="intent-form"', 1)
            markup = markup.replace(
                "</head>", '<link rel="stylesheet" href="/static/market.css" /></head>', 1
            )
            markup = markup.replace(
                '<script src="/static/app.js"',
                '<script src="/static/market.js" defer></script><script src="/static/app.js"',
                1,
            )
        return HTMLResponse(
            markup.replace('data-auth-mode="secure"', f'data-auth-mode="{mode}"', 1)
        )

    @application.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "service": "browserops-demo-saas"}

    @application.get("/api/health")
    def api_health() -> dict[str, str]:
        return {"status": "ok", "service": "browserops-demo-api"}

    @application.get("/api/ops/status")
    def operations_status(
        auth: Annotated[Authority, Depends(operations_authority)],
    ) -> dict[str, object]:
        return operational_snapshot(auth)

    @application.get("/api/ops/ready")
    def operations_ready(
        auth: Annotated[Authority, Depends(operations_authority)],
    ) -> JSONResponse:
        snapshot = operational_snapshot(auth)
        return JSONResponse(status_code=200 if snapshot["ready"] else 503, content=snapshot)

    @application.get("/api/ops/metrics")
    def operations_metrics(
        auth: Annotated[Authority, Depends(operations_authority)],
    ) -> Response:
        return Response(
            content=prometheus_metrics(operational_snapshot(auth)),
            media_type="text/plain; version=0.0.4",
        )

    @application.get("/api/auth/session")
    def auth_session(request: Request) -> dict[str, object]:
        return session_response(None if security.mode == "demo" else cookie_session(request))

    @application.post("/api/auth/login")
    def login(payload: LoginRequest, request: Request, response: Response) -> dict[str, object]:
        if security.mode == "demo":
            return session_response()
        assert identities is not None
        exact_origin(request)
        content_types = request.headers.getlist("content-type")
        if (
            len(content_types) != 1
            or content_types[0].partition(";")[0].strip().lower() != "application/json"
        ):
            raise HTTPException(status_code=415, detail="application/json is required")
        if request.headers.getlist("authorization"):
            raise HTTPException(status_code=401, detail="a user login is required")
        try:
            grant = identities.login(
                payload.username,
                payload.password,
                peer=request.client.host if request.client is not None else "unknown",
            )
        except RateLimitError as exc:
            raise HTTPException(
                status_code=429, detail="too many login attempts; try again later"
            ) from exc
        except AuthenticationError as exc:
            raise HTTPException(status_code=401, detail="invalid username or password") from exc
        request.state.user_id = str(grant.user["id"])
        response.set_cookie(
            security.cookie_name,
            grant.token,
            max_age=SESSION_TTL_SECONDS,
            secure=security.secure_cookies,
            httponly=True,
            samesite="strict",
            path="/",
        )
        return session_response(grant)

    @application.post("/api/auth/logout")
    def logout(request: Request, response: Response) -> dict[str, bool]:
        if security.mode == "secure":
            assert identities is not None
            grant = cookie_session(request)
            identities.logout(grant.token)
            response.delete_cookie(
                security.cookie_name,
                path="/",
                secure=security.secure_cookies,
                httponly=True,
                samesite="strict",
            )
        return {"logged_out": True}

    @application.api_route("/api/workspace", methods=["GET", "HEAD"])
    def workspace_info(auth: Annotated[Authority, Depends(require("read"))]) -> dict[str, str]:
        with business_read(auth):
            return {
                "id": auth.workspace_id,
                "name": auth.workspace_name,
                "data_binding": auth.data_binding,
            }

    @application.get("/api/workspace/members")
    def members(
        auth: Annotated[Authority, Depends(require("members.manage"))],
    ) -> dict[str, object]:
        rows = identities.list_members(auth.workspace_id) if identities is not None else []
        return {"items": rows, "count": len(rows)}

    @application.put("/api/workspace/members/{user_id}")
    def update_member(
        user_id: str,
        payload: MembershipUpdate,
        auth: Annotated[Authority, Depends(require("members.manage"))],
    ) -> dict[str, object]:
        if identities is None:
            raise HTTPException(
                status_code=404, detail="workspace administration requires secure mode"
            )
        try:
            identities.set_membership(
                user_id, auth.workspace_id, payload.role, actor_id=auth.user_id
            )
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return {"member": {"user_id": user_id, "role": payload.role}}

    @application.delete("/api/workspace/members/{user_id}")
    def delete_member(
        user_id: str,
        auth: Annotated[Authority, Depends(require("members.manage"))],
    ) -> dict[str, object]:
        if identities is None:
            raise HTTPException(
                status_code=404, detail="workspace administration requires secure mode"
            )
        try:
            identities.remove_membership(user_id, auth.workspace_id, actor_id=auth.user_id)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return {"removed": True, "user_id": user_id}

    @application.get("/api/workspace/audit")
    def audit_log(
        auth: Annotated[Authority, Depends(require("audit.read"))],
        limit: Annotated[int, Query(ge=1, le=100)] = 100,
    ) -> dict[str, object]:
        rows = identities.list_audit(auth.workspace_id, limit) if identities is not None else []
        return {"items": rows, "count": len(rows)}

    @application.api_route("/api/summary", methods=["GET", "HEAD"])
    def summary(auth: Annotated[Authority, Depends(require("read"))]) -> dict[str, int]:
        with business_read(auth):
            customers = auth.store.list_customers()
            tickets = auth.store.list_tickets()
            approvals = auth.store.list_approvals()
            return {
                "customers": len(customers),
                "high_priority_customers": sum(
                    customer["priority"] == "high" for customer in customers
                ),
                "open_tickets": sum(ticket["status"] == "open" for ticket in tickets),
                "pending_approvals": sum(approval["status"] == "pending" for approval in approvals),
                "followups": len(auth.store.list_followups()),
            }

    @application.post("/api/agent/runs", status_code=202)
    def enqueue_agent_run(
        payload: AgentRunSubmission,
        auth: Annotated[Authority, Depends(require("agent.submit"))],
        idempotency_key: Annotated[
            str, Header(alias="Idempotency-Key", min_length=8, max_length=128)
        ],
    ) -> dict[str, object]:
        return submit_read(payload, auth, idempotency_key, read_path="api")

    def submit_read(
        payload: AgentRunSubmission, auth: Authority, idempotency_key: str, *, read_path: str,
    ) -> dict[str, object]:
        if payload.provider not in _allowed_agent_providers():
            raise HTTPException(status_code=403, detail="compatible provider is not enabled")
        try:
            record, created = auth.store.create_agent_run(
                run_id=f"RUN-{uuid.uuid4().hex[:16].upper()}",
                task_id=payload.task.task_id,
                task_json=payload.task.model_dump_json(),
                provider=payload.provider,
                read_path=read_path,
                idempotency_key=idempotency_key,
                submitted_by=auth.user_id if auth.mode == "secure" else None,
                workspace_id=auth.workspace_id if auth.mode == "secure" else None,
            )
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return {"run": _public_agent_run(record), "created": created}

    intents = IntentWorkbench(identities)

    @application.post("/api/agent/intents/preview")
    def preview_intent(
        payload: IntentPreview,
        auth: Annotated[Authority, Depends(require("agent.submit"))],
    ) -> dict[str, object]:
        return intents.preview(auth, payload, _allowed_agent_providers())

    @application.post("/api/agent/intents/clarify")
    def clarify_intent(
        payload: IntentClarification,
        auth: Annotated[Authority, Depends(require("agent.submit"))],
    ) -> dict[str, object]:
        return intents.preview(auth, payload, _allowed_agent_providers())

    @application.post("/api/agent/intents/confirm", status_code=202)
    def confirm_intent(
        payload: IntentConfirmation,
        auth: Annotated[Authority, Depends(require("agent.submit"))],
    ) -> dict[str, object]:
        with intents.confirmation(auth, payload.preview_id) as (task, provider):
            return submit_read(
                AgentRunSubmission(task=task, provider=provider), auth,
                idempotency_key=f"intent-{payload.preview_id}", read_path="pages",
            )

    @application.get("/api/agent/runs")
    def list_agent_runs(
        auth: Annotated[Authority, Depends(require("read"))],
        limit: Annotated[int, Query(ge=1, le=100)] = 25,
    ) -> dict[str, object]:
        records = auth.store.list_agent_runs(limit)
        return {
            "items": [_public_agent_run(record) for record in records],
            "count": len(records),
            "allowed_providers": _allowed_agent_providers(),
            "intent_enabled": intents.enabled(auth),
        }

    @application.get("/api/agent/runs/{run_id}")
    def get_agent_run(
        run_id: str,
        auth: Annotated[Authority, Depends(require("read"))],
    ) -> dict[str, object]:
        record = auth.store.get_agent_run(run_id)
        if record is None:
            raise HTTPException(status_code=404, detail="agent run not found")
        return {"run": _public_agent_run(record)}

    @application.post("/api/agent/runs/{run_id}/cancel")
    def cancel_agent_run(
        run_id: str,
        auth: Annotated[Authority, Depends(require("agent.cancel"))],
    ) -> dict[str, object]:
        record = auth.store.request_agent_run_cancel(run_id)
        if record is None:
            raise HTTPException(status_code=404, detail="agent run not found")
        return {"run": _public_agent_run(record)}

    @application.get("/api/agent/runs/{run_id}/events")
    def agent_run_events(
        run_id: str,
        auth: Annotated[Authority, Depends(require("read"))],
    ) -> dict[str, object]:
        if auth.store.get_agent_run(run_id) is None:
            raise HTTPException(status_code=404, detail="agent run not found")
        events = [
            {key: event[key] for key in ("kind", "attempt_count", "created_at", "code")}
            for event in auth.store.list_agent_run_events(run_id)
        ]
        return {"items": events, "count": len(events)}

    @application.get("/api/agent/runs/{run_id}/evidence")
    def agent_run_evidence(
        run_id: Annotated[str, PathParameter(pattern=r"^[A-Za-z0-9_-]{1,100}$")],
        auth: Annotated[Authority, Depends(require("read"))],
    ) -> dict[str, object]:
        return {
            "evidence": evidence_service(auth).status(
                run_id, actor_id=auth.user_id, session_token=auth.session_token
            )
        }

    @application.get("/api/agent/runs/{run_id}/evidence/replay")
    def download_page_replay(
        run_id: Annotated[str, PathParameter(pattern=r"^[A-Za-z0-9_-]{1,100}$")],
        auth: Annotated[Authority, Depends(require("evidence.read"))],
    ) -> Response:
        from browserops_agent.vault_replay import vault_replay

        metadata, content = evidence_service(auth).download(
            run_id, actor_id=auth.user_id, session_token=auth.session_token
        )
        try:
            replay = vault_replay(content, metadata["archive_sha256"], run_id)
        except (KeyError, ValueError, TypeError, IndexError) as exc:
            raise HTTPException(409, "verified page replay unavailable") from exc
        return Response(
            replay, media_type="application/octet-stream",
            headers={
                "Content-Disposition": f'attachment; filename="browserops-{run_id}.html"',
                "X-Evidence-SHA256": metadata["archive_sha256"],
                "X-Replay-SHA256": hashlib.sha256(replay).hexdigest(),
                "Cache-Control": "no-store",
            },
        )

    @application.get("/api/agent/runs/{run_id}/evidence/download")
    def download_agent_run_evidence(
        run_id: Annotated[str, PathParameter(pattern=r"^[A-Za-z0-9_-]{1,100}$")],
        auth: Annotated[Authority, Depends(require("evidence.read"))],
    ) -> Response:
        metadata, content = evidence_service(auth).download(
            run_id, actor_id=auth.user_id, session_token=auth.session_token
        )
        return Response(
            content=content,
            media_type="application/zip",
            headers={
                "Content-Disposition": f'attachment; filename="browserops-{run_id}.zip"',
                "X-Evidence-SHA256": metadata["archive_sha256"],
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
            },
        )

    @application.get("/api/evidence/policy")
    def evidence_policy(
        auth: Annotated[Authority, Depends(require("evidence.manage"))],
    ) -> dict[str, object]:
        return {
            "policy": evidence_service(auth).policy(
                actor_id=auth.user_id, session_token=auth.session_token
            )
        }

    @application.put("/api/evidence/policy")
    def update_evidence_policy(
        payload: EvidencePolicyUpdate,
        auth: Annotated[Authority, Depends(require("evidence.manage"))],
    ) -> dict[str, object]:
        return {
            "policy": evidence_service(auth).update_policy(
                actor_id=auth.user_id,
                session_token=auth.session_token,
                retention_days=payload.retention_days,
            )
        }

    @application.post("/api/evidence/prune")
    def prune_evidence(
        payload: EvidencePruneRequest,
        auth: Annotated[Authority, Depends(require("evidence.manage"))],
    ) -> dict[str, object]:
        return evidence_service(auth).prune(
            actor_id=auth.user_id,
            session_token=auth.session_token,
            dry_run=payload.dry_run,
            limit=payload.limit,
        )

    @application.get("/api/evidence/audit/export")
    def export_evidence_audit(
        auth: Annotated[Authority, Depends(require("audit.read"))],
        after_id: Annotated[int, Query(ge=0, le=9_223_372_036_854_775_807)] = 0,
        through_id: Annotated[int | None, Query(ge=0, le=9_223_372_036_854_775_807)] = None,
        limit: Annotated[int, Query(ge=1, le=1000)] = 1000,
    ) -> JSONResponse:
        page = evidence_service(auth).audit_export(
            actor_id=auth.user_id,
            session_token=auth.session_token,
            after_id=after_id,
            through_id=through_id,
            limit=limit,
        )
        return JSONResponse(
            content=page,
            headers={
                "Content-Disposition": 'attachment; filename="browserops-evidence-audit.json"',
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
            },
        )

    @application.api_route("/desk/{layout}/{view}", methods=["GET", "HEAD"],
                           response_class=HTMLResponse)
    def workspace_desk(
        auth: Annotated[Authority, Depends(require("read"))],
        layout: Literal["classic", "semantic"], view: Literal["customers", "tickets"],
        customer: str = Query("", pattern=r"^(CUST-[0-9]{4})?$"),
        priority: Literal["", "high", "medium", "low"] = "",
        days: str = Query("", pattern=r"^([0-9]{1,3})?$"),
        status: Literal["", "closed", "open"] = "",
        page: int = Query(1, ge=1, le=50),
        detail: bool = False,
    ) -> HTMLResponse:
        from .webdesk import CSS, render_desk

        with business_read(auth):
            html = render_desk(
                auth.store, layout, view, customer, priority, days, status, False, detail,
                False, page,
            )
            # Use the existing static stylesheet under the workbench CSP.
            return HTMLResponse(html.replace(
                f"<style>{CSS}</style>", '<link rel="stylesheet" href="/static/webdesk.css">'
            ))

    @application.api_route("/crm/customers", methods=["GET", "HEAD"])
    def customers(
        auth: Annotated[Authority, Depends(require("read"))],
        priority: Annotated[Literal["low", "medium", "high"] | None, Query()] = None,
        inactive_days: Annotated[int | None, Query(ge=0, le=365)] = None,
    ) -> dict[str, object]:
        with business_read(auth):
            rows = auth.store.list_customers(priority=priority, inactive_days=inactive_days)
            return {"items": rows, "count": len(rows), "as_of": auth.store.as_of_date.isoformat()}

    @application.api_route("/crm/customers/{customer_id}", methods=["GET", "HEAD"])
    def customer(
        customer_id: str,
        auth: Annotated[Authority, Depends(require("read"))],
    ) -> dict[str, object]:
        with business_read(auth):
            row = auth.store.get_customer(customer_id)
            if row is None:
                raise HTTPException(status_code=404, detail="customer not found")
            return {"customer": row, "tickets": auth.store.list_tickets(customer_id=customer_id)}

    @application.api_route("/tickets", methods=["GET", "HEAD"])
    def tickets(
        auth: Annotated[Authority, Depends(require("read"))],
        status: Annotated[Literal["open", "closed"] | None, Query()] = None,
        customer_id: Annotated[str | None, Query(max_length=100)] = None,
    ) -> dict[str, object]:
        with business_read(auth):
            rows = auth.store.list_tickets(status=status, customer_id=customer_id)
            return {"items": rows, "count": len(rows)}

    @application.api_route("/followups", methods=["GET", "HEAD"])
    def followups(auth: Annotated[Authority, Depends(require("read"))]) -> dict[str, object]:
        with business_read(auth):
            rows = auth.store.list_followups()
            return {"items": rows, "count": len(rows)}

    @application.post("/approvals", status_code=201)
    def create_approval(
        payload: FollowupProposal,
        auth: Annotated[Authority, Depends(require("proposal.create"))],
        idempotency_key: Annotated[
            str, Header(alias="Idempotency-Key", min_length=8, max_length=128)
        ],
    ) -> dict[str, object]:
        try:
            if auth.mode == "secure":
                assert auth.session_token is not None
                approval, created = operation_service(auth).create_proposal(
                    actor_id=auth.user_id,
                    session_token=auth.session_token,
                    customer_id=payload.customer_id,
                    title=payload.title,
                    reason=payload.reason,
                    idempotency_key=idempotency_key,
                )
                approval = _public_approval(approval)
            else:
                approval, created = auth.store.create_approval(
                    customer_id=payload.customer_id,
                    title=payload.title,
                    reason=payload.reason,
                    idempotency_key=idempotency_key,
                    created_by=payload.created_by or "demo-user",
                )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="customer not found") from exc
        except OperationError:
            raise
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return {"approval": approval, "created": created}

    @application.api_route("/approvals", methods=["GET", "HEAD"])
    def approvals(
        auth: Annotated[Authority, Depends(require("read"))],
        status: Annotated[Literal["pending", "approved", "rejected"] | None, Query()] = None,
    ) -> dict[str, object]:
        with business_read(auth):
            rows = auth.store.list_approvals(status=status)
            if auth.mode == "secure":
                rows = [_public_approval(auth.store.enrich_approval(row)) for row in rows]
            return {"items": rows, "count": len(rows)}

    @application.post("/approvals/{approval_id}/approve")
    def approve(
        approval_id: str,
        decision: ApprovalDecision,
        auth: Annotated[Authority, Depends(require("approval.decide"))],
    ) -> dict[str, object]:
        try:
            if auth.mode == "secure":
                assert auth.session_token is not None
                approval, changed = operation_service(auth).decide(
                    approval_id,
                    actor_id=auth.user_id,
                    session_token=auth.session_token,
                    payload_sha256=reviewed_digest(decision),
                    approve=True,
                )
                approval = _public_approval(approval)
                return {
                    "approval": approval, "changed": changed, "operation": approval["operation"]
                }
            approval, followup, created = auth.store.approve_approval(
                approval_id, decision.approver or "demo-user"
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="approval not found") from exc
        except OperationError:
            raise
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        verified = auth.store.verify_followup(
            followup["id"], approval["customer_id"], approval["title"]
        )
        return {
            "approval": approval,
            "followup": followup,
            "created": created,
            "verified": verified,
            "verification_status": "verified" if verified else "failed",
        }

    @application.post("/approvals/{approval_id}/reject")
    def reject(
        approval_id: str,
        decision: ApprovalDecision,
        auth: Annotated[Authority, Depends(require("approval.decide"))],
    ) -> dict[str, object]:
        try:
            if auth.mode == "secure":
                assert auth.session_token is not None
                approval, changed = operation_service(auth).decide(
                    approval_id,
                    actor_id=auth.user_id,
                    session_token=auth.session_token,
                    payload_sha256=reviewed_digest(decision),
                    approve=False,
                )
                approval = _public_approval(approval)
                return {
                    "approval": approval, "changed": changed, "operation": approval["operation"]
                }
            approval, changed = auth.store.reject_approval(
                approval_id, decision.approver or "demo-user"
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="approval not found") from exc
        except OperationError:
            raise
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return {"approval": approval, "changed": changed}

    @application.get("/api/operations/{operation_id}")
    def get_operation(
        operation_id: str,
        auth: Annotated[Authority, Depends(require("read"))],
    ) -> dict[str, object]:
        return {"operation": _public_operation(scoped_operation(auth, operation_id))}

    @application.get("/api/operations/{operation_id}/events")
    def operation_events(
        operation_id: str,
        auth: Annotated[Authority, Depends(require("read"))],
    ) -> dict[str, object]:
        scoped_operation(auth, operation_id)
        rows = auth.store.list_operation_events(operation_id)
        return {"items": rows, "count": len(rows)}

    @application.post("/api/operations/{operation_id}/execute")
    def execute_operation(
        operation_id: str,
        confirmation: OperationConfirmation,
        auth: Annotated[Authority, Depends(require("operation.execute"))],
    ) -> dict[str, object]:
        try:
            service = operation_service(auth)
            assert auth.session_token is not None
            return _public_execution(
                service.execute(
                    operation_id,
                    actor_id=auth.user_id,
                    session_token=auth.session_token,
                    payload_sha256=confirmation.payload_sha256,
                )
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="operation not found") from exc

    @application.post("/api/operations/{operation_id}/verify")
    def verify_operation(
        operation_id: str,
        confirmation: OperationConfirmation,
        auth: Annotated[Authority, Depends(require("operation.execute"))],
    ) -> dict[str, object]:
        try:
            service = operation_service(auth)
            assert auth.session_token is not None
            return _public_execution(
                service.verify(
                    operation_id,
                    actor_id=auth.user_id,
                    session_token=auth.session_token,
                    payload_sha256=confirmation.payload_sha256,
                )
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="operation not found") from exc

    @application.post("/api/operations/{operation_id}/revoke")
    def revoke_operation(
        operation_id: str,
        confirmation: OperationConfirmation,
        auth: Annotated[Authority, Depends(require("approval.decide"))],
    ) -> dict[str, object]:
        try:
            service = operation_service(auth)
            assert auth.session_token is not None
            operation, changed = service.revoke(
                operation_id,
                actor_id=auth.user_id,
                session_token=auth.session_token,
                payload_sha256=confirmation.payload_sha256,
            )
            return {"operation": _public_operation(operation), "changed": changed}
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="operation not found") from exc

    return application


_default_app: FastAPI | None = None
_default_app_lock = RLock()


def __getattr__(name: str) -> FastAPI | DemoStore:
    """Keep the ASGI/legacy exports lazy so factory imports are side-effect free."""
    if name == "store":
        return _demo_store()
    if name == "app":
        global _default_app
        with _default_app_lock:
            if _default_app is None:
                _default_app = create_app()
            return _default_app
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
