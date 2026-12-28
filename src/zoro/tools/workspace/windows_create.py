"""Amendment 2: exclusive CREATE_NEW, bounded writes and deletion only by handle."""

import ctypes
import ntpath
import threading
from ctypes import wintypes as w
from functools import lru_cache
from typing import Any

from zoro.tools.base import ToolError
from zoro.tools.workspace import windows
from zoro.tools.workspace.contracts import CHUNK_BYTES, WorkspaceCreateResult


@lru_cache(maxsize=1)
def _api() -> Any:
    api = windows._api()
    api.GetFileAttributesW.argtypes, api.GetFileAttributesW.restype = [w.LPCWSTR], w.DWORD
    for name, arguments in {
        "WriteFile": [w.HANDLE, ctypes.c_void_p, w.DWORD, ctypes.POINTER(w.DWORD), ctypes.c_void_p],
        "FlushFileBuffers": [w.HANDLE],
        "SetFileInformationByHandle": [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD],
    }.items():
        function = getattr(api, name)
        function.argtypes, function.restype = arguments, w.BOOL
    return api


def _new_file(path: str) -> windows.Handle:
    value = _api().CreateFileW(path, 0x40010000, 0, None, 1, 0x00200000, None)
    if value == windows._INVALID_HANDLE:
        error = ctypes.get_last_error()
        # CREATE_NEW reports access denied for existing directories, including junctions.
        # This post-failure classification never authorises a create or an overwrite.
        if error in (80, 183) or (error == 5 and _api().GetFileAttributesW(path) != 0xFFFFFFFF):
            raise ToolError("workspace_already_exists", "Workspace destination already exists")
        ctypes.set_last_error(error)
        raise windows._os_error()
    return windows.Handle(int(value))


def _write_chunk(handle: windows.Handle, data: bytes) -> int:
    if not 0 < len(data) <= CHUNK_BYTES:
        raise ValueError("Invalid internal write chunk")
    buffer = ctypes.create_string_buffer(data, len(data))
    written = w.DWORD()
    if not _api().WriteFile(handle.raw, buffer, len(data), ctypes.byref(written), None):
        raise windows._os_error()
    return int(written.value)


def _flush(handle: windows.Handle) -> None:
    if not _api().FlushFileBuffers(handle.raw):
        raise windows._os_error()


def _delete(handle: windows.Handle) -> None:
    # FILE_DISPOSITION_INFO contains a one-byte BOOLEAN, not a Win32 BOOL.
    delete = ctypes.c_ubyte(1)
    if not _api().SetFileInformationByHandle(handle.raw, 4, ctypes.byref(delete), 1):
        raise windows._os_error()


def create(
    root: windows.Root,
    path: str,
    payload: bytes,
    receipt: WorkspaceCreateResult,
    cancel: threading.Event,
) -> WorkspaceCreateResult:
    parent_path, _, leaf = path.rpartition("/")
    parent, canonical, _ = windows._open(root, parent_path or ".", True, cancel)
    handle = None
    completed = cleanup_failed = False
    try:
        if not windows._same(canonical, parent_path or "."):
            raise ToolError(
                "workspace_path_blocked", "Workspace parent redirects the approved path"
            )
        final = ntpath.join(windows._final_path(parent), leaf)
        windows.check_cancel(cancel)
        handle = _new_file(final)
        info = windows._info(handle)
        if (
            info.attributes & (windows._DIRECTORY | windows._REPARSE)
            or info.volume != root.identity[0]
            or info.links != 1
            or not windows._same(windows._final_path(handle), final)
            or info.size_high
            or info.size_low
        ):
            raise ToolError(
                "workspace_path_blocked", "Created workspace object failed authorisation"
            )
        offset = 0
        while offset < len(payload):
            chunk = payload[offset : offset + CHUNK_BYTES]
            position = 0
            while position < len(chunk):
                windows.check_cancel(cancel)
                count = _write_chunk(handle, chunk[position:])
                windows.check_cancel(cancel)
                if not 0 < count <= len(chunk) - position:
                    raise ToolError("workspace_limit", "Workspace write made invalid progress")
                position += count
            offset += position
        windows.check_cancel(cancel)
        _flush(handle)
        windows.check_cancel(cancel)
        info = windows._info(handle)
        if (info.size_high << 32) | info.size_low != len(payload):
            raise ToolError("workspace_limit", "Created workspace size differs from prepared bytes")
        windows.check_cancel(cancel)
        completed = True
        return receipt
    finally:
        if handle is not None:
            if not completed:
                try:
                    _delete(handle)
                except ToolError:
                    cleanup_failed = True
            try:
                handle.close()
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
