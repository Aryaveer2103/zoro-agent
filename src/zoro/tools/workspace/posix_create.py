"""D127 L1b: exclusive create on POSIX, the twin of windows_create.py.

O_CREAT|O_EXCL|O_NOFOLLOW from the authorised parent descriptor (an existing name of any kind,
including a dangling symlink, is EEXIST; nothing is followed), bounded cancellable writes, fsync
of the file and of its directory. On failure the new name is unlinked only while it is still
the object this call created (same st_dev/st_ino).
"""

import os
import stat
import sys
import threading

from zoro.tools.base import ToolError
from zoro.tools.workspace import posix
from zoro.tools.workspace.contracts import CHUNK_BYTES, WorkspaceCreateResult

if sys.platform != "win32":
    _NEW = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
else:  # Never selected on Windows (backend.py); kept importable for the Windows type check.
    _NEW = 0


def check_api() -> None:
    """The write grant's readiness: renameat2 (no-clobber move, exchange-replace) must exist."""
    try:
        posix.libc_renameat2()
    except (AttributeError, OSError) as exc:
        raise ToolError("workspace_unavailable", "renameat2 is unavailable") from exc


def new_file(parent: posix.Handle, leaf: str, mode: int = 0o666) -> posix.Handle:
    try:
        return posix.Handle(os.open(leaf, _NEW, mode, dir_fd=parent.raw))
    except OSError as exc:
        raise posix.os_error(exc) from None


def _write_chunk(fd: int, data: bytes) -> int:
    if not 0 < len(data) <= CHUNK_BYTES:
        raise ValueError("Invalid internal write chunk")
    try:
        return os.write(fd, data)
    except OSError as exc:
        raise posix.os_error(exc) from None


def sync(handle: posix.Handle) -> None:
    try:
        os.fsync(handle.raw)
    except OSError as exc:
        raise posix.os_error(exc) from None


def write_all(handle: posix.Handle, payload: bytes, cancel: threading.Event) -> None:
    offset = 0
    while offset < len(payload):
        chunk = payload[offset : offset + CHUNK_BYTES]
        position = 0
        while position < len(chunk):
            posix.check_cancel(cancel)
            count = _write_chunk(handle.raw, chunk[position:])
            posix.check_cancel(cancel)
            if not 0 < count <= len(chunk) - position:
                raise ToolError("workspace_limit", "Workspace write made invalid progress")
            position += count
        offset += position


def unlink_if_same(parent: posix.Handle, leaf: str, identity: tuple[int, int]) -> None:
    """Remove `leaf` only if it is still the object with `identity`; a stranger stays."""
    try:
        info = os.stat(leaf, dir_fd=parent.raw, follow_symlinks=False)
    except FileNotFoundError:
        return
    except OSError as exc:
        raise posix.os_error(exc) from None
    if (info.st_dev, info.st_ino) != identity:
        raise ToolError("workspace_cleanup_failed", "Workspace name was replaced; left in place")
    try:
        os.unlink(leaf, dir_fd=parent.raw)
    except OSError as exc:
        raise posix.os_error(exc) from None


def _delete(parent: posix.Handle, leaf: str, identity: tuple[int, int]) -> None:
    """Remove the object this call created (the twin of windows_create._delete)."""
    unlink_if_same(parent, leaf, identity)


def create(
    root: posix.Root,
    path: str,
    payload: bytes,
    receipt: WorkspaceCreateResult,
    cancel: threading.Event,
) -> WorkspaceCreateResult:
    parent_path, _, leaf = path.rpartition("/")
    parent, canonical, _ = posix._open(root, parent_path or ".", True, cancel)
    handle: posix.Handle | None = None
    identity: tuple[int, int] | None = None
    completed = cleanup_failed = False
    try:
        if canonical != (parent_path or "."):
            raise ToolError(
                "workspace_path_blocked", "Workspace parent redirects the approved path"
            )
        posix._path(leaf, allow_root=False)
        posix.check_cancel(cancel)
        handle = new_file(parent, leaf)
        info = os.fstat(handle.raw)
        identity = (info.st_dev, info.st_ino)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_dev != root.identity[0]
            or posix.mount_id(handle.raw) != root.identity[2]
            or info.st_nlink != 1
            or info.st_size
        ):
            raise ToolError(
                "workspace_path_blocked", "Created workspace object failed authorisation"
            )
        write_all(handle, payload, cancel)
        posix.check_cancel(cancel)
        sync(handle)
        posix.check_cancel(cancel)
        if os.fstat(handle.raw).st_size != len(payload):
            raise ToolError("workspace_limit", "Created workspace size differs from prepared bytes")
        sync(parent)  # The directory entry is durable too.
        posix.check_cancel(cancel)
        completed = True
        return receipt
    finally:
        if handle is not None:
            try:
                handle.close()
            except ToolError:
                cleanup_failed = True
            if not completed and identity is not None:
                try:
                    _delete(parent, leaf, identity)
                    sync(parent)
                except ToolError:
                    cleanup_failed = True
        try:
            parent.close()
        except ToolError:
            cleanup_failed = True
        if cleanup_failed:
            raise ToolError(
                "workspace_cleanup_failed", f"Workspace cleanup failed for {path}; effect uncertain"
            )
