"""Synchronous bounded Win32 operations, called only by the capability worker."""

import asyncio
import codecs
import ctypes
import hashlib
import json
import ntpath
import os
import re
import threading
from collections.abc import Iterator
from ctypes import wintypes as w
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, cast

from zoro import platform
from zoro.platform import Feature
from zoro.tools.base import ToolError
from zoro.tools.workspace.contracts import (
    CHUNK_BYTES,
    DIRECTORY_BUFFER_BYTES,
    MAX_ENTRIES,
    MAX_FILE_BYTES,
    MAX_OBSERVATION_BYTES,
    MAX_PATH_BYTES,
    MAX_SCANNED_ENTRIES,
    ErrorCode,
    WorkspaceEntry,
    WorkspaceListArgs,
    WorkspaceListResult,
    WorkspaceReadArgs,
    WorkspaceReadResult,
    observation_bytes,
)

_READ = 0x80000000
_READ_ATTRIBUTES = 0x80
_DIRECTORY = 0x10
_REPARSE = 0x400
_INVALID_HANDLE = ctypes.c_void_p(-1).value


class _FileInfo(ctypes.Structure):
    _fields_ = [
        ("attributes", w.DWORD),
        ("creation", w.FILETIME),
        ("access", w.FILETIME),
        ("write", w.FILETIME),
        ("volume", w.DWORD),
        ("size_high", w.DWORD),
        ("size_low", w.DWORD),
        ("links", w.DWORD),
        ("index_high", w.DWORD),
        ("index_low", w.DWORD),
    ]


class _DirectoryInfo(ctypes.Structure):
    _fields_ = [
        ("next", w.DWORD),
        ("index", w.DWORD),
        ("creation", ctypes.c_int64),
        ("access", ctypes.c_int64),
        ("write", ctypes.c_int64),
        ("change", ctypes.c_int64),
        ("size", ctypes.c_int64),
        ("allocation", ctypes.c_int64),
        ("attributes", w.DWORD),
        ("name_bytes", w.DWORD),
        ("ea", w.DWORD),
        ("short_length", ctypes.c_byte),
        ("short", w.WCHAR * 12),
        ("file_id", ctypes.c_int64),
        ("name", w.WCHAR * 1),
    ]


@lru_cache(maxsize=1)
def _api() -> Any:
    if not platform.available(Feature.WORKSPACE):
        refusal = platform.refusal(Feature.WORKSPACE)
        raise ToolError("workspace_unavailable", str(refusal)) from refusal
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    bindings = {
        "CreateFileW": (
            [w.LPCWSTR, w.DWORD, w.DWORD, ctypes.c_void_p, w.DWORD, w.DWORD, w.HANDLE],
            w.HANDLE,
        ),
        "CloseHandle": ([w.HANDLE], w.BOOL),
        "GetFileType": ([w.HANDLE], w.DWORD),
        "GetFileInformationByHandle": ([w.HANDLE, ctypes.POINTER(_FileInfo)], w.BOOL),
        "GetFileInformationByHandleEx": (
            [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD],
            w.BOOL,
        ),
        "GetFinalPathNameByHandleW": ([w.HANDLE, w.LPWSTR, w.DWORD, w.DWORD], w.DWORD),
        "GetVolumeInformationByHandleW": (
            [
                w.HANDLE,
                w.LPWSTR,
                w.DWORD,
                ctypes.POINTER(w.DWORD),
                ctypes.POINTER(w.DWORD),
                ctypes.POINTER(w.DWORD),
                w.LPWSTR,
                w.DWORD,
            ],
            w.BOOL,
        ),
        "GetDriveTypeW": ([w.LPCWSTR], w.UINT),
        "CompareStringOrdinal": (
            [w.LPCWSTR, ctypes.c_int, w.LPCWSTR, ctypes.c_int, w.BOOL],
            ctypes.c_int,
        ),
        "SetFilePointerEx": ([w.HANDLE, ctypes.c_int64, ctypes.c_void_p, w.DWORD], w.BOOL),
        "ReadFile": (
            [w.HANDLE, ctypes.c_void_p, w.DWORD, ctypes.POINTER(w.DWORD), ctypes.c_void_p],
            w.BOOL,
        ),
    }
    for name, (arguments, result) in bindings.items():
        function = getattr(api, name)
        function.argtypes, function.restype = arguments, result
    return api


def _os_error() -> ToolError:
    code = ctypes.get_last_error()
    if code in (2, 3):
        return ToolError("workspace_not_found", "Workspace object was not found")
    if code in (5, 32, 33):
        return ToolError("workspace_access_denied", "Workspace access or sharing was denied")
    return ToolError("workspace_limit", "Workspace I/O failed (io_error)")


@dataclass
class Handle:
    value: int | None

    @property
    def raw(self) -> int:
        if self.value is None:
            raise ToolError("workspace_unavailable", "Workspace handle is closed")
        return self.value

    def close(self) -> None:
        if self.value is not None:
            value, self.value = self.value, None
            if not _api().CloseHandle(value):
                raise _os_error()


def open_handle(path: str, access: int = _READ, share: int = 1) -> Handle:
    value = _api().CreateFileW(path, access, share, None, 3, 0x02200000, None)
    if value == _INVALID_HANDLE:
        raise _os_error()
    return Handle(int(value))


def _info(handle: Handle) -> _FileInfo:
    info = _FileInfo()
    if _api().GetFileType(handle.raw) != 1:
        raise ToolError("workspace_unavailable", "Workspace object is not a disk object")
    if not _api().GetFileInformationByHandle(handle.raw, ctypes.byref(info)):
        raise _os_error()
    return info


def _identity(info: _FileInfo) -> tuple[int, int, int]:
    return info.volume, info.index_high, info.index_low


def _version(info: _FileInfo) -> str:
    return hashlib.sha256(
        json.dumps(
            [
                *_identity(info),
                info.size_high,
                info.size_low,
                info.write.dwHighDateTime,
                info.write.dwLowDateTime,
                info.creation.dwHighDateTime,
                info.creation.dwLowDateTime,
            ]
        ).encode()
    ).hexdigest()


def _final_path(handle: Handle) -> str:
    buffer = ctypes.create_unicode_buffer(4096)
    count = int(_api().GetFinalPathNameByHandleW(handle.raw, buffer, 4096, 1))
    if not 0 < count < 4096:
        raise ToolError("workspace_unavailable", "Workspace final path could not be established")
    return buffer.value.rstrip("\\")


def _same(left: str, right: str) -> bool:
    # Win32 lengths are UTF-16 units, while Python len counts code points.
    result = int(_api().CompareStringOrdinal(left, -1, right, -1, True))
    if result == 0:
        raise ToolError("workspace_unavailable", "Workspace case identity could not be established")
    return result == 2


def _case_mode(handle: Handle) -> None:
    flags = w.DWORD()
    if not _api().GetFileInformationByHandleEx(handle.raw, 23, ctypes.byref(flags), 4):
        raise ToolError("workspace_unavailable", "Workspace directory case mode is unavailable")
    if flags.value & 1:
        raise ToolError(
            "workspace_unavailable", "Case-sensitive workspace directories are unsupported"
        )


@dataclass(frozen=True)
class Root:
    handle: Handle
    path: str
    final: str
    identity: tuple[int, int, int]


def admit_root(path: Path) -> Root:
    text = str(path)
    drive, _ = ntpath.splitdrive(text)
    if (
        os.name != "nt"
        or len(text) > 2048
        or not ntpath.isabs(text)
        or not re.fullmatch("[A-Za-z]:", drive)
        or _api().GetDriveTypeW(drive + "\\") != 3
    ):
        raise ToolError(
            "workspace_unavailable",
            "Workspace root must be an absolute Windows local NTFS directory",
        )
    handle = open_handle(text, share=3)
    try:
        info = _info(handle)
        if info.attributes & _REPARSE or not info.attributes & _DIRECTORY:
            raise ToolError("workspace_unavailable", "Workspace root must be an ordinary directory")
        filesystem = ctypes.create_unicode_buffer(64)
        if (
            not _api().GetVolumeInformationByHandleW(
                handle.raw, None, 0, None, None, None, filesystem, 64
            )
            or filesystem.value != "NTFS"
        ):
            raise ToolError("workspace_unavailable", "Workspace root must use local NTFS")
        _case_mode(handle)
        return Root(handle, text, _final_path(handle), _identity(info))
    except BaseException:
        handle.close()
        raise


def _path(path: str, *, allow_root: bool) -> str:
    if path == "." and allow_root:
        return "."
    try:
        byte_length = len(path.encode("utf-8"))
    except UnicodeError as exc:
        raise ToolError("workspace_path_blocked", "Unsupported workspace path encoding") from exc
    components = path.replace("\\", "/").split("/")
    devices = {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"}
    if (
        byte_length > MAX_PATH_BYTES
        or len(components) > 16
        or any(
            not c
            or c in (".", "..")
            or c.endswith((".", " "))
            or any(ord(ch) < 32 or ch in ':*?<>|"' for ch in c)
            or c.split(".", 1)[0].upper() in devices
            or re.fullmatch(r"(?:COM|LPT)[1-9¹²³]", c.split(".", 1)[0].upper())
            for c in components
        )
    ):
        raise ToolError(
            "workspace_path_blocked",
            'Use a relative path inside the chosen folder; "." is the folder itself',
        )
    return "\\".join(components)


def _root_live(root: Root) -> None:
    if _identity(_info(root.handle)) != root.identity or not _same(
        _final_path(root.handle), root.final
    ):
        raise ToolError("workspace_unavailable", "Workspace root identity changed")


def _under(root: Root, final: str) -> str:
    if _same(final, root.final):
        return "."
    prefix = root.final + "\\"
    if len(final) <= len(prefix) or not _same(final[: len(prefix)], prefix):
        raise ToolError(
            "workspace_path_blocked",
            'Use a relative path inside the chosen folder; "." is the folder itself',
        )
    relative = final[len(prefix) :].replace("\\", "/")
    _path(relative, allow_root=False)
    return relative


def check_cancel(cancel: threading.Event) -> None:
    if cancel.is_set():
        raise asyncio.CancelledError()


def _open(
    root: Root, path: str, directory: bool, cancel: threading.Event, *, metadata_only: bool = False
) -> tuple[Handle, str, _FileInfo]:
    check_cancel(cancel)
    _root_live(root)
    relative = _path(path, allow_root=directory)
    handle = open_handle(
        root.path if relative == "." else ntpath.join(root.path, relative),
        access=_READ_ATTRIBUTES if metadata_only else _READ,
        share=7 if metadata_only else (3 if directory else 1),
    )
    try:
        info = _info(handle)
        if info.attributes & _REPARSE:
            raise ToolError("workspace_path_blocked", "Reparse-point targets are refused")
        if bool(info.attributes & _DIRECTORY) != directory:
            raise ToolError("workspace_wrong_type", "Choose the tool matching the object type")
        if info.volume != root.identity[0]:
            raise ToolError(
                "workspace_path_blocked",
                'Use a relative path inside the chosen folder; "." is the folder itself',
            )
        final = _final_path(handle)
        canonical = _under(root, final)
        if not directory and info.links > 1:
            raise ToolError("workspace_path_blocked", "Hard-linked workspace files are refused")
        if directory:
            _case_mode(handle)
        # Transient canonical parent checks, never pinned and never used for content reads.
        parent = root.final
        parts = [] if canonical == "." else canonical.split("/")[:-1]
        for component in parts:
            check_cancel(cancel)
            parent += "\\" + component
            ancestor = open_handle(parent, share=7)
            try:
                parent_info = _info(ancestor)
                if parent_info.attributes & _REPARSE:
                    raise ToolError("workspace_path_blocked", "Changed workspace parent is refused")
                _under(root, _final_path(ancestor))
                _case_mode(ancestor)
            finally:
                ancestor.close()
        _root_live(root)
        return handle, canonical, info
    except BaseException:
        handle.close()
        raise


def _seek(handle: Handle, offset: int) -> None:
    if not _api().SetFilePointerEx(handle.raw, offset, None, 0):
        raise _os_error()


def read_chunk(handle: Handle, count: int = CHUNK_BYTES) -> bytes:
    if not 0 < count <= CHUNK_BYTES:
        raise ValueError("Invalid internal chunk bound")
    buffer = ctypes.create_string_buffer(count)
    received = w.DWORD()
    if not _api().ReadFile(handle.raw, buffer, count, ctypes.byref(received), None):
        raise _os_error()
    return buffer.raw[: received.value]


def read(
    root: Root, args: WorkspaceReadArgs, call_id: str, cancel: threading.Event
) -> WorkspaceReadResult:
    handle, canonical, before = _open(root, args.path, False, cancel)
    try:
        size = (before.size_high << 32) | before.size_low
        metadata_version = _version(before)
        if size > MAX_FILE_BYTES:
            raise ToolError("workspace_limit", "Workspace file exceeds 1 MiB (file_limit)")
        # NTFS write timestamps can collide for same-size edits. Bind continuation
        # to all bytes, including bytes beyond this observation, under the same
        # read handle that denies writers. Keep hashing bounded and cancellable.
        file_digest = hashlib.sha256(metadata_version.encode())
        scanned = 0
        while True:
            check_cancel(cancel)
            chunk = read_chunk(handle)
            if not chunk:
                break
            scanned += len(chunk)
            if scanned > MAX_FILE_BYTES:
                raise ToolError("workspace_limit", "Workspace file exceeds 1 MiB (file_limit)")
            file_digest.update(chunk)
        version = file_digest.hexdigest()
        if args.expected_version is not None and version != args.expected_version:
            raise ToolError(
                "workspace_file_changed", "Workspace file version changed; start a fresh read"
            )
        if args.offset > size or (args.offset and args.expected_version is None):
            raise ToolError(
                "workspace_invalid_offset",
                "To read on, first read the file from the start, then pass offset=next_offset "
                "from the last result of this file",
            )
        _seek(handle, 0)
        head = read_chunk(handle, 4)
        if head.startswith((b"\xff\xfe", b"\xfe\xff", b"\x00\x00\xfe\xff")):
            raise ToolError("workspace_encoding", "Workspace reads require strict UTF-8")
        bom = head.startswith(b"\xef\xbb\xbf")
        start = 3 if bom and args.offset == 0 else args.offset
        if bom and 0 < args.offset < 3:
            raise ToolError("workspace_invalid_offset", "Offset is inside the UTF-8 BOM")
        _seek(handle, start)
        data = WorkspaceReadResult(
            path=canonical,
            version=version,
            size_bytes=size,
            start_offset=start,
            end_offset=0,
            next_offset=0,
            text="",
            content_sha256="0" * 64,
            truncated=True,
        )
        base = observation_bytes(call_id, "workspace.read", data)
        if base + 4 > MAX_OBSERVATION_BYTES:
            raise ToolError(
                "workspace_limit", "Workspace metadata exceeds observation budget (result_limit)"
            )
        decoder = codecs.getincrementaldecoder("utf-8")("strict")
        chars: list[str] = []  # At most MAX_OBSERVATION_BYTES code points.
        escaped = 0
        end = start
        stop = False
        first_chunk = True
        digest = hashlib.sha256()
        while not stop:
            check_cancel(cancel)
            chunk = read_chunk(handle)
            if first_chunk and chunk and chunk[0] & 0xC0 == 0x80:
                raise ToolError(
                    "workspace_invalid_offset", "Offset is on a UTF-8 continuation byte"
                )
            first_chunk = False
            try:
                text = decoder.decode(chunk, final=not chunk)
            except UnicodeDecodeError as exc:
                raise ToolError(
                    "workspace_encoding", "Workspace reads require strict UTF-8"
                ) from exc
            if "\x00" in text:
                raise ToolError("workspace_encoding", "Binary NUL content is unsupported")
            for char in text:
                raw = char.encode("utf-8")
                candidate = end + len(raw)
                char_cost = len(json.dumps(char).encode()) - 2
                more = candidate < size
                metadata_growth = (
                    len(str(candidate))
                    - 1
                    + (len(str(candidate)) - 1 if more else 3)
                    + (0 if more else 1)
                )
                if base + escaped + char_cost + metadata_growth > MAX_OBSERVATION_BYTES:
                    stop = True
                    break
                chars.append(char)
                digest.update(raw)
                escaped += char_cost
                end = candidate
            if not chunk:
                break
        check_cancel(cancel)
        if _version(_info(handle)) != metadata_version:
            raise ToolError(
                "workspace_file_changed", "Workspace file changed while reading; discard the range"
            )
        _root_live(root)
        data.text = "".join(chars)
        data.end_offset = end
        data.next_offset = end if end < size else None
        data.truncated = end < size
        data.content_sha256 = digest.hexdigest()
        if observation_bytes(call_id, "workspace.read", data) > MAX_OBSERVATION_BYTES:
            raise ToolError(
                "workspace_limit", "Workspace observation exceeds budget (result_limit)"
            )
        return data
    finally:
        handle.close()


@dataclass(frozen=True)
class _Entry:
    name: str
    attributes: int
    size: int


def _entries(handle: Handle, cancel: threading.Event) -> Iterator[_Entry]:
    buffer = ctypes.create_string_buffer(DIRECTORY_BUFFER_BYTES)
    restart = True
    while True:
        check_cancel(cancel)
        if not _api().GetFileInformationByHandleEx(
            handle.raw, 11 if restart else 10, buffer, DIRECTORY_BUFFER_BYTES
        ):
            if ctypes.get_last_error() == 18:
                return
            raise _os_error()
        restart = False
        offset = 0
        while True:
            if offset + ctypes.sizeof(_DirectoryInfo) > DIRECTORY_BUFFER_BYTES:
                raise ToolError("workspace_limit", "Invalid directory metadata (io_error)")
            info = _DirectoryInfo.from_buffer(buffer, offset)
            start = offset + _DirectoryInfo.name.offset
            if info.name_bytes % 2 or start + info.name_bytes > DIRECTORY_BUFFER_BYTES:
                raise ToolError("workspace_limit", "Invalid directory name metadata (io_error)")
            name = ctypes.wstring_at(ctypes.addressof(buffer) + start, info.name_bytes // 2)
            if name not in (".", ".."):
                yield _Entry(name, info.attributes, info.size)
            if not info.next:
                break
            if (
                info.next < ctypes.sizeof(_DirectoryInfo)
                or offset + info.next >= DIRECTORY_BUFFER_BYTES
            ):
                raise ToolError("workspace_limit", "Invalid directory continuation (io_error)")
            offset += info.next


def list_directory(
    root: Root, args: WorkspaceListArgs, call_id: str, cancel: threading.Event
) -> WorkspaceListResult:
    handle, canonical, _ = _open(root, args.path, True, cancel)
    try:
        result = WorkspaceListResult(
            path=canonical, entries=[], complete=True, scanned_entries=0, blocked_count=0
        )
        for entry in _entries(handle, cancel):
            check_cancel(cancel)
            if result.scanned_entries == MAX_SCANNED_ENTRIES:
                result.complete, result.limit_reason = False, "scan_limit"
                break
            result.scanned_entries += 1
            path = entry.name if canonical == "." else canonical + "/" + entry.name
            try:
                path_bytes = len(path.encode("utf-8"))
            except UnicodeEncodeError:
                result.blocked_count += 1
                continue
            if path_bytes > MAX_PATH_BYTES:
                result.blocked_count += 1
                result.complete, result.limit_reason = False, "result_limit"
                continue
            if len(result.entries) == MAX_ENTRIES:
                result.complete, result.limit_reason = False, "result_limit"
                break
            block: ErrorCode | None = None
            directory = bool(entry.attributes & _DIRECTORY)
            size: int | None = None
            try:
                if entry.attributes & _REPARSE:
                    raise ToolError("workspace_path_blocked", "Reparse-point entries are refused")
                child, path, child_info = _open(root, path, directory, cancel, metadata_only=True)
                try:
                    if not directory:
                        size = (child_info.size_high << 32) | child_info.size_low
                        if size > MAX_FILE_BYTES:
                            raise ToolError("workspace_limit", "File entry exceeds supported bound")
                finally:
                    child.close()
            except ToolError as exc:
                block = cast(ErrorCode, exc.code)
                size = None
                result.blocked_count += 1
            value = WorkspaceEntry(
                path=path,
                kind="blocked" if block else ("directory" if directory else "file"),
                size_bytes=size,
                block_code=block,
            )
            result.entries.append(value)
            # Reserve maximum counters and partial flags while the scan is still active.
            probe = result.model_copy(
                update={
                    "complete": False,
                    "scanned_entries": MAX_SCANNED_ENTRIES,
                    "blocked_count": MAX_SCANNED_ENTRIES,
                    "limit_reason": "result_limit",
                }
            )
            if observation_bytes(call_id, "workspace.list", probe) > MAX_OBSERVATION_BYTES:
                result.entries.pop()
                result.complete, result.limit_reason = False, "result_limit"
                break
        check_cancel(cancel)
        _root_live(root)
        if observation_bytes(call_id, "workspace.list", result) > MAX_OBSERVATION_BYTES:
            raise ToolError(
                "workspace_limit", "Workspace observation exceeds budget (result_limit)"
            )
        return result
    finally:
        handle.close()


def file_info(handle: Handle) -> _FileInfo:
    return _info(handle)
