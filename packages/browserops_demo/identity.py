"""Local identity catalog, revocable sessions, memberships and service capabilities.

Passwords use the scrypt 32 MiB / p=3 configuration listed by OWASP. Session and
service bearer secrets contain 256 random bits and are persisted only as hashes.
This catalog is intended for the same-host SQLite deployment, not federated SSO.
"""

from __future__ import annotations

import hashlib
import hmac
import math
import re
import secrets
import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from threading import BoundedSemaphore, RLock
from typing import TYPE_CHECKING, Any

from .maintenance import MaintenanceLease
from .security import PERMISSIONS, SESSION_IDLE_SECONDS, SESSION_TTL_SECONDS, allows
from .sqlite_setup import enable_wal

if TYPE_CHECKING:
    from .workspaces import WorkspaceContext

_USERNAME = re.compile(r"[a-z0-9][a-z0-9_.-]{2,63}\Z")
_WORKSPACE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")
_SESSION = re.compile(r"bos_[A-Za-z0-9_-]{43}\Z")
_SERVICE = re.compile(r"bow_[A-Za-z0-9_-]{43}\Z")
_AUDIT_ACTION = re.compile(r"[a-z][a-z0-9_.-]{0,63}\Z")
_HASHING_SLOTS = BoundedSemaphore(2)


class AuthenticationError(ValueError):
    """Stable generic authentication failure; never includes submitted secrets."""


class AuthorizationError(PermissionError):
    """A stable authority failure without user-supplied values or credentials."""

    def __init__(self, code: str = "authorization_revoked", status_code: int = 403) -> None:
        self.code = code
        self.status_code = status_code
        super().__init__(code)


class RateLimitError(AuthenticationError):
    """The persistent login-attempt window is exhausted."""


@dataclass(frozen=True)
class SessionGrant:
    token: str
    csrf_token: str
    user: dict[str, Any]
    expires_at: float


def normalize_username(username: str) -> str:
    if not isinstance(username, str):
        raise ValueError(
            "username must contain 3 to 64 letters, digits, dots, underscores or hyphens"
        )
    normalized = username.strip().lower()
    if not _USERNAME.fullmatch(normalized):
        raise ValueError(
            "username must contain 3 to 64 letters, digits, dots, underscores or hyphens"
        )
    return normalized


def validate_workspace_id(workspace_id: str) -> str:
    if not isinstance(workspace_id, str) or not _WORKSPACE.fullmatch(workspace_id):
        raise ValueError("workspace ID must be a safe identifier of 1 to 64 characters")
    return workspace_id


def _password_hash(password: str) -> str:
    if not isinstance(password, str) or not 12 <= len(password) <= 256:
        raise ValueError("password must contain 12 to 256 characters")
    salt = secrets.token_bytes(16)
    with _HASHING_SLOTS:
        digest = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=2**15,
            r=8,
            p=3,
            maxmem=64 * 1024 * 1024,
            dklen=32,
        )
    return f"scrypt$32768$8$3${salt.hex()}${digest.hex()}"


def _check_password(password: str, encoded: str) -> bool:
    if not isinstance(password, str) or not 12 <= len(password) <= 256:
        return False
    try:
        scheme, n, r, p, salt_hex, expected_hex = encoded.split("$")
        if (scheme, n, r, p) != ("scrypt", "32768", "8", "3"):
            return False
        salt, expected = bytes.fromhex(salt_hex), bytes.fromhex(expected_hex)
        if len(salt) != 16 or len(expected) != 32:
            return False
        with _HASHING_SLOTS:
            actual = hashlib.scrypt(
                password.encode("utf-8"),
                salt=salt,
                n=2**15,
                r=8,
                p=3,
                maxmem=64 * 1024 * 1024,
                dklen=32,
            )
        return hmac.compare_digest(actual, expected)
    except (ValueError, TypeError, UnicodeError):
        return False


@lru_cache(maxsize=1)
def _dummy_password_hash() -> str:
    return _password_hash(secrets.token_urlsafe(32))


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("ascii")).hexdigest()


class IdentityStore:
    def __init__(self, path: str | Path) -> None:
        self.path = (
            str(Path(path).expanduser().resolve()) if str(path) != ":memory:" else ":memory:"
        )
        self._lock = RLock()
        self._runtime_lease: MaintenanceLease | None = None
        try:
            # Hold this across the entire API/worker/admin lifetime, including
            # idle periods. Offline backups cannot race supported writers.
            if self.path != ":memory:":
                self._runtime_lease = MaintenanceLease(Path(self.path).parent)
            self._connection = sqlite3.connect(self.path, check_same_thread=False, timeout=10)
            self._connection.row_factory = sqlite3.Row
            self._connection.execute("PRAGMA foreign_keys = ON")
            if self.path != ":memory:":
                enable_wal(self._connection)
                Path(self.path).chmod(0o600)
                for suffix in ("-wal", "-shm"):
                    companion = Path(self.path + suffix)
                    if companion.exists():
                        companion.chmod(0o600)
            self._init_schema()
            # Warm this before serving logins so a first unknown account does not
            # perform two password derivations when an existing account performs one.
            self._dummy_hash = _dummy_password_hash()
        except BaseException:
            self.close()
            raise

    def _init_schema(self) -> None:
        statements = (
            """CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY, username TEXT NOT NULL UNIQUE,
                display_name TEXT NOT NULL, password_hash TEXT NOT NULL,
                active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1))
            )""",
            "CREATE TABLE IF NOT EXISTS workspaces (id TEXT PRIMARY KEY, name TEXT NOT NULL)",
            """CREATE TABLE IF NOT EXISTS memberships (
                user_id TEXT NOT NULL REFERENCES users(id),
                workspace_id TEXT NOT NULL REFERENCES workspaces(id),
                role TEXT NOT NULL CHECK(role IN ('viewer','operator','approver','admin')),
                PRIMARY KEY(user_id,workspace_id)
            )""",
            """CREATE TABLE IF NOT EXISTS sessions (
                token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id),
                csrf_token TEXT NOT NULL, created_at REAL NOT NULL,
                expires_at REAL NOT NULL, last_seen_at REAL NOT NULL
            )""",
            """CREATE TABLE IF NOT EXISTS login_windows (
                key TEXT PRIMARY KEY, started_at REAL NOT NULL, attempts INTEGER NOT NULL
            )""",
            """CREATE TABLE IF NOT EXISTS security_audit (
                id INTEGER PRIMARY KEY AUTOINCREMENT, created_at REAL NOT NULL,
                action TEXT NOT NULL, user_id TEXT, workspace_id TEXT, target TEXT,
                outcome TEXT NOT NULL
            )""",
            "CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id)",
            "CREATE INDEX IF NOT EXISTS idx_audit_workspace ON security_audit(workspace_id,id)",
            "CREATE TABLE IF NOT EXISTS identity_probe ("
            "singleton INTEGER PRIMARY KEY CHECK(singleton=1),"
            "value INTEGER NOT NULL CHECK(value IN (0,1)))",
            "INSERT OR IGNORE INTO identity_probe(singleton,value) VALUES(1,0)",
        )
        with self._lock, self._connection:
            self._connection.execute("BEGIN IMMEDIATE")
            for statement in statements:
                self._connection.execute(statement)
            self._connection.execute(
                "CREATE TABLE IF NOT EXISTS identity_schema_meta "
                "(name TEXT PRIMARY KEY, version INTEGER NOT NULL)"
            )
            self._init_service_schema()
            version = self._connection.execute(
                "SELECT version FROM identity_schema_meta WHERE name='operation_authority'"
            ).fetchone()
            if version is not None and version[0] > 1:
                raise RuntimeError("identity authority schema is newer than this application")
            columns = {row[1] for row in self._connection.execute("PRAGMA table_info(users)")}
            if "authority_version" not in columns:
                self._connection.execute(
                    "ALTER TABLE users ADD COLUMN authority_version INTEGER NOT NULL DEFAULT 1"
                )
            # Tombstones outlive membership deletion so remove -> regrant cannot
            # revive an operation approved under a previous membership.
            self._connection.execute(
                "CREATE TABLE IF NOT EXISTS membership_authority ("
                "user_id TEXT NOT NULL REFERENCES users(id),"
                "workspace_id TEXT NOT NULL REFERENCES workspaces(id),"
                "version INTEGER NOT NULL CHECK(version > 0),"
                "PRIMARY KEY(user_id,workspace_id))"
            )
            self._connection.execute(
                "INSERT OR IGNORE INTO membership_authority(user_id,workspace_id,version) "
                "SELECT user_id,workspace_id,1 FROM memberships"
            )
            self._connection.execute(
                "INSERT OR IGNORE INTO identity_schema_meta(name,version) "
                "VALUES('operation_authority',1)"
            )

    def _init_service_schema(self) -> None:
        """Retire all legacy unbound capabilities in the enclosing transaction.

        No existing session, membership or user is changed. Running pre-upgrade
        workers must be stopped: old binaries cannot enforce this new read boundary.
        """
        version = self._connection.execute(
            "SELECT version FROM identity_schema_meta WHERE name='service_capabilities'"
        ).fetchone()
        if version is not None and version[0] != 1:
            raise RuntimeError("service capability schema is unsupported by this application")
        columns = {
            row[1]: row for row in self._connection.execute("PRAGMA table_info(service_tokens)")
        }
        legacy = {"token_hash", "workspace_id", "user_id", "expires_at"}
        expected = legacy | {
            "run_id",
            "worker_id",
            "attempt_count",
            "lease_token_hash",
            "data_binding",
        }
        if version is None:
            if columns and set(columns) != legacy:
                raise RuntimeError("service capability schema metadata is inconsistent")
            if columns:
                self._connection.execute("DROP TABLE service_tokens")
            self._connection.execute(
                """CREATE TABLE service_tokens (
                    token_hash TEXT NOT NULL PRIMARY KEY,
                    workspace_id TEXT NOT NULL REFERENCES workspaces(id),
                    user_id TEXT NOT NULL REFERENCES users(id),
                    expires_at REAL NOT NULL,
                    run_id TEXT NOT NULL, worker_id TEXT NOT NULL,
                    attempt_count INTEGER NOT NULL CHECK(attempt_count > 0),
                    lease_token_hash TEXT NOT NULL CHECK(length(lease_token_hash) = 64),
                    data_binding TEXT NOT NULL
                )"""
            )
            self._connection.execute(
                "INSERT INTO identity_schema_meta(name,version) VALUES('service_capabilities',1)"
            )
        elif set(columns) != expected or any(not row[3] for row in columns.values()):
            raise RuntimeError("service capability schema metadata is inconsistent")
        self._connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_services_subject "
            "ON service_tokens(user_id,workspace_id)"
        )

    def _now(self) -> float:
        return float(
            self._connection.execute("SELECT (julianday('now') - 2440587.5) * 86400.0").fetchone()[
                0
            ]
        )

    def close(self) -> None:
        with self._lock:
            try:
                connection = getattr(self, "_connection", None)
                if connection is not None:
                    connection.close()
            finally:
                if self._runtime_lease is not None:
                    self._runtime_lease.close()

    @staticmethod
    def _public_user(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
        return {
            "id": row["id"],
            "username": row["username"],
            "display_name": row["display_name"],
            "active": bool(row["active"]),
        }

    def _audit(
        self,
        action: str,
        *,
        user_id: str | None = None,
        workspace_id: str | None = None,
        target: str | None = None,
        outcome: str = "allowed",
    ) -> None:
        if not _AUDIT_ACTION.fullmatch(action) or outcome not in {"allowed", "denied", "error"}:
            raise ValueError("invalid audit metadata")
        for value in (user_id, workspace_id, target):
            if value is not None and (
                not isinstance(value, str)
                or len(value) > 128
                or any(ord(character) < 32 for character in value)
                or "bos_" in value
                or "bow_" in value
            ):
                raise ValueError("invalid audit metadata")
        self._connection.execute(
            "INSERT INTO security_audit(created_at,action,user_id,workspace_id,target,outcome) "
            "VALUES(?,?,?,?,?,?)",
            (self._now(), action, user_id, workspace_id, target, outcome),
        )

    def audit(
        self,
        action: str,
        *,
        user_id: str | None = None,
        workspace_id: str | None = None,
        target: str | None = None,
        outcome: str = "allowed",
    ) -> None:
        with self._lock, self._connection:
            self._audit(
                action, user_id=user_id, workspace_id=workspace_id, target=target, outcome=outcome
            )

    def list_audit(self, workspace_id: str, limit: int = 100) -> list[dict[str, Any]]:
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("audit limit must be between 1 and 100")
        with self._lock:
            return [
                dict(row)
                for row in self._connection.execute(
                    "SELECT * FROM security_audit WHERE workspace_id=? ORDER BY id DESC LIMIT ?",
                    (workspace_id, limit),
                ).fetchall()
            ]

    def create_user(
        self, username: str, password: str, display_name: str | None = None
    ) -> dict[str, Any]:
        username = normalize_username(username)
        if display_name is not None and not isinstance(display_name, str):
            raise ValueError("display name must contain 1 to 80 printable characters")
        display_name = display_name.strip() if display_name is not None else username
        if not display_name or len(display_name) > 80 or any(ord(c) < 32 for c in display_name):
            raise ValueError("display name must contain 1 to 80 printable characters")
        encoded = _password_hash(password)
        user_id = f"USR-{uuid.uuid4().hex}"
        with self._lock, self._connection:
            self._connection.execute("BEGIN IMMEDIATE")
            if self._connection.execute(
                "SELECT 1 FROM users WHERE username=?", (username,)
            ).fetchone():
                raise ValueError("username already exists")
            self._connection.execute(
                "INSERT INTO users(id,username,display_name,password_hash) VALUES(?,?,?,?)",
                (user_id, username, display_name, encoded),
            )
            self._audit("user.created", user_id=user_id)
            return {
                "id": user_id,
                "username": username,
                "display_name": display_name,
                "active": True,
            }

    def get_user(self, username: str) -> dict[str, Any] | None:
        username = normalize_username(username)
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM users WHERE username=?", (username,)
            ).fetchone()
            return self._public_user(row) if row else None

    def get_user_by_id(self, user_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._connection.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
            return self._public_user(row) if row else None

    def create_workspace(self, workspace_id: str, name: str) -> dict[str, str]:
        validate_workspace_id(workspace_id)
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 100:
            raise ValueError("workspace name must contain 1 to 100 characters")
        name = name.strip()
        if any(ord(c) < 32 for c in name):
            raise ValueError("workspace name contains control characters")
        with self._lock, self._connection:
            self._connection.execute("BEGIN IMMEDIATE")
            if self._connection.execute(
                "SELECT 1 FROM workspaces WHERE id=?", (workspace_id,)
            ).fetchone():
                raise ValueError("workspace already exists")
            self._connection.execute(
                "INSERT INTO workspaces(id,name) VALUES(?,?)", (workspace_id, name)
            )
            self._audit("workspace.created", workspace_id=workspace_id)
        return {"id": workspace_id, "name": name}

    def get_workspace(self, workspace_id: str) -> dict[str, str] | None:
        validate_workspace_id(workspace_id)
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM workspaces WHERE id=?", (workspace_id,)
            ).fetchone()
            return dict(row) if row else None

    def _check_last_admin(self, user_id: str, workspace_id: str) -> None:
        role = self._connection.execute(
            "SELECT role FROM memberships WHERE user_id=? AND workspace_id=?",
            (user_id, workspace_id),
        ).fetchone()
        if role is None or role[0] != "admin":
            return
        other = self._connection.execute(
            "SELECT COUNT(*) FROM memberships m JOIN users u ON u.id=m.user_id "
            "WHERE m.workspace_id=? AND m.role='admin' AND m.user_id!=? AND u.active=1",
            (workspace_id, user_id),
        ).fetchone()[0]
        if other == 0:
            raise ValueError("cannot remove the last active workspace administrator")

    def set_membership(
        self, user_id: str, workspace_id: str, role: str, *, actor_id: str | None = None
    ) -> None:
        validate_workspace_id(workspace_id)
        if role not in PERMISSIONS:
            raise ValueError("invalid workspace role")
        with self._lock, self._connection:
            self._connection.execute("BEGIN IMMEDIATE")
            user = self._connection.execute(
                "SELECT active FROM users WHERE id=?", (user_id,)
            ).fetchone()
            if user is None or not user[0]:
                raise ValueError("active user not found")
            if not self._connection.execute(
                "SELECT 1 FROM workspaces WHERE id=?", (workspace_id,)
            ).fetchone():
                raise ValueError("workspace not found")
            if role != "admin":
                self._check_last_admin(user_id, workspace_id)
            self._connection.execute(
                "INSERT INTO memberships(user_id,workspace_id,role) VALUES(?,?,?) "
                "ON CONFLICT(user_id,workspace_id) DO UPDATE SET role=excluded.role",
                (user_id, workspace_id, role),
            )
            self._connection.execute(
                "INSERT INTO membership_authority(user_id,workspace_id,version) VALUES(?,?,1) "
                "ON CONFLICT(user_id,workspace_id) DO UPDATE SET version=version+1",
                (user_id, workspace_id),
            )
            self._connection.execute(
                "DELETE FROM service_tokens WHERE user_id=? AND workspace_id=?",
                (user_id, workspace_id),
            )
            self._audit(
                "membership.changed",
                user_id=actor_id,
                workspace_id=workspace_id,
                target=f"{user_id}:{role}",
            )

    def remove_membership(
        self, user_id: str, workspace_id: str, *, actor_id: str | None = None
    ) -> None:
        validate_workspace_id(workspace_id)
        with self._lock, self._connection:
            self._connection.execute("BEGIN IMMEDIATE")
            self._check_last_admin(user_id, workspace_id)
            self._connection.execute(
                "UPDATE membership_authority SET version=version+1 "
                "WHERE user_id=? AND workspace_id=?",
                (user_id, workspace_id),
            )
            self._connection.execute(
                "DELETE FROM memberships WHERE user_id=? AND workspace_id=?",
                (user_id, workspace_id),
            )
            self._connection.execute(
                "DELETE FROM service_tokens WHERE user_id=? AND workspace_id=?",
                (user_id, workspace_id),
            )
            self._audit(
                "membership.removed",
                user_id=actor_id,
                workspace_id=workspace_id,
                target=user_id,
            )

    def membership(self, user_id: str, workspace_id: str) -> str | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT m.role FROM memberships m JOIN users u ON u.id=m.user_id "
                "WHERE m.user_id=? AND m.workspace_id=? AND u.active=1",
                (user_id, workspace_id),
            ).fetchone()
            return str(row[0]) if row else None

    def authority_stamp(self, user_id: str, workspace_id: str, permission: str) -> dict[str, Any]:
        """Snapshot current authority; versions contain no authentication secret."""
        with self._lock:
            row = self._connection.execute(
                "SELECT u.active,u.authority_version,m.role,a.version "
                "FROM users u JOIN memberships m ON m.user_id=u.id "
                "JOIN membership_authority a "
                "ON a.user_id=m.user_id AND a.workspace_id=m.workspace_id "
                "WHERE u.id=? AND m.workspace_id=?",
                (user_id, workspace_id),
            ).fetchone()
            if row is None or not row["active"] or not allows(row["role"], permission):
                raise AuthorizationError()
            return {
                "schema_version": 1,
                "user_id": user_id,
                "workspace_id": workspace_id,
                "user_version": int(row["authority_version"]),
                "membership_version": int(row["version"]),
                "role": row["role"],
            }

    def assert_authority_stamp(
        self, stamp: dict[str, Any], workspace_id: str, permission: str
    ) -> None:
        if not isinstance(stamp, dict) or not isinstance(stamp.get("user_id"), str):
            raise AuthorizationError()
        current = self.authority_stamp(stamp["user_id"], workspace_id, permission)
        if (
            set(stamp) != set(current)
            or any(
                type(stamp.get(key)) is not int
                for key in ("schema_version", "user_version", "membership_version")
            )
            or stamp != current
        ):
            raise AuthorizationError()

    def assert_operation_actor(
        self, *, workspace_id: str, actor_id: str, session_token: str | None, permission: str
    ) -> dict[str, Any]:
        """Recheck the caller while an operation_guard owns the control transaction."""
        with self._lock:
            if not self._connection.in_transaction:
                raise RuntimeError("operation actor check requires the authority transaction")
            if not isinstance(session_token, str) or not _SESSION.fullmatch(session_token):
                raise AuthorizationError("session_invalid", 401)
            row = self._connection.execute(
                "SELECT user_id,expires_at,last_seen_at FROM sessions WHERE token_hash=?",
                (_token_hash(session_token),),
            ).fetchone()
            now = self._now()
            if (
                row is None
                or row["user_id"] != actor_id
                or row["expires_at"] <= now
                or row["last_seen_at"] <= now - SESSION_IDLE_SECONDS
            ):
                raise AuthorizationError("session_invalid", 401)
            return self.authority_stamp(actor_id, workspace_id, permission)

    @contextmanager
    def operation_guard(
        self, *, workspace_id: str, actor_id: str, session_token: str | None, permission: str
    ) -> Iterator[dict[str, Any]]:
        """Serialize a short local operation against identity revocation.

        Global lock order is identity -> workspace. Never await, call a network
        service or use other identity transaction methods while holding this guard.
        Workspace commits are atomic on their own; this is not a cross-DB commit.
        """
        with self._lock:
            if self._connection.in_transaction:
                raise RuntimeError("operation authority transactions cannot be nested")
            with self._connection:
                self._connection.execute("BEGIN IMMEDIATE")
                yield self.assert_operation_actor(
                    workspace_id=workspace_id,
                    actor_id=actor_id,
                    session_token=session_token,
                    permission=permission,
                )

    def list_members(self, workspace_id: str) -> list[dict[str, Any]]:
        with self._lock:
            return [
                {**self._public_user(row), "role": row["role"]}
                for row in self._connection.execute(
                    "SELECT u.*,m.role FROM memberships m JOIN users u ON u.id=m.user_id "
                    "WHERE workspace_id=? ORDER BY username",
                    (workspace_id,),
                ).fetchall()
            ]

    def list_workspaces(self, user_id: str) -> list[dict[str, str]]:
        with self._lock:
            return [
                dict(row)
                for row in self._connection.execute(
                    "SELECT w.id,w.name,m.role FROM workspaces w "
                    "JOIN memberships m ON m.workspace_id=w.id JOIN users u ON u.id=m.user_id "
                    "WHERE m.user_id=? AND u.active=1 ORDER BY w.name,w.id",
                    (user_id,),
                ).fetchall()
            ]

    def _reserve_login(self, username: str, peer: str) -> None:
        account_key = "account:" + hashlib.sha256(username.encode("utf-8")).hexdigest()
        peer_key = "peer:" + hashlib.sha256(peer.encode("utf-8")).hexdigest()
        with self._lock, self._connection:
            self._connection.execute("BEGIN IMMEDIATE")
            now = self._now()
            self._connection.execute("DELETE FROM login_windows WHERE started_at<=?", (now - 300,))
            for key, limit in ((account_key, 10), (peer_key, 60)):
                row = self._connection.execute(
                    "SELECT attempts FROM login_windows WHERE key=?", (key,)
                ).fetchone()
                if row is not None and row[0] >= limit:
                    raise RateLimitError("too many login attempts; try again later")
            for key in (account_key, peer_key):
                self._connection.execute(
                    "INSERT INTO login_windows(key,started_at,attempts) VALUES(?,?,1) "
                    "ON CONFLICT(key) DO UPDATE SET attempts=attempts+1",
                    (key, now),
                )

    def login(self, username: str, password: str, peer: str = "local") -> SessionGrant:
        try:
            normalized = normalize_username(username)
        except ValueError:
            normalized = "invalid:" + hashlib.sha256(str(username)[:1024].encode()).hexdigest()
        self._reserve_login(normalized, str(peer)[:200])
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM users WHERE username=?", (normalized,)
            ).fetchone()
            saved_hash = row["password_hash"] if row is not None else self._dummy_hash
        valid = _check_password(password, saved_hash)
        if row is None or not row["active"] or not valid:
            self.audit(
                "auth.failed", user_id=row["id"] if row is not None else None, outcome="denied"
            )
            raise AuthenticationError("invalid username or password")
        token = "bos_" + secrets.token_urlsafe(32)
        csrf = secrets.token_urlsafe(32)
        with self._lock, self._connection:
            self._connection.execute("BEGIN IMMEDIATE")
            current = self._connection.execute(
                "SELECT * FROM users WHERE id=?", (row["id"],)
            ).fetchone()
            if current is None or not current["active"] or current["password_hash"] != saved_hash:
                raise AuthenticationError("invalid username or password")
            now = self._now()
            self._connection.execute(
                "DELETE FROM sessions WHERE expires_at<=? OR last_seen_at<=?",
                (now, now - SESSION_IDLE_SECONDS),
            )
            self._connection.execute(
                "INSERT INTO sessions(token_hash,user_id,csrf_token,"
                "created_at,expires_at,last_seen_at) "
                "VALUES(?,?,?,?,?,?)",
                (_token_hash(token), row["id"], csrf, now, now + SESSION_TTL_SECONDS, now),
            )
            self._connection.execute(
                "DELETE FROM login_windows WHERE key=?",
                ("account:" + hashlib.sha256(normalized.encode()).hexdigest(),),
            )
            self._audit("auth.login", user_id=row["id"])
            return SessionGrant(token, csrf, self._public_user(current), now + SESSION_TTL_SECONDS)

    def authenticate_session(self, token: str) -> SessionGrant | None:
        if not isinstance(token, str) or not _SESSION.fullmatch(token):
            return None
        with self._lock, self._connection:
            self._connection.execute("BEGIN IMMEDIATE")
            now = self._now()
            row = self._connection.execute(
                "SELECT u.*,s.csrf_token,s.expires_at,s.last_seen_at FROM sessions s "
                "JOIN users u ON u.id=s.user_id WHERE s.token_hash=?",
                (_token_hash(token),),
            ).fetchone()
            if row is None:
                return None
            if (
                not row["active"]
                or row["expires_at"] <= now
                or row["last_seen_at"] <= now - SESSION_IDLE_SECONDS
            ):
                self._connection.execute(
                    "DELETE FROM sessions WHERE token_hash=?", (_token_hash(token),)
                )
                return None
            self._connection.execute(
                "UPDATE sessions SET last_seen_at=? WHERE token_hash=?", (now, _token_hash(token))
            )
            return SessionGrant(token, row["csrf_token"], self._public_user(row), row["expires_at"])

    def logout(self, token: str) -> None:
        if not isinstance(token, str) or not _SESSION.fullmatch(token):
            return
        with self._lock, self._connection:
            self._connection.execute("BEGIN IMMEDIATE")
            row = self._connection.execute(
                "SELECT user_id FROM sessions WHERE token_hash=?", (_token_hash(token),)
            ).fetchone()
            self._connection.execute(
                "DELETE FROM sessions WHERE token_hash=?", (_token_hash(token),)
            )
            if row:
                self._audit("auth.logout", user_id=row[0])

    def set_password(self, username: str, password: str) -> None:
        username = normalize_username(username)
        encoded = _password_hash(password)
        with self._lock, self._connection:
            self._connection.execute("BEGIN IMMEDIATE")
            row = self._connection.execute(
                "SELECT id FROM users WHERE username=?", (username,)
            ).fetchone()
            if row is None:
                raise ValueError("user not found")
            self._connection.execute(
                "UPDATE users SET password_hash=?,authority_version=authority_version+1 WHERE id=?",
                (encoded, row[0]),
            )
            self._connection.execute("DELETE FROM sessions WHERE user_id=?", (row[0],))
            self._connection.execute("DELETE FROM service_tokens WHERE user_id=?", (row[0],))
            self._audit("user.password_changed", user_id=row[0])

    def set_user_active(self, user_id: str, active: bool) -> None:
        if type(active) is not bool:
            raise ValueError("active must be a boolean")
        with self._lock, self._connection:
            self._connection.execute("BEGIN IMMEDIATE")
            row = self._connection.execute(
                "SELECT active FROM users WHERE id=?", (user_id,)
            ).fetchone()
            if row is None:
                raise ValueError("user not found")
            if not active and row[0]:
                for membership in self._connection.execute(
                    "SELECT workspace_id FROM memberships WHERE user_id=? AND role='admin'",
                    (user_id,),
                ).fetchall():
                    self._check_last_admin(user_id, membership[0])
            self._connection.execute(
                "UPDATE users SET active=?,authority_version=authority_version+1 WHERE id=?",
                (int(active), user_id),
            )
            if not active:
                self._connection.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
                self._connection.execute("DELETE FROM service_tokens WHERE user_id=?", (user_id,))
            self._audit("user.enabled" if active else "user.disabled", user_id=user_id)

    @staticmethod
    def _assert_service_context(context: WorkspaceContext, workspace_id: str) -> None:
        if (
            context.id != workspace_id
            or context.store.db_path == ":memory:"
            or Path(context.store.db_path).expanduser().resolve() != context.database_path.resolve()
            or not isinstance(context.data_binding, str)
        ):
            raise AuthorizationError("invalid_service_credentials", 401)

    @staticmethod
    def _public_service(record: dict[str, Any]) -> dict[str, str]:
        return {"workspace_id": record["workspace_id"], "user_id": record["user_id"]}

    @staticmethod
    def _service_binding(record: dict[str, Any]) -> dict[str, Any]:
        return {
            "workspace_id": record["workspace_id"],
            "data_binding": record["data_binding"],
            "subject_id": record["user_id"],
            "run_id": record["run_id"],
            "worker_id": record["worker_id"],
            "attempt_count": record["attempt_count"],
            "lease_token_hash": record["lease_token_hash"],
        }

    def _service_record(self, token: str) -> dict[str, Any] | None:
        if not isinstance(token, str) or not _SERVICE.fullmatch(token):
            return None
        row = self._connection.execute(
            "SELECT s.*,m.role,u.active FROM service_tokens s "
            "JOIN memberships m ON m.workspace_id=s.workspace_id AND m.user_id=s.user_id "
            "JOIN users u ON u.id=s.user_id WHERE s.token_hash=?",
            (_token_hash(token),),
        ).fetchone()
        now = self._now() if row is not None else 0.0
        if (
            row is None
            or not row["active"]
            or not math.isfinite(now)
            or type(row["expires_at"]) not in (float, int)
            or not math.isfinite(row["expires_at"])
            or row["expires_at"] <= now
            or not allows(row["role"], "agent.submit")
            or any(
                not isinstance(row[key], str) or not row[key]
                for key in ("workspace_id", "user_id", "data_binding", "run_id", "worker_id")
            )
            or type(row["attempt_count"]) is not int
            or row["attempt_count"] <= 0
            or not isinstance(row["lease_token_hash"], str)
            or re.fullmatch(r"[0-9a-f]{64}", row["lease_token_hash"]) is None
        ):
            return None
        return dict(row)

    def issue_service_token(
        self,
        workspace_id: str,
        subject_id: str,
        ttl_seconds: float = 300,
        *,
        context: WorkspaceContext,
        run: dict[str, Any],
    ) -> str:
        """Issue read authority for exactly one currently owned, uncancelled attempt."""
        if (
            isinstance(ttl_seconds, bool)
            or not isinstance(ttl_seconds, (int, float))
            or not math.isfinite(ttl_seconds)
            or not 0 < ttl_seconds <= 3600
        ):
            raise ValueError("service capability TTL must be positive and at most one hour")
        self._assert_service_context(context, workspace_id)
        if (
            not isinstance(run, dict)
            or run.get("workspace_id") != workspace_id
            or run.get("submitted_by") != subject_id
            or not isinstance(run.get("lease_token"), str)
            or re.fullmatch(r"[0-9a-f]{32}", run["lease_token"]) is None
        ):
            raise AuthorizationError("invalid_service_credentials", 401)
        binding = {
            "workspace_id": workspace_id,
            "data_binding": context.data_binding,
            "subject_id": subject_id,
            "run_id": run.get("id"),
            "worker_id": run.get("worker_id"),
            "attempt_count": run.get("attempt_count"),
            "lease_token_hash": _token_hash(run["lease_token"]),
        }
        token = "bow_" + secrets.token_urlsafe(32)
        try:
            with self._lock:
                if self._connection.in_transaction:
                    raise RuntimeError("service authority transactions cannot be nested")
                with self._connection:
                    self._connection.execute("BEGIN IMMEDIATE")
                    if not allows(self.membership(subject_id, workspace_id), "agent.submit"):
                        raise AuthenticationError(
                            "subject is not authorized for workspace execution"
                        )
                    with context.store.agent_read_guard(**binding):
                        now = self._now()
                        self._connection.execute(
                            "DELETE FROM service_tokens WHERE expires_at<=?", (now,)
                        )
                        self._connection.execute(
                            "INSERT INTO service_tokens(token_hash,workspace_id,user_id,expires_at,"
                            "run_id,worker_id,attempt_count,lease_token_hash,data_binding) "
                            "VALUES(?,?,?,?,?,?,?,?,?)",
                            (
                                _token_hash(token),
                                workspace_id,
                                subject_id,
                                now + ttl_seconds,
                                binding["run_id"],
                                binding["worker_id"],
                                binding["attempt_count"],
                                binding["lease_token_hash"],
                                context.data_binding,
                            ),
                        )
        except sqlite3.Error:
            raise AuthorizationError("service_authority_unavailable", 503) from None
        return token

    def identify_service_token(self, token: str) -> dict[str, str] | None:
        """Return an identity-checked scope for routing, never read authorization.

        A caller must subsequently enter service_read_guard with the trusted
        workspace. This lookup deliberately cannot establish queue ownership.
        """
        try:
            with self._lock:
                record = self._service_record(token)
                return self._public_service(record) if record is not None else None
        except sqlite3.Error:
            raise AuthorizationError("service_authority_unavailable", 503) from None

    @contextmanager
    def service_read_guard(
        self, token: str, *, context: WorkspaceContext
    ) -> Iterator[dict[str, str]]:
        """Materialize one synchronous local read under identity -> workspace locks.

        Resolve the trusted context before entering this guard. No await, network
        operation, registry call, or mutation belongs in its scope. Authorization
        is serialized against committed cancellation/revocation and is checked
        again after reading to reject results whose lease/TTL expired meanwhile.
        This does not retract bytes that an earlier authorized response already sent.
        """
        try:
            with self._lock:
                if self._connection.in_transaction:
                    raise RuntimeError("service authority transactions cannot be nested")
                with self._connection:
                    self._connection.execute("BEGIN IMMEDIATE")
                    record = self._service_record(token)
                    if record is None:
                        raise AuthorizationError("invalid_service_credentials", 401)
                    self._assert_service_context(context, record["workspace_id"])
                    if context.data_binding != record["data_binding"]:
                        raise AuthorizationError("invalid_service_credentials", 401)
                    with context.store.agent_read_guard(**self._service_binding(record)):
                        # Waiting for the workspace lock can consume the token's
                        # remaining TTL even though identity revocation is locked.
                        if self._service_record(token) != record:
                            raise AuthorizationError("invalid_service_credentials", 401)
                        try:
                            yield self._public_service(record)
                        finally:
                            # Error responses can also reveal a business read
                            # outcome, so they must pass the same exit checks.
                            if not self._connection.in_transaction:
                                raise AuthorizationError("service_authority_unavailable", 503)
                            if self._service_record(token) != record:
                                raise AuthorizationError("invalid_service_credentials", 401)
        except sqlite3.Error:
            raise AuthorizationError("service_authority_unavailable", 503) from None

    def authenticate_service_token(
        self, token: str, *, context: WorkspaceContext
    ) -> dict[str, str] | None:
        """Check full current lease authority; callers reading data need the guard."""
        try:
            with self.service_read_guard(token, context=context) as grant:
                return grant
        except AuthorizationError as exc:
            if exc.status_code != 401:
                raise
            return None

    def revoke_service_token(self, token: str) -> None:
        if not isinstance(token, str) or not _SERVICE.fullmatch(token):
            return
        with self._lock, self._connection:
            self._connection.execute(
                "DELETE FROM service_tokens WHERE token_hash=?", (_token_hash(token),)
            )
