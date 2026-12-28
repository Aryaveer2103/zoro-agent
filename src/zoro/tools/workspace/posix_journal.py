"""D127 L1b: the undo journal on POSIX. Only the two Win32-specific parts of Journal differ.

- locked(): the data directory must lie outside the grant (by spelling and by st_dev/st_ino of
  every existing ancestor), no existing ancestor may be a symbolic link, it must be on a local
  filesystem (posix.admit_root), and one session at a time holds it: a nonblocking exclusive
  flock on the journal directory's own descriptor replaces the Windows named mutex.
- _delete_file(): by name from the admitted directory descriptor, after the same checks
  (ordinary file, single link, same device, expected size) and only if it is still that object.
Everything else, including the record format, retention and fsync barriers, is Journal's.
"""

import errno
import os
import stat
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, cast

from zoro.tools.base import ToolError
from zoro.tools.workspace import posix, posix_create, posix_io
from zoro.tools.workspace.journal import Journal


def _lock(fd: int) -> None:
    """Nonblocking exclusive flock; released when the descriptor closes."""
    if sys.platform == "win32":
        raise OSError(errno.ENOSYS, "flock")
    import fcntl

    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


class PosixJournal(Journal):
    _io: Any = posix_io

    def _refuse_inside_grant(self, directory: Path) -> None:
        root = self.root
        text = str(directory)
        for base in {root.path.rstrip("/"), root.final.rstrip("/")}:
            if text == base or text.startswith(base + "/"):
                raise ToolError(
                    "workspace_path_blocked", "Undo data directory must be outside the grant"
                )
        for ancestor in (directory, *directory.parents):
            try:
                info = os.lstat(ancestor)
            except FileNotFoundError:
                continue
            except OSError as exc:
                raise posix.os_error(exc) from None
            if stat.S_ISLNK(info.st_mode):
                raise ToolError("workspace_path_blocked", "Undo data ancestor is a symbolic link")
            if (info.st_dev, info.st_ino) == root.identity[:2]:
                raise ToolError("workspace_path_blocked", "Undo data must be outside the grant")

    @contextmanager
    def locked(self) -> Iterator["PosixJournal"]:
        directory = self.directory.absolute()
        self._refuse_inside_grant(directory)
        directory.mkdir(parents=True, exist_ok=True)
        admitted = posix.admit_root(directory)
        self.data_root = cast(Any, admitted)  # Journal annotates the Windows root type.
        self._index, self._touched, self._pending_sizes = None, {}, {}
        try:
            try:
                _lock(admitted.handle.raw)
            except OSError as exc:
                if exc.errno in (errno.EWOULDBLOCK, errno.EAGAIN):
                    raise ToolError(
                        "workspace_limit", "Another undo journal operation is active"
                    ) from None
                raise posix.os_error(exc) from None
            failed = True
            try:
                yield self
                failed = False
            finally:
                try:
                    self._close_streams()
                finally:
                    if not failed:
                        self._settle()
        finally:
            try:
                self._close_streams()
            finally:
                self._streams.clear()
                self._index, self._touched = None, {}
                self.data_root = None
                admitted.handle.close()  # Closing the descriptor releases the flock.

    def _delete_file(self, path: Path, size: int | None) -> None:
        data_root = cast(posix.Root | None, self.data_root)
        if data_root is None:
            raise ToolError("workspace_unavailable", "Undo journal is not locked")
        name = path.name
        if path.parent.absolute() != self.directory.absolute() or "/" in name:
            raise ToolError("workspace_path_blocked", "Undo journal file failed path checks")
        try:
            info = os.stat(name, dir_fd=data_root.handle.raw, follow_symlinks=False)
        except OSError as exc:
            raise posix.os_error(exc) from None
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_dev != data_root.identity[0]
        ):
            raise ToolError("workspace_path_blocked", "Undo journal file failed path checks")
        if size is not None and info.st_size != size:
            raise ToolError("workspace_unavailable", "Undo journal index disagrees; kept")
        posix_create.unlink_if_same(data_root.handle, name, (info.st_dev, info.st_ino))
