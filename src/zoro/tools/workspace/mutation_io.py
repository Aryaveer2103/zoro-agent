"""Worker-only file operations. One authorisation path: the 2.1/2.2b Win32 checks.

Same-owner races remain outside the 2.2b threat model. No retry or cross-volume fallback.
"""

import ctypes
import hashlib
import ntpath
import os
import threading
from ctypes import wintypes as w
from typing import Any
from uuid import uuid4

from zoro.tools.base import ToolError
from zoro.tools.workspace import windows, windows_create
from zoro.tools.workspace.contracts import CHUNK_BYTES, MAX_FILE_BYTES, create_path
from zoro.tools.workspace.mutation_contracts import MAX_TREE_ENTRIES

type Fingerprint = dict[str, Any]


def authorised(
    root: windows.Root, path: str, directory: bool, cancel: threading.Event
) -> tuple[windows.Handle, str, windows._FileInfo]:
    # Canonical spelling equality also refuses in-root junctions and 8.3 aliases.
    path = "." if path == "." and directory else create_path(path)
    handle, canonical, info = windows._open(root, path, directory, cancel)
    if not windows._same(canonical, path):
        handle.close()
        raise ToolError("workspace_path_blocked", "Workspace path redirects the approved path")
    return handle, canonical, info


def full(root: windows.Root, path: str) -> str:
    return ntpath.join(root.final, windows._path(path, allow_root=False))


def fingerprint(info: windows._FileInfo) -> Fingerprint:
    return {
        "size": (info.size_high << 32) | info.size_low,
        "mtime": (info.write.dwHighDateTime << 32) | info.write.dwLowDateTime,
        "id": list(windows._identity(info)),
        "directory": bool(info.attributes & windows._DIRECTORY),
    }


def content_fingerprint(data: bytes) -> Fingerprint:
    return {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def read_file(root: windows.Root, path: str, cancel: threading.Event) -> tuple[bytes, int]:
    handle, _, info = authorised(root, path, False, cancel)
    try:
        if (info.size_high << 32) | info.size_low > MAX_FILE_BYTES:
            raise ToolError("workspace_limit", "Edit file exceeds 1 MiB")
        data = bytearray()
        while True:
            windows.check_cancel(cancel)
            chunk = windows.read_chunk(handle)
            if not chunk:
                break
            data.extend(chunk)
            if len(data) > MAX_FILE_BYTES:
                raise ToolError("workspace_limit", "Edit file exceeds 1 MiB")
        if windows._version(info) != windows._version(windows._info(handle)):
            raise ToolError("workspace_file_changed", "File changed while preparing")
        return bytes(data), int(info.attributes)
    finally:
        handle.close()


def object_fingerprint(root: windows.Root, path: str, cancel: threading.Event) -> Fingerprint:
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
            # Scandir bounded by the entry cap, never list an unbounded directory.
            with os.scandir(full(root, current)) as scan:
                for entry in scan:
                    windows.check_cancel(cancel)
                    if len(entries) >= MAX_TREE_ENTRIES:
                        raise ToolError("workspace_limit", "Directory move exceeds 10,000 entries")
                    child = current + "/" + entry.name
                    directory = entry.is_dir(follow_symlinks=False)
                    child_handle, _, child_info = authorised(root, child, directory, cancel)
                    try:
                        entries[child[len(path) + 1 :]] = fingerprint(child_info)
                    finally:
                        child_handle.close()
                    if directory:
                        pending.append(child)
        result["entries"] = entries
    return result


def exists(root: windows.Root, path: str, cancel: threading.Event) -> bool:
    try:
        object_fingerprint(root, path, cancel)
        return True
    except ToolError as exc:
        if exc.code == "workspace_not_found":
            return False
        raise


def parent(root: windows.Root, path: str, cancel: threading.Event) -> windows.Handle:
    folder = path.rpartition("/")[0] or "."
    handle, _, _ = authorised(root, folder, True, cancel)
    return handle


def directory_metadata(root: windows.Root, path: str, cancel: threading.Event) -> Fingerprint:
    handle, _, info = authorised(root, path, True, cancel)
    try:
        return fingerprint(info)
    finally:
        handle.close()


def parent_times(
    root: windows.Root, source: str, destination: str, cancel: threading.Event
) -> dict[str, Fingerprint]:
    return {
        folder: directory_metadata(root, folder, cancel)
        for folder in {source.rpartition("/")[0] or ".", destination.rpartition("/")[0] or "."}
    }


def restore_parent_times(
    root: windows.Root, parents: dict[str, Fingerprint], cancel: threading.Event
) -> None:
    # Reversal also restores directory timestamps altered by moving their children.
    for folder, expected in parents.items():
        if directory_metadata(root, folder, cancel)["id"] != expected["id"]:
            raise ToolError("workspace_file_changed", "Undo parent directory identity changed")
    for folder, expected in parents.items():
        checked, _, _ = authorised(root, folder, True, cancel)
        writing = None
        try:
            writing = windows.open_handle(windows._final_path(checked), access=0x100, share=3)
            if list(windows._identity(windows._info(writing))) != expected["id"]:
                raise ToolError("workspace_file_changed", "Undo parent identity changed")
            api = windows._api()
            api.SetFileTime.argtypes, api.SetFileTime.restype = (
                [w.HANDLE, w.LPVOID, w.LPVOID, ctypes.POINTER(w.FILETIME)],
                w.BOOL,
            )
            stamp = w.FILETIME(expected["mtime"] & 0xFFFFFFFF, expected["mtime"] >> 32)
            windows.check_cancel(cancel)
            if not api.SetFileTime(writing.raw, None, None, ctypes.byref(stamp)):
                raise windows._os_error()
        finally:
            if writing is not None:
                writing.close()
            checked.close()


def check_parents(root: windows.Root, path: str, cancel: threading.Event) -> list[str]:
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


def _replace(staged: str, destination: str) -> None:
    api = windows_create._api()
    api.ReplaceFileW.argtypes = [w.LPCWSTR, w.LPCWSTR, w.LPCWSTR, w.DWORD, w.LPVOID, w.LPVOID]
    api.ReplaceFileW.restype = w.BOOL
    # ReplaceFileW keeps the destination's ACL and supported metadata. No fallback.
    if not api.ReplaceFileW(destination, staged, None, 0, None, None):
        raise windows._os_error()


def replace_file(
    root: windows.Root, path: str, data: bytes, expected: Fingerprint, cancel: threading.Event
) -> None:
    held = parent(root, path, cancel)
    temporary = ntpath.join(windows._final_path(held), ".zoro-edit-" + uuid4().hex)
    handle = None
    published = False
    try:
        before, _ = read_file(root, path, cancel)
        if content_fingerprint(before) != expected:
            raise ToolError("workspace_file_changed", "File changed since prepare; prepare again")
        handle = windows_create._new_file(temporary)
        info = windows._info(handle)
        if (
            info.links != 1
            or info.attributes & (windows._DIRECTORY | windows._REPARSE)
            or not windows._same(windows._final_path(handle), temporary)
        ):
            raise ToolError("workspace_path_blocked", "Staging object failed authorisation")
        for offset in range(0, len(data), CHUNK_BYTES):
            chunk = data[offset : offset + CHUNK_BYTES]
            position = 0
            while position < len(chunk):
                windows.check_cancel(cancel)
                count = windows_create._write_chunk(handle, chunk[position:])
                if not 0 < count <= len(chunk) - position:
                    raise ToolError("workspace_limit", "Invalid staging write progress")
                position += count
        windows_create._flush(handle)
        windows.check_cancel(cancel)
        # ReplaceFileW needs the staged handle closed. Parent stays held.
        handle.close()
        handle = None
        current, _ = read_file(root, path, cancel)
        if content_fingerprint(current) != expected:
            raise ToolError("workspace_file_changed", "File changed before replace; prepare again")
        _replace(temporary, full(root, path))
        published = True
    finally:
        cleanup_failed = False
        try:
            if not published:
                if handle is None:
                    try:
                        handle = windows.open_handle(temporary, access=0x10000, share=0)
                    except ToolError as exc:
                        if exc.code != "workspace_not_found":
                            raise
                if handle is not None:
                    windows_create._delete(handle)
        except (ToolError, OSError):
            cleanup_failed = True
        finally:
            if handle is not None:
                try:
                    handle.close()
                except ToolError:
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


def move(root: windows.Root, source: str, destination: str, cancel: threading.Event) -> None:
    source_parent, destination_parent = parent(root, source, cancel), None
    try:
        destination_parent = parent(root, destination, cancel)
        object_fingerprint(root, source, cancel)
        api = windows._api()
        api.MoveFileExW.argtypes, api.MoveFileExW.restype = [w.LPCWSTR, w.LPCWSTR, w.DWORD], w.BOOL
        windows.check_cancel(cancel)
        # WRITE_THROUGH only, never REPLACE_EXISTING or COPY_ALLOWED.
        if not api.MoveFileExW(full(root, source), full(root, destination), 8):
            if ctypes.get_last_error() in (80, 183):
                raise ToolError(
                    "workspace_already_exists", "Name clash; prepare a new plan and ask"
                )
            raise windows._os_error()
    finally:
        if destination_parent is not None:
            destination_parent.close()
        source_parent.close()


def mkdir(root: windows.Root, path: str, cancel: threading.Event) -> Fingerprint:
    held = parent(root, path, cancel)
    try:
        windows.check_cancel(cancel)
        os.mkdir(full(root, path))
        return object_fingerprint(root, path, cancel)
    finally:
        held.close()


def remove_empty(
    root: windows.Root, path: str, identity: list[int], cancel: threading.Event
) -> bool:
    handle, _, info = authorised(root, path, True, cancel)
    try:
        if list(windows._identity(info)) != identity:
            raise ToolError("workspace_file_changed", "Created folder identity changed")
        with os.scandir(full(root, path)) as scan:
            if next(scan, None) is not None:
                return False  # Owner's unrelated files are retained.
        windows.check_cancel(cancel)
        handle.close()  # The verification handle denies delete sharing.
        os.rmdir(full(root, path))
        return True
    finally:
        handle.close()
