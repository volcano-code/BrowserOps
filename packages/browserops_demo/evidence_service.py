"""Session-authorized access to the local workspace evidence vault.

Resolve the trusted workspace before calling this service. All methods use the
identity -> workspace lock order, keep authority checks and local materialization
in one synchronous call, and never hold those locks during HTTP delivery.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .evidence_store import EvidenceStoreError
from .identity import IdentityStore
from .workspaces import WorkspaceContext


class EvidenceService:
    def __init__(self, context: WorkspaceContext, identity: IdentityStore) -> None:
        expected = Path(identity.path).parent / "workspaces" / context.id / "data.sqlite3"
        if (
            identity.path == ":memory:"
            or context.database_path != expected.resolve()
            or Path(context.store.db_path).resolve() != context.database_path
        ):
            raise EvidenceStoreError("evidence_workspace_mismatch", 409)
        self.context = context
        self.identity = identity

    @contextmanager
    def _authorized(
        self, actor_id: str, session_token: str | None, permission: str
    ) -> Iterator[Callable[[], None]]:
        def validate() -> None:
            self.identity.assert_operation_actor(
                workspace_id=self.context.id,
                actor_id=actor_id,
                session_token=session_token,
                permission=permission,
            )

        try:
            with self.identity.operation_guard(
                workspace_id=self.context.id,
                actor_id=actor_id,
                session_token=session_token,
                permission=permission,
            ):
                # The store invokes this again after acquiring its own lock and
                # before committing an audit or mutation. A wait for that lock
                # can outlive a session even while revocation is serialized.
                yield validate
                validate()
        except sqlite3.Error:
            # Database/trigger messages can contain private data or host paths.
            raise EvidenceStoreError("evidence_storage_unavailable", 503) from None

    def status(self, run_id: str, *, actor_id: str, session_token: str | None) -> dict[str, Any]:
        with self._authorized(actor_id, session_token, "read") as validate:
            return self.context.store.get_evidence_status(
                run_id,
                workspace_id=self.context.id,
                data_binding=self.context.data_binding,
                validate_request=validate,
            )

    def download(
        self, run_id: str, *, actor_id: str, session_token: str | None
    ) -> tuple[dict[str, Any], bytes]:
        with self._authorized(actor_id, session_token, "evidence.read") as validate:
            return self.context.store.download_evidence(
                run_id,
                workspace_id=self.context.id,
                data_binding=self.context.data_binding,
                actor_id=actor_id,
                validate_request=validate,
            )

    def policy(self, *, actor_id: str, session_token: str | None) -> dict[str, Any]:
        with self._authorized(actor_id, session_token, "evidence.manage") as validate:
            return self.context.store.evidence_policy(
                workspace_id=self.context.id,
                data_binding=self.context.data_binding,
                validate_request=validate,
            )

    def update_policy(
        self, *, actor_id: str, session_token: str | None, retention_days: int
    ) -> dict[str, Any]:
        with self._authorized(actor_id, session_token, "evidence.manage") as validate:
            return self.context.store.set_evidence_policy(
                workspace_id=self.context.id,
                data_binding=self.context.data_binding,
                retention_days=retention_days,
                actor_id=actor_id,
                validate_request=validate,
            )

    def prune(
        self,
        *,
        actor_id: str,
        session_token: str | None,
        dry_run: bool = True,
        limit: int = 100,
    ) -> dict[str, Any]:
        with self._authorized(actor_id, session_token, "evidence.manage") as validate:
            return self.context.store.prune_evidence(
                workspace_id=self.context.id,
                data_binding=self.context.data_binding,
                actor_id=actor_id,
                dry_run=dry_run,
                limit=limit,
                validate_request=validate,
            )

    def audit_export(
        self,
        *,
        actor_id: str,
        session_token: str | None,
        after_id: int = 0,
        through_id: int | None = None,
        limit: int = 1000,
    ) -> dict[str, Any]:
        with self._authorized(actor_id, session_token, "audit.read") as validate:
            return self.context.store.export_evidence_audit(
                workspace_id=self.context.id,
                data_binding=self.context.data_binding,
                actor_id=actor_id,
                after_id=after_id,
                through_id=through_id,
                limit=limit,
                validate_request=validate,
            )
