"""Trusted workspace catalog and isolated SQLite / artifact directories."""

from __future__ import annotations

import shutil
import sqlite3
import uuid
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from threading import RLock

from .identity import IdentityStore, validate_workspace_id
from .security import SecurityConfig
from .store import DemoStore


@dataclass(frozen=True)
class WorkspaceContext:
    id: str
    name: str
    store: DemoStore
    artifact_root: Path
    database_path: Path
    data_binding: str


def _read_binding(database_path: Path, *, required: bool = True) -> tuple[str, str] | None:
    """Read metadata before DemoStore is allowed to initialize or migrate a DB."""
    try:
        with closing(sqlite3.connect(database_path.as_uri() + "?mode=ro", uri=True)) as db:
            exists = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='workspace_binding'"
            ).fetchone()
            if exists is None:
                if required:
                    raise ValueError("workspace database has no trusted binding")
                return None
            rows = db.execute(
                "SELECT singleton,workspace_id,data_binding FROM workspace_binding LIMIT 2"
            ).fetchall()
            if len(rows) != 1 or rows[0][0] != 1:
                raise ValueError("workspace database binding is invalid")
            workspace_id, data_binding = rows[0][1:]
            validate_workspace_id(workspace_id)
            if not isinstance(data_binding, str) or str(uuid.UUID(data_binding)) != data_binding:
                raise ValueError("workspace database binding is invalid")
            return workspace_id, data_binding
    except sqlite3.DatabaseError as exc:
        raise ValueError("workspace database binding is invalid") from exc


class WorkspaceRegistry:
    def __init__(self, config: SecurityConfig, identity: IdentityStore) -> None:
        if config.mode == "secure" and identity.path != str(config.identity_path):
            raise ValueError("workspace registry requires the configured identity database")
        self.config = config
        self.identity = identity
        self.root = config.data_dir / "workspaces"
        if self.root.is_symlink():
            raise ValueError("workspace root must not be a symbolic link")
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._lock = RLock()
        self._contexts: dict[str, WorkspaceContext] = {}

    def _paths(self, workspace_id: str) -> tuple[Path, Path, Path]:
        validate_workspace_id(workspace_id)
        workspace_root = self.root / workspace_id
        database_path = workspace_root / "data.sqlite3"
        artifact_root = workspace_root / "artifacts"
        if self.root.is_symlink() or self.root.resolve() != self.root:
            raise ValueError("workspace root has changed")
        for path in (workspace_root, database_path, artifact_root):
            if path.is_symlink() or not path.resolve().is_relative_to(self.root):
                raise ValueError("workspace path must remain in its trusted directory")
        return workspace_root, database_path, artifact_root

    def get(self, workspace_id: str) -> WorkspaceContext:
        """Open only cataloged, provisioned data with matching persisted metadata."""
        with self._lock:
            workspace = self.identity.get_workspace(workspace_id)
            if workspace is None:
                raise ValueError("workspace not found")
            _, database_path, artifact_root = self._paths(workspace_id)
            if not database_path.is_file() or not artifact_root.is_dir():
                raise ValueError("workspace has not been provisioned")
            binding = _read_binding(database_path)
            if binding is None or binding[0] != workspace_id:
                raise ValueError("workspace database belongs to a different workspace")
            cached = self._contexts.get(workspace_id)
            if cached is not None:
                if cached.data_binding != binding[1]:
                    raise ValueError("workspace database binding changed after opening")
                return cached
            context = WorkspaceContext(
                id=workspace_id,
                name=workspace["name"],
                store=DemoStore(database_path),
                artifact_root=artifact_root,
                database_path=database_path,
                data_binding=binding[1],
            )
            self._contexts[workspace_id] = context
            return context

    def provision(
        self, workspace_id: str, name: str, *, import_database: Path | None = None
    ) -> WorkspaceContext:
        """Provision a fresh directory; a legacy DB import is a copy, never a move."""
        validate_workspace_id(workspace_id)
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 100:
            raise ValueError("workspace name must contain 1 to 100 characters")
        if any(ord(character) < 32 for character in name):
            raise ValueError("workspace name contains control characters")
        with self._lock:
            if self.identity.get_workspace(workspace_id) is not None:
                raise ValueError("workspace already exists")
            workspace_root, database_path, artifact_root = self._paths(workspace_id)
            if workspace_root.exists():
                raise ValueError("workspace directory already exists")
            source_path = import_database.expanduser().resolve() if import_database else None
            if source_path is not None:
                if not source_path.is_file():
                    raise ValueError("import database must be an existing SQLite file")
                source_binding = _read_binding(source_path, required=False)
                if source_binding is not None and source_binding[0] != workspace_id:
                    raise ValueError("import database belongs to a different workspace")
            # mkdir is exclusive across processes. Never clean up a pre-existing directory.
            workspace_root.mkdir(mode=0o700)
            store: DemoStore | None = None
            try:
                artifact_root.mkdir(mode=0o700)
                if source_path is not None:
                    with (
                        closing(
                            sqlite3.connect(source_path.as_uri() + "?mode=ro", uri=True)
                        ) as source,
                        closing(sqlite3.connect(database_path)) as destination,
                    ):
                        source.backup(destination)
                # Every new database instance gets a new binding, including an imported
                # copy of the same logical workspace. A stale copy cannot impersonate it.
                data_binding = str(uuid.uuid4())
                with closing(sqlite3.connect(database_path)) as database, database:
                    database.execute("BEGIN IMMEDIATE")
                    database.execute(
                        "CREATE TABLE IF NOT EXISTS workspace_binding ("
                        "singleton INTEGER PRIMARY KEY CHECK(singleton=1),"
                        "workspace_id TEXT NOT NULL, data_binding TEXT NOT NULL)"
                    )
                    database.execute("DELETE FROM workspace_binding")
                    database.execute(
                        "INSERT INTO workspace_binding(singleton,workspace_id,data_binding) "
                        "VALUES(1,?,?)",
                        (workspace_id, data_binding),
                    )
                database_path.chmod(0o600)
                store = DemoStore(database_path)
                workspace = self.identity.create_workspace(workspace_id, name)
                context = WorkspaceContext(
                    id=workspace_id,
                    name=workspace["name"],
                    store=store,
                    artifact_root=artifact_root,
                    database_path=database_path,
                    data_binding=data_binding,
                )
                self._contexts[workspace_id] = context
                return context
            except BaseException:
                if store is not None:
                    store.close()
                shutil.rmtree(workspace_root)
                raise

    def close(self) -> None:
        with self._lock:
            for context in self._contexts.values():
                context.store.close()
            self._contexts.clear()
