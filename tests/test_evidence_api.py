"""HTTP evidence acceptance with real workspace archives and revocable sessions."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from threading import Event
from typing import Any

import pytest
from fastapi.testclient import TestClient

from browserops_core.evidence import build_evidence_archive, verify_evidence_archive
from browserops_demo.app import create_app
from browserops_demo.identity import IdentityStore, SessionGrant
from browserops_demo.security import SecurityConfig
from browserops_demo.workspaces import WorkspaceContext, WorkspaceRegistry

ORIGIN = "http://127.0.0.1:3100"
PASSWORD = "evidence-acceptance-password-42"
RUN_ID = "RUN-EVIDENCE-HTTP-001"
PRIVATE_MARKER = "Private evidence acceptance customer instruction"
BASE = f"/api/agent/runs/{RUN_ID}/evidence"

# Method, endpoint, body and the service's required workspace permission.
REQUESTS = (
    ("GET", BASE, None, "read"),
    ("GET", BASE + "/download", None, "evidence.read"),
    ("GET", "/api/evidence/policy", None, "evidence.manage"),
    ("PUT", "/api/evidence/policy", {"retention_days": 10}, "evidence.manage"),
    ("POST", "/api/evidence/prune", {}, "evidence.manage"),
    ("GET", "/api/evidence/audit/export", None, "audit.read"),
)


@dataclass
class EvidenceEnvironment:
    config: SecurityConfig
    identity: IdentityStore
    registry: WorkspaceRegistry
    alpha: WorkspaceContext
    beta: WorkspaceContext
    users: dict[str, dict[str, Any]]
    client: TestClient
    run: dict[str, Any]
    content: bytes
    sessions: dict[str, SessionGrant] = field(default_factory=dict)

    def session(self, actor: str) -> SessionGrant:
        if actor not in self.sessions:
            self.sessions[actor] = self.identity.login(actor, PASSWORD)
        return self.sessions[actor]

    def headers(
        self, actor: str = "operator", workspace: str = "alpha", *, write: bool = False
    ) -> dict[str, str]:
        grant = self.session(actor)
        headers = {
            "X-Workspace-ID": workspace,
            "Cookie": f"{self.config.cookie_name}={grant.token}",
        }
        if write:
            headers.update({"Origin": ORIGIN, "X-CSRF-Token": grant.csrf_token})
        return headers

    def request(self, spec, actor: str = "administrator", workspace: str = "alpha"):
        method, path, payload, _permission = spec
        return self.client.request(
            method,
            path,
            headers=self.headers(actor, workspace, write=method in {"PUT", "POST"}),
            json=payload,
        )


def seed_archive(
    context: WorkspaceContext,
    user_id: str,
    *,
    run_id: str = RUN_ID,
    marker: str = PRIVATE_MARKER,
) -> tuple[dict[str, Any], bytes]:
    """Capture a closed, failed attempt without inventing a verified browser run."""
    task = {
        "task_id": run_id.removeprefix("RUN-"),
        "instruction": marker,
        "goal": {"kind": "customer_lookup", "customer_id": "CUST-0005"},
    }
    store = context.store
    store.create_agent_run(
        run_id=run_id,
        task_id=task["task_id"],
        task_json=json.dumps(task),
        provider="fixture",
        idempotency_key=run_id,
        submitted_by=user_id,
        workspace_id=context.id,
    )
    run = store.claim_next_agent_run(run_id, worker_id="evidence-http-worker", lease_seconds=60)
    assert run is not None
    directory = context.artifact_root / run_id / "attempt-001"
    directory.mkdir(parents=True)
    assert store.set_agent_run_artifact_dir(
        run_id,
        str(directory),
        worker_id=run["worker_id"],
        lease_token=run["lease_token"],
    )
    (directory / "worker-result.json").write_text(
        '{"error_code":"worker_execution_failed"}\n', encoding="utf-8"
    )
    assert store.finish_agent_run(
        run_id,
        "failed",
        None,
        "worker_execution_failed",
        worker_id=run["worker_id"],
        lease_token=run["lease_token"],
    )
    current = store.get_agent_run(run_id)
    assert current is not None
    archive = build_evidence_archive(
        directory=directory,
        artifact_root=context.artifact_root,
        run=current,
        workspace_id=context.id,
        data_binding=context.data_binding,
    )
    saved = store.put_evidence_archive(
        run_id=run_id,
        attempt_count=current["attempt_count"],
        artifact_dir=str(directory),
        workspace_id=context.id,
        data_binding=context.data_binding,
        archive=archive,
    )
    assert saved["status"] == "ready"
    return current, archive.content


@pytest.fixture
def evidence(tmp_path: Path) -> Iterator[EvidenceEnvironment]:
    config = SecurityConfig(
        mode="secure",
        data_dir=tmp_path / "control",
        public_origin=ORIGIN,
        allow_insecure_http=True,
    )
    identity = IdentityStore(config.identity_path)
    registry = WorkspaceRegistry(config, identity)
    alpha = registry.provision("alpha", "Alpha evidence workspace")
    beta = registry.provision("beta", "Beta evidence workspace")
    users = {}
    for username, role in (
        ("operator", "operator"),
        ("approver", "approver"),
        ("viewer", "viewer"),
        ("administrator", "admin"),
    ):
        users[username] = identity.create_user(username, PASSWORD)
        for context in (alpha, beta):
            identity.set_membership(users[username]["id"], context.id, role)
    run, content = seed_archive(alpha, users["operator"]["id"])
    try:
        with TestClient(create_app(config, identity, registry), base_url=ORIGIN) as client:
            yield EvidenceEnvironment(
                config, identity, registry, alpha, beta, users, client, run, content
            )
    finally:
        registry.close()
        identity.close()


def assert_private_denial(response, evidence: EvidenceEnvironment, status: int) -> None:
    assert response.status_code == status, response.text
    assert response.headers["content-type"].startswith("application/json")
    assert set(response.json()) == {"detail"}
    assert not response.content.startswith(b"PK")
    assert "content-disposition" not in response.headers
    for secret in (
        PRIVATE_MARKER,
        str(evidence.alpha.database_path),
        str(evidence.alpha.artifact_root),
        *(grant.token for grant in evidence.sessions.values()),
    ):
        assert secret not in response.text


def test_role_matrix_scopes_metadata_download_and_administration(evidence) -> None:
    for actor in ("viewer", "operator", "approver", "administrator"):
        for spec in REQUESTS:
            _method, path, _payload, permission = spec
            permitted = (
                permission == "read"
                or permission == "evidence.read"
                and actor != "viewer"
                or actor == "administrator"
            )
            response = evidence.request(spec, actor)
            if not permitted:
                assert_private_denial(response, evidence, 403)
                continue
            assert response.status_code == 200, (actor, path, response.text)
            assert response.headers["cache-control"] == "no-store"
            assert response.headers["x-content-type-options"] == "nosniff"
            if path == BASE:
                metadata = response.json()["evidence"]
                assert metadata["status"] == "ready"
                assert metadata["run_id"] == RUN_ID
                assert metadata["attempt_count"] == 1
                assert metadata["archive_sha256"] == hashlib.sha256(evidence.content).hexdigest()
                assert PRIVATE_MARKER not in response.text
                assert str(evidence.alpha.artifact_root) not in response.text
                assert "manifest" not in metadata
            elif path.endswith("/download"):
                assert response.content == evidence.content
                assert response.headers["content-type"] == "application/zip"
                assert int(response.headers["content-length"]) == len(evidence.content)
                assert response.headers["content-disposition"] == (
                    f'attachment; filename="browserops-{RUN_ID}.zip"'
                )
                manifest = verify_evidence_archive(
                    response.content, expected_sha256=response.headers["x-evidence-sha256"]
                )
                assert manifest["workspace_id"] == "alpha"
                assert manifest["run_id"] == RUN_ID


def test_no_session_means_no_evidence_metadata_or_administration(evidence) -> None:
    for method, path, payload, _permission in REQUESTS:
        response = evidence.client.request(
            method, path, headers={"X-Workspace-ID": "alpha"}, json=payload
        )
        assert_private_denial(response, evidence, 401)


def test_live_worker_capability_has_no_vault_authority(evidence) -> None:
    context = evidence.alpha
    task = {
        "task_id": "EVIDENCE-SERVICE-001",
        "instruction": "Find CUST-0005.",
        "goal": {"kind": "customer_lookup", "customer_id": "CUST-0005"},
    }
    context.store.create_agent_run(
        run_id="RUN-EVIDENCE-SERVICE-001",
        task_id=task["task_id"],
        task_json=json.dumps(task),
        provider="fixture",
        idempotency_key="evidence-service-live",
        submitted_by=evidence.users["operator"]["id"],
        workspace_id=context.id,
    )
    run = context.store.claim_next_agent_run(
        "RUN-EVIDENCE-SERVICE-001", worker_id="evidence-service-worker", lease_seconds=60
    )
    assert run is not None
    token = evidence.identity.issue_service_token(
        context.id, evidence.users["operator"]["id"], context=context, run=run
    )
    headers = {"X-Workspace-ID": context.id, "Authorization": f"Bearer {token}"}
    assert evidence.client.get("/api/workspace", headers=headers).status_code == 200
    for method, path, payload, _permission in REQUESTS:
        response = evidence.client.request(method, path, headers=headers, json=payload)
        assert_private_denial(response, evidence, 403)
        assert token not in response.text


def test_identical_run_ids_are_resolved_only_inside_selected_workspace(evidence) -> None:
    _run, beta_content = seed_archive(
        evidence.beta, evidence.users["operator"]["id"], marker="Beta-only private instruction"
    )
    assert beta_content != evidence.content
    for context, content in ((evidence.alpha, evidence.content), (evidence.beta, beta_content)):
        response = evidence.client.get(
            BASE + "/download", headers=evidence.headers(workspace=context.id)
        )
        assert response.status_code == 200, response.text
        assert response.content == content
        assert verify_evidence_archive(response.content)["workspace_id"] == context.id
    evidence.identity.remove_membership(evidence.users["operator"]["id"], "beta")
    denied = evidence.client.get(BASE + "/download", headers=evidence.headers(workspace="beta"))
    assert_private_denial(denied, evidence, 404)


@pytest.mark.parametrize(
    "spec", REQUESTS, ids=("status", "download", "policy", "update", "prune", "export")
)
def test_session_logout_after_dependency_cannot_pass_final_guard(evidence, monkeypatch, spec):
    grant = evidence.session("administrator")
    original = evidence.registry.get
    intercepted = []

    def resolve_then_logout(workspace_id):
        context = original(workspace_id)
        evidence.identity.logout(grant.token)
        intercepted.append(True)
        return context

    monkeypatch.setattr(evidence.registry, "get", resolve_then_logout)
    response = evidence.request(spec)
    assert intercepted
    assert_private_denial(response, evidence, 401)
    assert response.json()["detail"] == "session_invalid"


@pytest.mark.parametrize("transition", ("demote", "remove", "disable", "password"))
def test_download_rechecks_current_identity_after_dependency(evidence, monkeypatch, transition):
    evidence.session("operator")
    original = evidence.registry.get

    def resolve_then_revoke(workspace_id):
        context = original(workspace_id)
        user_id = evidence.users["operator"]["id"]
        if transition == "demote":
            evidence.identity.set_membership(user_id, "alpha", "viewer")
        elif transition == "remove":
            evidence.identity.remove_membership(user_id, "alpha")
        elif transition == "disable":
            evidence.identity.set_user_active(user_id, False)
        else:
            evidence.identity.set_password("operator", PASSWORD + "-changed")
        return context

    monkeypatch.setattr(evidence.registry, "get", resolve_then_revoke)
    response = evidence.client.get(BASE + "/download", headers=evidence.headers())
    assert_private_denial(response, evidence, 401 if transition in {"disable", "password"} else 403)


def test_cross_connection_revocation_serializes_with_archive_materialization(evidence, monkeypatch):
    store = evidence.alpha.store
    original = store.download_evidence
    entered, release, revocation_started, revoked = Event(), Event(), Event(), Event()
    headers = evidence.headers()

    def pause_after_identity_guard(*args, **kwargs):
        assert evidence.identity._connection.in_transaction
        entered.set()
        assert release.wait(5), "test did not release the authorized materialization"
        return original(*args, **kwargs)

    monkeypatch.setattr(store, "download_evidence", pause_after_identity_guard)
    independent = IdentityStore(evidence.config.identity_path)

    def revoke() -> None:
        revocation_started.set()
        independent.set_membership(evidence.users["operator"]["id"], "alpha", "viewer")
        revoked.set()

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            read = executor.submit(evidence.client.get, BASE + "/download", headers=headers)
            try:
                assert entered.wait(5)
                change = executor.submit(revoke)
                assert revocation_started.wait(5)
                assert not revoked.wait(0.05), "revocation bypassed the identity transaction"
            finally:
                release.set()
            response = read.result(timeout=5)
            change.result(timeout=5)
        assert response.status_code == 200
        assert response.content == evidence.content
        assert revoked.is_set()
        denied = evidence.client.get(BASE + "/download", headers=headers)
        assert_private_denial(denied, evidence, 403)
    finally:
        release.set()
        independent.close()


@pytest.mark.parametrize(
    ("spec", "method_name"),
    tuple(
        zip(
            REQUESTS,
            (
                "get_evidence_status",
                "download_evidence",
                "evidence_policy",
                "set_evidence_policy",
                "prune_evidence",
                "export_evidence_audit",
            ),
            strict=True,
        )
    ),
    ids=("status", "download", "policy", "update", "prune", "export"),
)
def test_session_expiry_while_waiting_for_workspace_cannot_materialize_or_commit(
    evidence, monkeypatch, spec, method_name
):
    store = evidence.alpha.store
    grant = evidence.session("administrator")
    original = getattr(store, method_name)
    initial_audit = store._connection.execute("SELECT * FROM evidence_audit ORDER BY id").fetchall()
    initial_policy = store.evidence_policy(
        workspace_id="alpha", data_binding=evidence.alpha.data_binding
    )
    intercepted = []

    def call_after_wait(*args, **kwargs):
        validator = kwargs.get("validate_request")
        assert callable(validator), "service omitted the workspace transaction authority check"

        def expire_when_locked():
            assert evidence.identity._connection.in_transaction
            assert store._connection.in_transaction
            intercepted.append(True)
            monkeypatch.setattr(evidence.identity, "_now", lambda: grant.expires_at)
            validator()

        return original(*args, **{**kwargs, "validate_request": expire_when_locked})

    monkeypatch.setattr(store, method_name, call_after_wait)
    response = evidence.request(spec)
    assert intercepted
    assert_private_denial(response, evidence, 401)
    assert response.json()["detail"] == "session_invalid"
    assert (
        store._connection.execute("SELECT * FROM evidence_audit ORDER BY id").fetchall()
        == initial_audit
    )
    assert not evidence.identity._connection.in_transaction
    assert not store._connection.in_transaction
    monkeypatch.setattr(store, method_name, original)
    assert (
        store.evidence_policy(workspace_id="alpha", data_binding=evidence.alpha.data_binding)
        == initial_policy
    )


@pytest.mark.parametrize("method_name", ("get_evidence_status", "download_evidence"))
def test_expiry_after_materialization_withholds_response(evidence, monkeypatch, method_name):
    grant = evidence.session("operator")
    store = evidence.alpha.store
    original = getattr(store, method_name)
    materialized = []

    def read_then_expire(*args, **kwargs):
        result = original(*args, **kwargs)
        materialized.append(True)
        monkeypatch.setattr(evidence.identity, "_now", lambda: grant.expires_at)
        return result

    monkeypatch.setattr(store, method_name, read_then_expire)
    path = BASE + ("/download" if method_name == "download_evidence" else "")
    response = evidence.client.get(path, headers=evidence.headers())
    assert materialized
    assert_private_denial(response, evidence, 401)


@pytest.mark.parametrize("substitution", ("store", "binding"))
def test_workspace_binding_is_rechecked_at_materialization(evidence, monkeypatch, substitution):
    original = evidence.registry.get

    def resolve_then_substitute(workspace_id):
        context = original(workspace_id)
        if substitution == "store":
            return replace(
                context, store=evidence.beta.store, database_path=evidence.beta.database_path
            )
        with sqlite3.connect(context.database_path) as connection:
            connection.execute(
                "UPDATE workspace_binding SET data_binding=?", (evidence.beta.data_binding,)
            )
        return context

    monkeypatch.setattr(evidence.registry, "get", resolve_then_substitute)
    response = evidence.client.get(BASE + "/download", headers=evidence.headers())
    assert_private_denial(response, evidence, 409 if substitution == "store" else 503)


def test_policy_and_pruning_require_origin_and_session_csrf(evidence) -> None:
    for method, path, payload, _permission in REQUESTS:
        if method not in {"PUT", "POST"}:
            continue
        valid = evidence.headers("administrator", write=True)
        for change in (
            {"Origin": None},
            {"Origin": "https://attacker.example"},
            {"X-CSRF-Token": None},
            {"X-CSRF-Token": "unrelated-session-csrf"},
        ):
            headers = {**valid, **change}
            response = evidence.client.request(
                method,
                path,
                headers={k: v for k, v in headers.items() if v is not None},
                json=payload,
            )
            assert_private_denial(response, evidence, 403)


@pytest.mark.parametrize(
    ("method", "path", "payload"),
    (
        ("PUT", "/api/evidence/policy", {"retention_days": True}),
        ("PUT", "/api/evidence/policy", {"retention_days": "30"}),
        ("PUT", "/api/evidence/policy", {"retention_days": 0}),
        ("PUT", "/api/evidence/policy", {"retention_days": 366}),
        ("PUT", "/api/evidence/policy", {"retention_days": 5, "path": PRIVATE_MARKER}),
        ("POST", "/api/evidence/prune", {"dry_run": "false"}),
        ("POST", "/api/evidence/prune", {"limit": True}),
        ("POST", "/api/evidence/prune", {"limit": 101}),
        ("POST", "/api/evidence/prune", {"run_id": PRIVATE_MARKER}),
        ("GET", "/api/evidence/audit/export?limit=1001", None),
        ("GET", "/api/evidence/audit/export?after_id=-1", None),
        ("GET", "/api/evidence/audit/export?after_id=9223372036854775808", None),
        ("GET", "/api/evidence/audit/export?through_id=-1", None),
        ("GET", "/api/evidence/audit/export?through_id=9223372036854775808", None),
    ),
)
def test_invalid_inputs_are_bounded_and_never_echoed(evidence, method, path, payload):
    response = evidence.client.request(
        method,
        path,
        headers=evidence.headers("administrator", write=method in {"PUT", "POST"}),
        json=payload,
    )
    assert_private_denial(response, evidence, 422)


def test_retention_changes_apply_to_future_captures(evidence) -> None:
    initial = evidence.client.get(BASE, headers=evidence.headers()).json()["evidence"]
    policy = evidence.client.get("/api/evidence/policy", headers=evidence.headers("administrator"))
    assert policy.status_code == 200
    assert policy.json()["policy"]["retention_days"] == 30
    updated = evidence.client.put(
        "/api/evidence/policy",
        headers=evidence.headers("administrator", write=True),
        json={"retention_days": 1},
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["policy"]["retention_days"] == 1
    existing = evidence.client.get(BASE, headers=evidence.headers()).json()["evidence"]
    assert existing["expires_at"] == initial["expires_at"]
    assert existing["retention_days"] == 30
    run_id = "RUN-EVIDENCE-HTTP-FUTURE"
    seed_archive(evidence.alpha, evidence.users["operator"]["id"], run_id=run_id)
    future = evidence.client.get(
        f"/api/agent/runs/{run_id}/evidence", headers=evidence.headers()
    ).json()["evidence"]
    assert future["retention_days"] == 1
    assert future["expires_at"] - future["created_at"] == pytest.approx(24 * 60 * 60)
    assert initial["expires_at"] - initial["created_at"] == pytest.approx(30 * 24 * 60 * 60)


def test_expiry_blocks_download_before_explicit_pruning(evidence, monkeypatch) -> None:
    store = evidence.alpha.store
    ready = evidence.client.get(BASE, headers=evidence.headers()).json()["evidence"]
    monkeypatch.setattr(store, "_evidence_now", lambda: ready["expires_at"])
    expired = evidence.client.get(BASE, headers=evidence.headers()).json()["evidence"]
    assert expired["status"] == "expired"
    assert expired["archive_sha256"] == ready["archive_sha256"]
    assert_private_denial(
        evidence.client.get(BASE + "/download", headers=evidence.headers()), evidence, 410
    )
    preview = evidence.client.post(
        "/api/evidence/prune", headers=evidence.headers("administrator", write=True), json={}
    )
    assert preview.status_code == 200, preview.text
    assert preview.json()["dry_run"] is True
    after_preview = evidence.client.get(BASE, headers=evidence.headers()).json()["evidence"]
    assert after_preview["status"] == "expired"
    assert after_preview["stored_bytes"] == len(evidence.content)
    removed = evidence.client.post(
        "/api/evidence/prune",
        headers=evidence.headers("administrator", write=True),
        json={"dry_run": False},
    )
    assert removed.status_code == 200, removed.text
    assert removed.json()["dry_run"] is False
    tombstone = evidence.client.get(BASE, headers=evidence.headers()).json()["evidence"]
    assert tombstone["status"] == "pruned"
    assert tombstone["stored_bytes"] == 0
    assert tombstone["archive_sha256"] == ready["archive_sha256"]
    assert_private_denial(
        evidence.client.get(BASE + "/download", headers=evidence.headers()), evidence, 410
    )
    # Vault pruning is scoped to its retained BLOBs. Source attempt diagnostics
    # have a separate operator-managed lifecycle, not a hidden HTTP path deletion.
    assert Path(evidence.run["artifact_dir"]).is_dir()


def test_corrupt_persisted_archive_never_reaches_http_client(evidence) -> None:
    store = evidence.alpha.store
    altered = bytearray(evidence.content)
    altered[len(altered) // 2] ^= 1
    with store._connection:
        # A host administrator can alter even a protected database. The download
        # integrity check must still catch an accidental/deliberate byte mismatch.
        store._connection.execute("DROP TRIGGER immutable_evidence_archive")
        store._connection.execute(
            "UPDATE evidence_archives SET archive_blob=? WHERE run_id=?", (bytes(altered), RUN_ID)
        )
    response = evidence.client.get(BASE + "/download", headers=evidence.headers())
    assert_private_denial(response, evidence, 503)
    assert "corrupt" in response.json()["detail"]
    audit = evidence.client.get(
        "/api/evidence/audit/export", headers=evidence.headers("administrator")
    )
    assert audit.status_code == 200
    assert "corrupt" in audit.text


def test_export_uses_frozen_finite_pages_and_records_download_actor(evidence) -> None:
    downloaded = evidence.client.get(BASE + "/download", headers=evidence.headers())
    assert downloaded.status_code == 200
    first = evidence.client.get(
        "/api/evidence/audit/export?limit=1", headers=evidence.headers("administrator")
    )
    assert first.status_code == 200, first.text
    assert first.headers["content-disposition"] == (
        'attachment; filename="browserops-evidence-audit.json"'
    )
    page = first.json()
    upper = page["through_id"]
    items = list(page["items"])
    for _ in range(20):
        if not page["has_more"]:
            break
        after = page["next_after_id"]
        response = evidence.client.get(
            f"/api/evidence/audit/export?limit=1&after_id={after}&through_id={upper}",
            headers=evidence.headers("administrator"),
        )
        assert response.status_code == 200, response.text
        page = response.json()
        assert page["through_id"] == upper
        assert page["next_after_id"] > after
        items.extend(page["items"])
    else:
        pytest.fail("audit pagination failed to terminate at its frozen upper cursor")
    assert items
    assert len({item["id"] for item in items}) == len(items)
    assert all(item["id"] <= upper for item in items)
    exported = json.dumps(items)
    assert evidence.users["operator"]["id"] in exported
    assert RUN_ID in exported
    assert "download" in exported
    assert PRIVATE_MARKER not in exported
    assert str(evidence.alpha.artifact_root) not in exported
    for grant in evidence.sessions.values():
        assert grant.token not in exported
    later = evidence.client.get(
        "/api/evidence/audit/export", headers=evidence.headers("administrator")
    ).json()
    assert later["through_id"] > upper
    assert "export" in json.dumps(later["items"])
    beta = evidence.client.get(
        "/api/evidence/audit/export", headers=evidence.headers("administrator", "beta")
    )
    assert beta.status_code == 200
    assert RUN_ID not in beta.text


@pytest.mark.parametrize(
    "spec",
    (REQUESTS[1], REQUESTS[3], REQUESTS[4], REQUESTS[5]),
    ids=("download", "update", "prune", "export"),
)
def test_unavailable_audit_prevents_disclosure_or_mutation(evidence, spec):
    store = evidence.alpha.store
    initial = store.evidence_policy(workspace_id="alpha", data_binding=evidence.alpha.data_binding)
    with store._connection:
        store._connection.execute(
            "CREATE TRIGGER reject_evidence_audit BEFORE INSERT ON evidence_audit "
            "BEGIN SELECT RAISE(ABORT, 'private database path and diagnostic'); END"
        )
    response = evidence.request(spec)
    assert_private_denial(response, evidence, 503)
    assert response.json()["detail"] == "evidence_storage_unavailable"
    assert "private database path" not in response.text
    assert (
        store.evidence_policy(workspace_id="alpha", data_binding=evidence.alpha.data_binding)
        == initial
    )
    assert not store._connection.in_transaction
    assert not evidence.identity._connection.in_transaction


def test_unavailable_authority_is_sanitized_without_materializing_archive(evidence, monkeypatch):
    @contextmanager
    def unavailable(*args, **kwargs):
        raise sqlite3.OperationalError("private identity database diagnostic")
        yield  # pragma: no cover

    monkeypatch.setattr(evidence.identity, "operation_guard", unavailable)
    response = evidence.client.get(BASE + "/download", headers=evidence.headers())
    assert_private_denial(response, evidence, 503)
    assert response.json()["detail"] == "evidence_storage_unavailable"
    assert "private identity" not in response.text


def test_explicit_demo_mode_has_no_vault_api(tmp_path, monkeypatch):
    import browserops_demo.app as app_module
    from browserops_demo.store import DemoStore

    store = DemoStore(tmp_path / "demo.sqlite3")
    monkeypatch.setattr(app_module, "store", store, raising=False)
    config = SecurityConfig(mode="demo", data_dir=tmp_path / "demo-data")
    try:
        with TestClient(create_app(config)) as client:
            for method, path, payload, _permission in REQUESTS:
                response = client.request(method, path, json=payload)
                assert response.status_code == 403
                assert response.json() == {"detail": "secure_evidence_required"}
                assert response.headers["cache-control"] == "no-store"
    finally:
        store.close()
