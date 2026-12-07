"""Host recovery and bounded, offline verification of exported evidence."""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import stat
import sys
from dataclasses import replace
from pathlib import Path

from browserops_core.evidence import MAX_ARCHIVE_BYTES, EvidenceError, verify_evidence_archive

from .evidence_lifecycle import reconcile_terminal_evidence
from .evidence_store import EvidenceStoreError
from .identity import IdentityStore
from .security import SecurityConfig
from .workspaces import WorkspaceRegistry


def _read_archive(path: Path) -> bytes:
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_ARCHIVE_BYTES:
            raise EvidenceError("evidence_archive_invalid")
        content = source.read(MAX_ARCHIVE_BYTES + 1)
    if len(content) > MAX_ARCHIVE_BYTES:
        raise EvidenceError("evidence_archive_too_large")
    return content


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    verify = commands.add_parser("verify", help="verify a downloaded ZIP without extracting it")
    verify.add_argument("archive", type=Path)
    verify.add_argument("--sha256", help="optional independently recorded archive SHA-256")
    reconcile = commands.add_parser("reconcile", help="seal registered terminal attempts")
    reconcile.add_argument("--data-dir", type=Path)
    reconcile.add_argument("--workspace", required=True)
    reconcile.add_argument("--run-id", help="recover this run regardless of its queue age")
    reconcile.add_argument("--limit", type=int, default=100, help="latest 1–100 runs (default 100)")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    identity: IdentityStore | None = None
    registry: WorkspaceRegistry | None = None
    try:
        if args.command == "verify":
            manifest = verify_evidence_archive(
                _read_archive(args.archive), expected_sha256=args.sha256
            )
            print(json.dumps({"integrity": "valid", "manifest": manifest}, sort_keys=True))
            return 0
        if not 1 <= args.limit <= 100:
            raise ValueError("invalid_limit")
        config = SecurityConfig.from_env()
        if config.mode != "secure":
            raise ValueError("secure_evidence_required")
        if args.data_dir is not None:
            config = replace(config, data_dir=args.data_dir)
        identity = IdentityStore(config.identity_path)
        registry = WorkspaceRegistry(config, identity)
        context = registry.get(args.workspace)
        run_ids = (
            [args.run_id]
            if args.run_id
            else [row["id"] for row in context.store.list_agent_runs(args.limit)]
        )
        items = [reconcile_terminal_evidence(context, run_id) for run_id in run_ids]
        print(json.dumps({"workspace_id": context.id, "items": items}, sort_keys=True))
        return 1 if any(item["status"] == "failed" for item in items) else 0
    except (EvidenceError, EvidenceStoreError) as exc:
        print(json.dumps({"error_code": exc.code}), file=sys.stderr)
        return 1
    except (OSError, ValueError, KeyError, sqlite3.Error):
        # Raw exceptions can contain capture paths or database internals.
        print('{"error_code":"evidence_unavailable"}', file=sys.stderr)
        return 1
    finally:
        if registry is not None:
            registry.close()
        if identity is not None:
            identity.close()


if __name__ == "__main__":
    raise SystemExit(main())
