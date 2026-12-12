"""Advisory same-host exclusion between supported runtimes and offline recovery.

Every file-backed IdentityStore holds a shared lease until close. Backup takes an
exclusive lease. The lock must never be removed/replaced while a deployment is
running. Direct SQLite tools and older binaries do not participate in this
protocol, so operators must stop them separately before taking a backup.
"""

from __future__ import annotations

import errno
import os
import stat
import weakref
from pathlib import Path
from typing import Self

try:
    import fcntl
except ImportError:  # pragma: no cover - the release profile requires Linux
    fcntl = None  # type: ignore[assignment]

LOCK_NAME = ".browserops-maintenance.lock"
INCOMPLETE_NAME = ".browserops-restore-incomplete"


class MaintenanceError(OSError):
    """A stable code with no filesystem paths or raw operating-system detail."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def absolute_path(path: str | Path) -> Path:
    """Normalize lexical dot segments without resolving symbolic links."""
    return Path(os.path.abspath(Path(path).expanduser()))


def open_directory(path: Path, *, create: bool = False) -> int:
    """Open every component without following links, optionally creating it."""
    path = absolute_path(path)
    descriptor = os.open(path.anchor, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        for part in path.parts[1:]:
            if create:
                try:
                    os.mkdir(part, mode=0o700, dir_fd=descriptor)
                except FileExistsError:
                    pass
            next_descriptor = os.open(
                part,
                os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
                dir_fd=descriptor,
            )
            os.close(descriptor)
            descriptor = next_descriptor
        return descriptor
    except BaseException:
        os.close(descriptor)
        raise


class MaintenanceLease:
    """A nonblocking process-held flock; separate readers may coexist."""

    def __init__(
        self, data_dir: str | Path, *, exclusive: bool = False, create: bool = True
    ) -> None:
        if fcntl is None:
            raise MaintenanceError("maintenance_unavailable")
        self.data_dir = absolute_path(data_dir)
        directory = -1
        descriptor = -1
        try:
            directory = open_directory(self.data_dir, create=create)
            descriptor = os.open(
                LOCK_NAME,
                os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
                0o600,
                dir_fd=directory,
            )
            info = os.fstat(descriptor)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or info.st_uid != os.geteuid()
                or info.st_mode & 0o077
            ):
                raise MaintenanceError("maintenance_lock_invalid")
            try:
                fcntl.flock(
                    descriptor,
                    (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB,
                )
            except BlockingIOError as exc:
                raise MaintenanceError("maintenance_busy") from exc
            # Detect replacement while opening/acquiring. Host administrators
            # can still bypass advisory locking; this is not a hostile-host claim.
            current = os.stat(LOCK_NAME, dir_fd=directory, follow_symlinks=False)
            root = os.stat(self.data_dir, follow_symlinks=False)
            opened_root = os.fstat(directory)
            if (current.st_dev, current.st_ino) != (info.st_dev, info.st_ino) or (
                root.st_dev,
                root.st_ino,
            ) != (opened_root.st_dev, opened_root.st_ino):
                raise MaintenanceError("maintenance_lock_invalid")
            try:
                os.stat(INCOMPLETE_NAME, dir_fd=directory, follow_symlinks=False)
            except FileNotFoundError:
                pass
            else:
                raise MaintenanceError("maintenance_incomplete_restore")
            self._finalizer = weakref.finalize(self, os.close, descriptor)
            descriptor = -1
        except MaintenanceError:
            raise
        except OSError as exc:
            code = (
                "maintenance_lock_invalid"
                if exc.errno in {errno.ELOOP, errno.ENOTDIR}
                else "maintenance_unavailable"
            )
            raise MaintenanceError(code) from exc
        finally:
            if descriptor >= 0:
                os.close(descriptor)
            if directory >= 0:
                os.close(directory)

    def close(self) -> None:
        finalizer = getattr(self, "_finalizer", None)
        if finalizer is not None:
            finalizer()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()
