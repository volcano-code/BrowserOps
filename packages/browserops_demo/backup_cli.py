"""Create, verify or restore private offline BrowserOps deployment backups."""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

from .backup import BackupError, create_backup, restore_backup, verify_backup
from .maintenance import MaintenanceError


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    backup = commands.add_parser(
        "backup", help="snapshot stopped runtimes into a new private directory"
    )
    backup.add_argument("--data-dir", type=Path, required=True)
    backup.add_argument("--output", type=Path, required=True)
    verify = commands.add_parser(
        "verify", help="verify exact database inventory, integrity and bindings"
    )
    verify.add_argument("backup_dir", type=Path)
    verify.add_argument("--manifest-sha256")
    restore = commands.add_parser(
        "restore", help="restore into a new, nonexistent deployment directory"
    )
    restore.add_argument("backup_dir", type=Path)
    restore.add_argument("--data-dir", type=Path, required=True)
    restore.add_argument("--manifest-sha256")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "backup":
            result = create_backup(args.data_dir, args.output)
        elif args.command == "restore":
            result = restore_backup(
                args.backup_dir, args.data_dir, expected_sha256=args.manifest_sha256
            )
        else:
            result = verify_backup(args.backup_dir, expected_sha256=args.manifest_sha256)
        print(json.dumps(result, sort_keys=True))
        return 0
    except (BackupError, MaintenanceError) as exc:
        code = exc.code
    except (OSError, ValueError, KeyError, sqlite3.Error):
        code = "backup_unavailable"
    print(
        json.dumps(
            {"status": "failed", "operation": args.command, "error_code": code}, sort_keys=True
        ),
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
