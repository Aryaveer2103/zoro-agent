"""D127 L1b: worker-only mutation primitives on POSIX, the twin of mutation_io.py.

Same functions, fingerprints and refusals. Identity is (st_dev, st_ino); "mtime" is st_mtime_ns;
a directory's size is reported as 0 (as on NTFS) because Linux directory sizes change with their
entries. Every operation goes through authorised directory descriptors:
- edit: stage `.zoro-edit-<hex>` (O_EXCL) beside the file, write, fsync, re-verify the content,
  then renameat2(RENAME_EXCHANGE) and check that the object swapped out is exactly the one that
  was verified (else swap back and refuse); fsync the directory; the old object is unlinked;
- move: renameat2(RENAME_NOREPLACE); a filesystem without it falls back to link()+unlink() for
  files only (equally no-clobber), and refuses for folders;
- undo restores parent directory mtimes with futimens on the authorised descriptor.
Same-owner races remain outside the threat model, as on Windows. No cross-filesystem fallback.
"""

import errno
import hashlib
import os
import stat
import sys
import threading
from typing import Any
from uuid import uuid4

from zoro.tools.base import ToolError
from zoro.tools.workspace import posix, posix_create
from zoro.tools.workspace.contracts import MAX_FILE_BYTES, create_path
from zoro.tools.workspace.mutation_contracts import MAX_TREE_ENTRIES

type Fingerprint = dict[str, Any]


def authorised(
    root: posix.Root, path: str, directory: bool, cancel: threading.Event
) -> tuple[posix.Handle, str, os.stat_result]:
    path = "." if path == "." and directory else create_path(path)
    handle, canonical, info = posix._open(root, path, directory, cancel)
    if canonical != path:
        handle.close()
        raise ToolError("workspace_path_blocked", "Workspace path redirects the approved path")
    return handle, canonical, info


def fingerprint(info: os.stat_result) -> Fingerprint:
    return {
        "size": posix._size(info),
        "mtime": info.st_mtime_ns,
        "id": list(posix._identity(info)),
        "directory": stat.S_ISDIR(info.st_mode),
    }


def content_fingerprint(data: bytes) -> Fingerprint:
    return {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def _read_all(handle: posix.Handle, cancel: threading.Event) -> bytes:
    data = bytearray()
    while True:
        posix.check_cancel(cancel)
        chunk = posix.read_chunk(handle)
        if not chunk:
            return bytes(data)
        data.extend(chunk)
        if len(data) > MAX_FILE_BYTES:
            raise ToolError("workspace_limit", "Edit file exceeds 1 MiB")


def read_file(root: posix.Root, path: str, cancel: threading.Event) -> tuple[bytes, int]:
    handle, _, info = authorised(root, path, False, cancel)
    try:
        if info.st_size > MAX_FILE_BYTES:
            raise ToolError("workspace_limit", "Edit file exceeds 1 MiB")
        data = _read_all(handle, cancel)
        if posix._version(info) != posix._version(posix._fstat(handle)):
            raise ToolError("workspace_file_changed", "File changed while preparing")
        return data, int(info.st_mode)
    finally:
        handle.close()


def object_fingerprint(root: posix.Root, path: str, cancel: threading.Event) -> Fingerprint:
    try:
        handle, _, info = authorised(root, path, False, cancel)
    except ToolError as exc:
        if exc.code != "workspace_wrong_type":
            raise
        handle, _, info = authorised(root, path, True, cancel)
    try:
        result = fingerprint(info)
    finally:
        handle.close()
    if result["directory"]:
        entries: dict[str, Fingerprint] = {}
        pending = [path]
        while pending:
            current = pending.pop()
            folder, _, _ = authorised(root, current, True, cancel)
            try:
                with os.scandir(folder.raw) as scan:
                    names: list[tuple[str, bool]] = []
                    for entry in scan:
                        posix.check_cancel(cancel)
                        if len(entries) + len(names) >= MAX_TREE_ENTRIES:
                            raise ToolError(
                                "workspace_limit", "Directory move exceeds 10,000 entries"
                            )
                        names.append((entry.name, entry.is_dir(follow_symlinks=False)))
            except OSError as exc:
                raise posix.os_error(exc) from None
            finally:
                folder.close()
            for name, directory in names:
                child = (current + "/" if current != "." else "") + name
                child_handle, _, child_info = authorised(root, child, directory, cancel)
                try:
                    entries[child[len(path) + 1 :]] = fingerprint(child_info)
                finally:
                    child_handle.close()
                if directory:
                    pending.append(child)
        result["entries"] = entries
    return result


def exists(root: posix.Root, path: str, cancel: threading.Event) -> bool:
    try:
        object_fingerprint(root, path, cancel)
        return True
    except ToolError as exc:
        if exc.code == "workspace_not_found":
            return False
        raise


def parent(root: posix.Root, path: str, cancel: threading.Event) -> posix.Handle:
    folder = path.rpartition("/")[0] or "."
    handle, _, _ = authorised(root, folder, True, cancel)
    return handle


def directory_metadata(root: posix.Root, path: str, cancel: threading.Event) -> Fingerprint:
    handle, _, info = authorised(root, path, True, cancel)
    try:
        return fingerprint(info)
    finally:
        handle.close()


def parent_times(
    root: posix.Root, source: str, destination: str, cancel: threading.Event
) -> dict[str, Fingerprint]:
    return {
        folder: directory_metadata(root, folder, cancel)
        for folder in {source.rpartition("/")[0] or ".", destination.rpartition("/")[0] or "."}
    }


def restore_parent_times(
    root: posix.Root, parents: dict[str, Fingerprint], cancel: threading.Event
) -> None:
    for folder, expected in parents.items():
        if directory_metadata(root, folder, cancel)["id"] != expected["id"]:
            raise ToolError("workspace_file_changed", "Undo parent directory identity changed")
    for folder, expected in parents.items():
        checked, _, info = authorised(root, folder, True, cancel)
        try:
            if list(posix._identity(info)) != expected["id"]:
                raise ToolError("workspace_file_changed", "Undo parent identity changed")
            posix.check_cancel(cancel)
            try:
                os.utime(checked.raw, ns=(info.st_atime_ns, int(expected["mtime"])))
            except OSError as exc:
                raise posix.os_error(exc) from None
        finally:
            checked.close()


def check_parents(root: posix.Root, path: str, cancel: threading.Event) -> list[str]:
    missing = []
    prefix = ""
    for part in path.split("/")[:-1]:
        prefix = prefix + "/" + part if prefix else part
        try:
            handle, _, _ = authorised(root, prefix, True, cancel)
        except ToolError as exc:
            if exc.code != "workspace_not_found":
                raise
            missing.append(prefix)
        else:
            handle.close()
    return missing


def _effective_uid() -> int:
    if sys.platform == "win32":
        raise ToolError("workspace_unavailable", "POSIX backend on Windows")
    return os.geteuid()


def _copy_mode(handle: posix.Handle, original: os.stat_result) -> None:
    if sys.platform == "win32":
        raise ToolError("workspace_unavailable", "POSIX backend on Windows")
    try:
        os.fchmod(handle.raw, stat.S_IMODE(original.st_mode))
    except OSError as exc:
        raise posix.os_error(exc) from None


def _leaf(path: str) -> str:
    return path.rpartition("/")[2]


def _replace(held: posix.Handle, temporary: str, leaf: str) -> None:
    """Atomically exchange the staged file with the destination (twin of mutation_io._replace)."""
    try:
        posix.renameat2(held.raw, temporary, held.raw, leaf, posix.RENAME_EXCHANGE)
    except OSError as exc:
        raise posix.os_error(exc) from None


def replace_file(
    root: posix.Root, path: str, data: bytes, expected: Fingerprint, cancel: threading.Event
) -> None:
    held = parent(root, path, cancel)
    leaf, temporary = _leaf(path), ".zoro-edit-" + uuid4().hex
    handle: posix.Handle | None = None
    staged: tuple[int, int] | None = None
    published = False
    try:
        target, _, original = authorised(root, path, False, cancel)
        target.close()
        if original.st_uid != _effective_uid():
            # A rename would hand the file to this user; the owner's file is not replaced.
            raise ToolError("workspace_access_denied", "Only files you own can be edited")
        before, _ = read_file(root, path, cancel)
        if content_fingerprint(before) != expected:
            raise ToolError("workspace_file_changed", "File changed since prepare; prepare again")
        handle = posix_create.new_file(held, temporary, 0o600)
        info = os.fstat(handle.raw)
        staged = (info.st_dev, info.st_ino)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ToolError("workspace_path_blocked", "Staging object failed authorisation")
        posix_create.write_all(handle, data, cancel)
        _copy_mode(handle, original)
        posix_create.sync(handle)
        posix.check_cancel(cancel)
        handle.close()
        handle = None
        current, _ = read_file(root, path, cancel)
        if content_fingerprint(current) != expected:
            raise ToolError("workspace_file_changed", "File changed before replace; prepare again")
        _replace(held, temporary, leaf)
        # The object now at the staging name must be the one verified above.
        swapped = os.stat(temporary, dir_fd=held.raw, follow_symlinks=False)
        if (swapped.st_dev, swapped.st_ino) != posix._identity(original):
            posix.renameat2(held.raw, temporary, held.raw, leaf, posix.RENAME_EXCHANGE)
            raise ToolError("workspace_file_changed", "File replaced during edit; prepare again")
        published = True
        staged = posix._identity(original)  # What remains at the staging name now.
        posix_create.sync(held)
    finally:
        cleanup_failed = False
        if handle is not None:
            try:
                handle.close()
            except ToolError:
                cleanup_failed = True
        if staged is not None:
            try:
                posix_create._delete(held, temporary, staged)
                posix_create.sync(held)
            except (ToolError, OSError):
                cleanup_failed = True
        try:
            held.close()
        except ToolError:
            cleanup_failed = True
        if cleanup_failed:
            raise ToolError(
                "workspace_cleanup_failed",
                "Staging cleanup failed; effects uncertain; reopen the write grant",
            )
    assert published


def move(root: posix.Root, source: str, destination: str, cancel: threading.Event) -> None:
    source_parent, destination_parent = parent(root, source, cancel), None
    try:
        destination_parent = parent(root, destination, cancel)
        identity = object_fingerprint(root, source, cancel)
        posix.check_cancel(cancel)
        source_leaf, destination_leaf = _leaf(source), _leaf(destination)
        try:
            posix.renameat2(
                source_parent.raw,
                source_leaf,
                destination_parent.raw,
                destination_leaf,
                posix.RENAME_NOREPLACE,
            )
        except OSError as exc:
            if exc.errno == errno.EEXIST:
                raise ToolError(
                    "workspace_already_exists", "Name clash; prepare a new plan and ask"
                ) from None
            if exc.errno != errno.EINVAL or identity["directory"]:
                raise posix.os_error(exc) from None
            # No RENAME_NOREPLACE on this filesystem: link() is equally no-clobber (files only).
            try:
                os.link(
                    source_leaf,
                    destination_leaf,
                    src_dir_fd=source_parent.raw,
                    dst_dir_fd=destination_parent.raw,
                    follow_symlinks=False,
                )
            except OSError as link_error:
                if link_error.errno == errno.EEXIST:
                    raise ToolError(
                        "workspace_already_exists", "Name clash; prepare a new plan and ask"
                    ) from None
                raise posix.os_error(link_error) from None
            posix_create.unlink_if_same(source_parent, source_leaf, tuple(identity["id"]))
        posix_create.sync(destination_parent)
        posix_create.sync(source_parent)
    finally:
        if destination_parent is not None:
            destination_parent.close()
        source_parent.close()


def mkdir(root: posix.Root, path: str, cancel: threading.Event) -> Fingerprint:
    held = parent(root, path, cancel)
    try:
        posix.check_cancel(cancel)
        try:
            os.mkdir(_leaf(path), dir_fd=held.raw)
        except OSError as exc:
            raise posix.os_error(exc) from None
        posix_create.sync(held)
        return object_fingerprint(root, path, cancel)
    finally:
        held.close()


def remove_empty(root: posix.Root, path: str, identity: list[int], cancel: threading.Event) -> bool:
    held = parent(root, path, cancel)
    try:
        handle, _, info = authorised(root, path, True, cancel)
        try:
            if list(posix._identity(info)) != identity:
                raise ToolError("workspace_file_changed", "Created folder identity changed")
            try:
                with os.scandir(handle.raw) as scan:
                    if next(scan, None) is not None:
                        return False  # Owner's unrelated files are retained.
            except OSError as exc:
                raise posix.os_error(exc) from None
        finally:
            handle.close()
        posix.check_cancel(cancel)
        current = os.stat(_leaf(path), dir_fd=held.raw, follow_symlinks=False)
        if [current.st_dev, current.st_ino] != identity:
            raise ToolError("workspace_file_changed", "Created folder identity changed")
        try:
            os.rmdir(_leaf(path), dir_fd=held.raw)
        except OSError as exc:
            if exc.errno == errno.ENOTEMPTY:
                return False
            raise posix.os_error(exc) from None
        posix_create.sync(held)
        return True
    finally:
        held.close()
