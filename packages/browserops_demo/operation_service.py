"""Host-controlled local approved writes with serialized, revocable authority.

The browser agent never receives these methods as tools. Identity locks are held
only across short local database operations, in identity -> workspace order.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from .identity import AuthorizationError, IdentityStore
from .operations import OperationError
from .workspaces import WorkspaceContext


class ApprovedOperationService:
    def __init__(self, context: WorkspaceContext, identity: IdentityStore) -> None:
        expected = Path(identity.path).parent / "workspaces" / context.id / "data.sqlite3"
        if (
            identity.path == ":memory:"
            or context.database_path != expected.resolve()
            or Path(context.store.db_path).resolve() != context.database_path
        ):
            raise ValueError("operation identity and workspace must share the trusted data root")
        self.context = context
        self.identity = identity

    def _actor(self, actor_id: str, session_token: str | None, permission: str) -> None:
        self.identity.assert_operation_actor(
            workspace_id=self.context.id,
            actor_id=actor_id,
            session_token=session_token,
            permission=permission,
        )

    def _validate_approvals(self, operation: dict[str, Any], *, execution: bool) -> None:
        proposer = operation.get("proposer_stamp")
        if not isinstance(proposer, dict) or proposer.get("user_id") != operation["created_by"]:
            raise OperationError("operation_corrupt")
        self.identity.assert_authority_stamp(proposer, self.context.id, "proposal.create")
        approver = operation.get("approver_stamp")
        if execution or approver is not None:
            if not isinstance(approver, dict) or approver.get("user_id") != operation.get(
                "approved_by"
            ):
                raise OperationError("operation_corrupt")
            self.identity.assert_authority_stamp(approver, self.context.id, "approval.decide")

    def create_proposal(
        self,
        *,
        actor_id: str,
        session_token: str | None,
        customer_id: str,
        title: str,
        reason: str,
        idempotency_key: str,
    ) -> tuple[dict[str, Any], bool]:
        with self.identity.operation_guard(
            workspace_id=self.context.id,
            actor_id=actor_id,
            session_token=session_token,
            permission="proposal.create",
        ) as proposer:
            return self.context.store.create_bound_approval(
                workspace_id=self.context.id,
                data_binding=self.context.data_binding,
                created_by=actor_id,
                proposer_stamp=proposer,
                customer_id=customer_id,
                title=title,
                reason=reason,
                idempotency_key=idempotency_key,
                validate_request=lambda: self._actor(actor_id, session_token, "proposal.create"),
            )

    def decide(
        self,
        approval_id: str,
        *,
        actor_id: str,
        session_token: str | None,
        payload_sha256: str,
        approve: bool,
    ) -> tuple[dict[str, Any], bool]:
        with self.identity.operation_guard(
            workspace_id=self.context.id,
            actor_id=actor_id,
            session_token=session_token,
            permission="approval.decide",
        ) as decider:

            def validate(operation: dict[str, Any]) -> None:
                if approve:
                    self._validate_approvals(operation, execution=False)

            return self.context.store.decide_bound_approval(
                approval_id,
                workspace_id=self.context.id,
                data_binding=self.context.data_binding,
                actor_id=actor_id,
                payload_sha256=payload_sha256,
                approve=approve,
                decider_stamp=decider,
                validate_authority=validate,
                validate_request=lambda: self._actor(actor_id, session_token, "approval.decide"),
            )

    @staticmethod
    def _response(
        operation: dict[str, Any],
        *,
        created: bool = False,
        unavailable: bool = False,
    ) -> dict[str, Any]:
        status = operation["status"]
        verified = status == "verified" and not unavailable
        verification_status = (
            "pending"
            if unavailable
            else "verified"
            if verified
            else "failed"
            if status == "verification_failed"
            else "pending"
        )
        return {
            "operation": operation,
            # This is the persisted commit receipt. Fresh readback determines
            # verified; a receipt alone is never a verification claim.
            "followup": operation.get("result"),
            "created": created,
            "verified": verified,
            "verification_status": verification_status,
            "error_code": "verification_unavailable"
            if unavailable
            else operation.get("error_code"),
        }

    def _confirm(
        self,
        operation: dict[str, Any],
        *,
        actor_id: str,
        session_token: str | None,
        payload_sha256: str,
        created: bool,
    ) -> dict[str, Any]:
        try:
            verified = self.context.store.verify_operation(
                operation["id"],
                workspace_id=self.context.id,
                data_binding=self.context.data_binding,
                actor_id=actor_id,
                payload_sha256=payload_sha256,
                validate_request=lambda: self._actor(actor_id, session_token, "operation.execute"),
            )
        except AuthorizationError:
            # PermissionError is also an OSError; denial must keep its 401/403
            # response even when an earlier business write has committed.
            raise
        except (OSError, sqlite3.DatabaseError):
            # A committed write is not undone by unavailable verification. Keep
            # its identity and receipt so an operator can reconcile by reading.
            return self._response(operation, created=created, unavailable=True)
        return self._response(verified, created=created)

    def execute(
        self,
        operation_id: str,
        *,
        actor_id: str,
        session_token: str | None,
        payload_sha256: str,
    ) -> dict[str, Any]:
        with self.identity.operation_guard(
            workspace_id=self.context.id,
            actor_id=actor_id,
            session_token=session_token,
            permission="operation.execute",
        ) as executor:

            def validate(operation: dict[str, Any]) -> None:
                self._validate_approvals(operation, execution=True)

            operation, created = self.context.store.execute_operation(
                operation_id,
                workspace_id=self.context.id,
                data_binding=self.context.data_binding,
                actor_id=actor_id,
                payload_sha256=payload_sha256,
                executor_stamp=executor,
                validate_authority=validate,
                validate_request=lambda: self._actor(actor_id, session_token, "operation.execute"),
            )
            return self._confirm(
                operation,
                actor_id=actor_id,
                session_token=session_token,
                payload_sha256=payload_sha256,
                created=created,
            )

    def verify(
        self,
        operation_id: str,
        *,
        actor_id: str,
        session_token: str | None,
        payload_sha256: str,
    ) -> dict[str, Any]:
        with self.identity.operation_guard(
            workspace_id=self.context.id,
            actor_id=actor_id,
            session_token=session_token,
            permission="operation.execute",
        ):
            operation = self.context.store.get_operation(operation_id)
            if operation is None:
                raise KeyError(operation_id)
            if (
                operation["workspace_id"] != self.context.id
                or operation["data_binding"] != self.context.data_binding
            ):
                raise OperationError("workspace_binding_mismatch")
            if operation["payload_sha256"] != payload_sha256:
                raise OperationError("payload_mismatch")
            if operation["status"] not in {"committed", "verified", "verification_failed"}:
                raise OperationError("operation_not_committed")
            # Confirmation cannot authorize a new write; approval expiry and old
            # actor revocation therefore do not prevent reading committed facts.
            return self._confirm(
                operation,
                actor_id=actor_id,
                session_token=session_token,
                payload_sha256=payload_sha256,
                created=False,
            )

    def revoke(
        self,
        operation_id: str,
        *,
        actor_id: str,
        session_token: str | None,
        payload_sha256: str,
    ) -> tuple[dict[str, Any], bool]:
        with self.identity.operation_guard(
            workspace_id=self.context.id,
            actor_id=actor_id,
            session_token=session_token,
            permission="approval.decide",
        ):
            return self.context.store.revoke_operation(
                operation_id,
                workspace_id=self.context.id,
                data_binding=self.context.data_binding,
                actor_id=actor_id,
                payload_sha256=payload_sha256,
                validate_request=lambda: self._actor(actor_id, session_token, "approval.decide"),
            )
