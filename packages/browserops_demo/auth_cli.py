"""Host-only identity administration; passwords never appear in command arguments."""

from __future__ import annotations

import argparse
import getpass
import sys
from dataclasses import replace
from pathlib import Path

from .identity import IdentityStore
from .security import PERMISSIONS, SecurityConfig
from .workspaces import WorkspaceRegistry


def _password_from_input(*, password_stdin: bool, confirm: bool = True) -> str:
    if password_stdin:
        # Bounded read also protects non-interactive callers from accidental unbounded input.
        return sys.stdin.readline(1026).removesuffix("\n").removesuffix("\r")
    password = getpass.getpass("Password (12–256 characters): ")
    if confirm and password != getpass.getpass("Confirm password: "):
        raise ValueError("passwords do not match")
    return password


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Administer BrowserOps identities and workspaces")
    parser.add_argument("--data-dir", type=Path, help="trusted server data directory")
    commands = parser.add_subparsers(dest="command", required=True)
    create_user = commands.add_parser("user-create", help="create a local user")
    create_user.add_argument("username")
    create_user.add_argument("--display-name")
    create_user.add_argument(
        "--password-stdin", action="store_true", help="read password from standard input"
    )
    create_workspace = commands.add_parser(
        "workspace-create", help="provision isolated workspace data"
    )
    create_workspace.add_argument("workspace_id")
    create_workspace.add_argument("--name", required=True)
    create_workspace.add_argument("--owner", required=True, help="existing active owner's username")
    create_workspace.add_argument(
        "--import-database", type=Path, help="copy a legacy SQLite DB; leave the original unchanged"
    )
    member_set = commands.add_parser("member-set", help="grant or change a workspace role")
    member_set.add_argument("workspace_id")
    member_set.add_argument("username")
    member_set.add_argument("role", choices=tuple(PERMISSIONS))
    member_remove = commands.add_parser("member-remove", help="remove a workspace membership")
    member_remove.add_argument("workspace_id")
    member_remove.add_argument("username")
    disable = commands.add_parser("user-disable", help="disable a user and revoke all sessions")
    disable.add_argument("username")
    reset = commands.add_parser("password-reset", help="replace a password and revoke all sessions")
    reset.add_argument("username")
    reset.add_argument(
        "--password-stdin", action="store_true", help="read password from standard input"
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    identity: IdentityStore | None = None
    registry: WorkspaceRegistry | None = None
    try:
        config = SecurityConfig.from_env()
        if args.data_dir is not None:
            config = replace(config, data_dir=args.data_dir)
        identity = IdentityStore(config.identity_path)
        if args.command == "user-create":
            user = identity.create_user(
                args.username,
                _password_from_input(password_stdin=args.password_stdin),
                display_name=args.display_name,
            )
            print(f"Created user {user['username']} ({user['id']}).")
        elif args.command == "workspace-create":
            owner = identity.get_user(args.owner)
            if owner is None or not owner["active"]:
                raise ValueError("an existing active workspace owner is required")
            registry = WorkspaceRegistry(config, identity)
            context = registry.provision(
                args.workspace_id, args.name, import_database=args.import_database
            )
            identity.set_membership(owner["id"], context.id, "admin")
            print(f"Created workspace {context.id}; administrator: {owner['username']}.")
        else:
            user = identity.get_user(args.username)
            if user is None:
                raise ValueError("user not found")
            if args.command == "member-set":
                identity.set_membership(user["id"], args.workspace_id, args.role)
                print(f"Set {user['username']} to {args.role} in {args.workspace_id}.")
            elif args.command == "member-remove":
                identity.remove_membership(user["id"], args.workspace_id)
                print(f"Removed {user['username']} from {args.workspace_id}.")
            elif args.command == "user-disable":
                identity.set_user_active(user["id"], False)
                print(f"Disabled {user['username']}; sessions revoked.")
            elif args.command == "password-reset":
                identity.set_password(
                    args.username, _password_from_input(password_stdin=args.password_stdin)
                )
                print(f"Updated password for {user['username']}; sessions revoked.")
        return 0
    except (ValueError, OSError, EOFError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    finally:
        if registry is not None:
            registry.close()
        if identity is not None:
            identity.close()


if __name__ == "__main__":
    raise SystemExit(main())
