"""Seal a terminal attempt from its registered host-owned capture directory.

This host operation is deliberately separate from business completion. A lost
archive acknowledgement can be reconciled without rerunning the browser or
changing a verified business result. No caller supplies a source filesystem path.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, TypedDict

from browserops_core.evidence import EvidenceError, build_evidence_archive

from .evidence_store import EvidenceStoreError
from .workspaces import WorkspaceContext

_TERMINAL = frozenset({"verified", "completed_unverified", "failed", "cancelled"})


class _EvidenceScope(TypedDict):
    workspace_id: str
    data_binding: str


def reconcile_terminal_evidence(
    context: WorkspaceContext, run_id: str, *, expected_attempt: int | None = None
) -> dict[str, Any]:
    """Capture at most one current terminal attempt, with a fenced store commit.

    The supervisor calls this only after child shutdown. A trusted host operator
    can also reconcile a terminal row left behind by a crash. The store rechecks
    the exact run/attempt/source binding in its own transaction after capture.
    """
    store = context.store
    scope: _EvidenceScope = {"workspace_id": context.id, "data_binding": context.data_binding}
    status = store.get_evidence_status(run_id, **scope)
    run = store.get_agent_run(run_id)
    if run is None:
        raise EvidenceStoreError("evidence_run_not_found", 404)
    if expected_attempt is not None and run["attempt_count"] != expected_attempt:
        raise EvidenceStoreError("evidence_stale_attempt", 409)
    if run["status"] not in _TERMINAL or run["attempt_count"] == 0:
        return status
    if status["status"] in {"ready", "expired", "pruned"}:
        return status
    attempt = run["attempt_count"]
    try:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", run_id):
            raise EvidenceError("evidence_source_invalid")
        if not isinstance(run["artifact_dir"], str):
            raise EvidenceError("evidence_source_unavailable")
        expected = context.artifact_root / run_id / f"attempt-{attempt:03d}"
        # Keep the original spelling: resolve() here would hide a symlink before
        # the bounded, descriptor-based capture checks inspect the source tree.
        directory = Path(run["artifact_dir"])
        if directory != expected or not directory.is_absolute():
            raise EvidenceError("evidence_source_invalid")
        archive = build_evidence_archive(
            directory=directory,
            artifact_root=context.artifact_root,
            run=run,
            **scope,
        )
        return store.put_evidence_archive(
            run_id=run_id,
            attempt_count=attempt,
            artifact_dir=str(directory),
            archive=archive,
            **scope,
        )
    except EvidenceError as exc:
        return store.record_evidence_failure(
            run_id=run_id, attempt_count=attempt, code=exc.code, **scope
        )
    except OSError:
        return store.record_evidence_failure(
            run_id=run_id, attempt_count=attempt, code="evidence_source_unavailable", **scope
        )
    except EvidenceStoreError as exc:
        # A workspace/attempt mismatch is not a new capture failure for the
        # current owner. A quota failure, however, can be retried after pruning.
        if exc.code != "evidence_quota_exceeded":
            raise
        return store.record_evidence_failure(
            run_id=run_id, attempt_count=attempt, code=exc.code, **scope
        )
