"""Synchronous bounded POSIX operations (D127 L1b), called only by the capability worker.

The Linux twin of windows.py, with the same signatures and the same workspace contract:
- the root is held open as a directory descriptor; its (st_dev, st_ino, mount ID) and final path
  are its identity and are rechecked around every operation;
- every model-chosen path is walked one component at a time from the root descriptor with
  O_PATH|O_NOFOLLOW; a symbolic link anywhere (even pointing inside the root), a component on
  another mount (mount ID or st_dev differs), a device, FIFO or socket, or a hard-linked file is
  refused. No path string is ever resolved by the kernel from the root's path;
- content is read through a descriptor reopened from the authorised one (/proc/self/fd), never by
  name; the version binds metadata and the whole file's bytes (D124);
- names follow the same component rules as Windows, so a plan means the same thing on both.

Linux has no mandatory share modes: a concurrent writer is detected (metadata/ctime and content
hash), not prevented. The kernel's case-sensitive names are reported as they are.
"""

import asyncio
import codecs
import errno
import hashlib
import json
import os
import re
import stat
import sys
import threading
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, cast

from zoro.tools.base import ToolError
from zoro.tools.workspace.contracts import (
    CHUNK_BYTES,
    MAX_ENTRIES,
    MAX_FILE_BYTES,
    MAX_OBSERVATION_BYTES,
    MAX_PATH_BYTES,
    MAX_SCANNED_ENTRIES,
    ErrorCode,
    WorkspaceEntry,
    WorkspaceFindArgs,
    WorkspaceFindResult,
    WorkspaceFound,
    WorkspaceListArgs,
    WorkspaceListResult,
    WorkspaceReadArgs,
    WorkspaceReadResult,
    observation_bytes,
)

# Local filesystems a grant may live on (mountinfo fstype). Network, FUSE, overlay, proc/sys
# and every other type is refused at admission.
LOCAL_FILESYSTEMS = frozenset(
    {"ext2", "ext3", "ext4", "btrfs", "xfs", "f2fs", "bcachefs", "tmpfs", "zfs", "jfs"}
)
if sys.platform != "win32":
    _PATH = os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC
    _DIRECTORY = os.O_DIRECTORY
    _CLOEXEC = os.O_CLOEXEC
    _DIRECTORY_READ = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
else:  # Never selected on Windows (backend.py); kept importable for the Windows type check.
    _PATH = _DIRECTORY = _CLOEXEC = _DIRECTORY_READ = 0


_LINK = "Symbolic links are refused"


def os_error(exc: OSError) -> ToolError:
    code = exc.errno
    if code in (errno.ENOENT, errno.ENOTDIR):
        return ToolError("workspace_not_found", "Workspace object was not found")
    if code in (errno.EACCES, errno.EPERM, errno.EROFS):
        return ToolError("workspace_access_denied", "Workspace access was denied")
    if code == errno.ELOOP:
        return ToolError("workspace_path_blocked", _LINK)
    if code == errno.EXDEV:
        return ToolError(
            "workspace_path_blocked",
            'Use a relative path inside the chosen folder; "." is the folder itself',
        )
    if code == errno.EEXIST:
        return ToolError("workspace_already_exists", "Workspace destination already exists")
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
            try:
                os.close(value)
            except OSError as exc:
                raise os_error(exc) from None


def _fstat(handle: Handle) -> os.stat_result:
    try:
        return os.fstat(handle.raw)
    except OSError as exc:
        raise os_error(exc) from None


def mount_id(fd: int) -> int:
    """The kernel's mount ID of the descriptor (bind mounts of one filesystem differ)."""
    try:
        with open(f"/proc/self/fdinfo/{fd}", encoding="ascii") as stream:
            for line in stream:
                if line.startswith("mnt_id:"):
                    return int(line.split()[1])
    except (OSError, ValueError):
        pass
    raise ToolError("workspace_unavailable", "Workspace mount identity could not be established")


def _filesystem(mount: int) -> str:
    try:
        with open("/proc/self/mountinfo", encoding="utf-8", errors="replace") as stream:
            for line in stream:
                fields = line.split()
                if fields and fields[0] == str(mount) and "-" in fields:
                    return fields[fields.index("-") + 1]
    except OSError:
        pass
    raise ToolError("workspace_unavailable", "Workspace filesystem could not be established")


def _final_path(handle: Handle) -> str:
    try:
        return os.readlink(f"/proc/self/fd/{handle.raw}")
    except OSError:
        raise ToolError(
            "workspace_unavailable", "Workspace final path could not be established"
        ) from None


def _identity(info: os.stat_result) -> tuple[int, int]:
    return info.st_dev, info.st_ino


def _size(info: os.stat_result) -> int:
    return 0 if stat.S_ISDIR(info.st_mode) else info.st_size


def _version(info: os.stat_result) -> str:
    # ctime cannot be set by a process, so a write that restores mtime still changes it.
    return hashlib.sha256(
        json.dumps([*_identity(info), info.st_size, info.st_mtime_ns, info.st_ctime_ns]).encode()
    ).hexdigest()


def _same(left: str, right: str) -> bool:
    return left == right  # Linux names are exact byte strings; no folding.


@dataclass(frozen=True)
class Root:
    handle: Handle
    path: str
    final: str
    identity: tuple[int, int, int]  # st_dev, st_ino, mount ID


def admit_root(path: Path) -> Root:
    text = str(path)
    if len(text.encode("utf-8", "surrogateescape")) > 4096 or not os.path.isabs(text):
        raise ToolError(
            "workspace_unavailable", "Workspace root must be an absolute local directory"
        )
    try:
        fd = os.open(text, _DIRECTORY_READ)
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR):
            raise ToolError(
                "workspace_unavailable", "Workspace root must be an ordinary directory"
            ) from None
        raise ToolError("workspace_unavailable", "Workspace root cannot be opened") from None
    handle = Handle(fd)
    try:
        info = _fstat(handle)
        if not stat.S_ISDIR(info.st_mode):
            raise ToolError("workspace_unavailable", "Workspace root must be an ordinary directory")
        mount = mount_id(fd)
        filesystem = _filesystem(mount)
        if filesystem not in LOCAL_FILESYSTEMS:
            raise ToolError(
                "workspace_unavailable",
                f"Workspace root must be on a local filesystem ({filesystem[:32]} refused)",
            )
        return Root(handle, text, _final_path(handle), (info.st_dev, info.st_ino, mount))
    except BaseException:
        handle.close()
        raise


def _path(path: str, *, allow_root: bool) -> str:
    """The same component rules as windows._path, joined with '/'."""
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
    return "/".join(components)


def _root_live(root: Root) -> None:
    info = _fstat(root.handle)
    if (info.st_dev, info.st_ino, mount_id(root.handle.raw)) != root.identity or _final_path(
        root.handle
    ) != root.final:
        raise ToolError("workspace_unavailable", "Workspace root identity changed")


def _under(root: Root, final: str) -> str:
    if final == root.final:
        return "."
    prefix = root.final.rstrip("/") + "/"
    if not final.startswith(prefix) or len(final) <= len(prefix):
        raise ToolError(
            "workspace_path_blocked",
            'Use a relative path inside the chosen folder; "." is the folder itself',
        )
    relative = final[len(prefix) :]
    _path(relative, allow_root=False)
    return relative


def check_cancel(cancel: threading.Event) -> None:
    if cancel.is_set():
        raise asyncio.CancelledError()


def _check_component(root: Root, fd: int, info: os.stat_result) -> None:
    if stat.S_ISLNK(info.st_mode):
        raise ToolError("workspace_path_blocked", _LINK)
    if info.st_dev != root.identity[0] or mount_id(fd) != root.identity[2]:
        raise ToolError(
            "workspace_path_blocked",
            'Use a relative path inside the chosen folder; "." is the folder itself',
        )


def walk_parent(root: Root, relative: str, cancel: threading.Event) -> tuple[Handle, str]:
    """An O_PATH descriptor of the parent directory of `relative` (validated), and the leaf.
    Each component is opened from its parent's descriptor; nothing is followed."""
    parts = [] if relative == "." else relative.split("/")
    current = Handle(os.open(".", _PATH | _DIRECTORY, dir_fd=root.handle.raw))
    try:
        for component in parts[:-1]:
            check_cancel(cancel)
            try:
                child = Handle(os.open(component, _PATH, dir_fd=current.raw))
            except OSError as exc:
                raise os_error(exc) from None
            try:
                info = _fstat(child)
                _check_component(root, child.raw, info)
                if not stat.S_ISDIR(info.st_mode):
                    raise ToolError("workspace_not_found", "Workspace object was not found")
            except BaseException:
                child.close()
                raise
            current.close()
            current = child
        return current, (parts[-1] if parts else ".")
    except BaseException:
        current.close()
        raise


def _reopen(handle: Handle, flags: int) -> Handle:
    """A readable descriptor of the very object `handle` refers to. /proc/self/fd/N is a magic
    link to that object, so it is followed (never O_NOFOLLOW here) and cannot be redirected."""
    try:
        return Handle(os.open(f"/proc/self/fd/{handle.raw}", flags | _CLOEXEC))
    except OSError as exc:
        raise os_error(exc) from None


def _open(
    root: Root, path: str, directory: bool, cancel: threading.Event, *, metadata_only: bool = False
) -> tuple[Handle, str, os.stat_result]:
    """Authorised descriptor of `path` (readable unless metadata_only), its canonical relative
    spelling and its metadata. Same refusals and codes as windows._open."""
    check_cancel(cancel)
    _root_live(root)
    relative = _path(path, allow_root=directory)
    parent, leaf = walk_parent(root, relative, cancel)
    try:
        try:
            located = Handle(os.open(leaf, _PATH, dir_fd=parent.raw))
        except OSError as exc:
            raise os_error(exc) from None
    finally:
        parent.close()
    handle = located
    try:
        info = _fstat(located)
        _check_component(root, located.raw, info)
        is_directory = stat.S_ISDIR(info.st_mode)
        if not (is_directory or stat.S_ISREG(info.st_mode)):
            raise ToolError("workspace_path_blocked", "Only ordinary files and folders are allowed")
        if is_directory != directory:
            raise ToolError("workspace_wrong_type", "Choose the tool matching the object type")
        if not directory and info.st_nlink > 1:
            raise ToolError("workspace_path_blocked", "Hard-linked workspace files are refused")
        if not metadata_only:
            handle = _reopen(located, os.O_RDONLY | (_DIRECTORY if directory else 0))
            located.close()
            if _identity(_fstat(handle)) != _identity(info):
                raise ToolError("workspace_file_changed", "Workspace object changed while opening")
        _root_live(root)
        return handle, relative, info
    except BaseException:
        handle.close()
        if handle is not located:
            located.close()
        raise


def _seek(handle: Handle, offset: int) -> None:
    try:
        os.lseek(handle.raw, offset, os.SEEK_SET)
    except OSError as exc:
        raise os_error(exc) from None


def read_chunk(handle: Handle, count: int = CHUNK_BYTES) -> bytes:
    if not 0 < count <= CHUNK_BYTES:
        raise ValueError("Invalid internal chunk bound")
    try:
        return os.read(handle.raw, count)
    except OSError as exc:
        raise os_error(exc) from None


def read(
    root: Root, args: WorkspaceReadArgs, call_id: str, cancel: threading.Event
) -> WorkspaceReadResult:
    handle, canonical, before = _open(root, args.path, False, cancel)
    try:
        size = before.st_size
        metadata_version = _version(before)
        if size > MAX_FILE_BYTES:
            raise ToolError("workspace_limit", "Workspace file exceeds 1 MiB (file_limit)")
        # One pass into a bounded buffer: the version and the observation come from the same
        # bytes, since no share mode keeps a writer out between two passes (D124).
        file_digest = hashlib.sha256(metadata_version.encode())
        content = bytearray()
        while True:
            check_cancel(cancel)
            chunk = read_chunk(handle)
            if not chunk:
                break
            content.extend(chunk)
            if len(content) > MAX_FILE_BYTES:
                raise ToolError("workspace_limit", "Workspace file exceeds 1 MiB (file_limit)")
            file_digest.update(chunk)
        if len(content) != size:
            raise ToolError(
                "workspace_file_changed", "Workspace file changed while reading; discard the range"
            )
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
        head = bytes(content[:4])
        if head.startswith((b"\xff\xfe", b"\xfe\xff", b"\x00\x00\xfe\xff")):
            raise ToolError("workspace_encoding", "Workspace reads require strict UTF-8")
        bom = head.startswith(b"\xef\xbb\xbf")
        start = 3 if bom and args.offset == 0 else args.offset
        if bom and 0 < args.offset < 3:
            raise ToolError("workspace_invalid_offset", "Offset is inside the UTF-8 BOM")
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
        chars: list[str] = []
        escaped = 0
        end = start
        stop = False
        first_chunk = True
        digest = hashlib.sha256()
        position = start
        while not stop:
            check_cancel(cancel)
            chunk = bytes(content[position : position + CHUNK_BYTES])
            position += len(chunk)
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
        if _version(_fstat(handle)) != metadata_version:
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


def _names(handle: Handle, cancel: threading.Event) -> tuple[list[str], bool]:
    """At most MAX_SCANNED_ENTRIES names, sorted; True if the directory holds more."""
    names: list[str] = []
    try:
        with os.scandir(handle.raw) as scan:
            for entry in scan:
                check_cancel(cancel)
                if len(names) == MAX_SCANNED_ENTRIES:
                    return sorted(names), True
                names.append(entry.name)
    except OSError as exc:
        raise os_error(exc) from None
    return sorted(names), False


def list_directory(
    root: Root, args: WorkspaceListArgs, call_id: str, cancel: threading.Event
) -> WorkspaceListResult:
    handle, canonical, _ = _open(root, args.path, True, cancel)
    try:
        result = WorkspaceListResult(
            path=canonical, entries=[], complete=True, scanned_entries=0, blocked_count=0
        )
        names, more = _names(handle, cancel)
        for name in names:
            check_cancel(cancel)
            result.scanned_entries += 1
            path = name if canonical == "." else canonical + "/" + name
            try:
                path_bytes = len(path.encode("utf-8"))
            except UnicodeEncodeError:
                result.blocked_count += 1
                continue
            if "\\" in name:  # One name on disk; two components to the model. Never shown.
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
            directory = False
            size: int | None = None
            try:
                try:
                    mode = os.stat(name, dir_fd=handle.raw, follow_symlinks=False).st_mode
                except OSError as exc:
                    raise os_error(exc) from None
                if stat.S_ISLNK(mode):
                    raise ToolError("workspace_path_blocked", _LINK)
                directory = stat.S_ISDIR(mode)
                child, path, child_info = _open(root, path, directory, cancel, metadata_only=True)
                try:
                    if not directory:
                        size = child_info.st_size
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
        if more and result.complete:
            result.complete, result.limit_reason = False, "scan_limit"
        check_cancel(cancel)
        _root_live(root)
        if observation_bytes(call_id, "workspace.list", result) > MAX_OBSERVATION_BYTES:
            raise ToolError(
                "workspace_limit", "Workspace observation exceeds budget (result_limit)"
            )
        return result
    finally:
        handle.close()


FIND_FILES = 2_000
FIND_BYTES = 32 * MAX_FILE_BYTES
FIND_RESULTS = 20


FIND_START = 400


def _starts(head: bytes) -> str | None:
    """The beginning of a text file, so that a short note need not be read in a second call."""
    try:
        text = codecs.getincrementaldecoder("utf-8")("strict").decode(head)
    except UnicodeDecodeError:
        return None
    return None if "\x00" in text or not text.strip() else text


def find(root: Root, args: WorkspaceFindArgs, cancel: threading.Event) -> WorkspaceFindResult:
    """Files whose name or text has the words. Every object is opened by the same checks as `read`
    and `list`; what they refuse is skipped, and `complete` is then false. Hidden folders
    and links are never searched and do not count as skipped."""
    wanted = args.words.casefold()
    names: list[WorkspaceFound] = []
    texts: list[WorkspaceFound] = []
    folders, files, budget, complete = ["."], 0, FIND_BYTES, True
    while folders:
        folder = folders.pop(0)
        try:
            handle, _, _ = _open(root, folder, True, cancel)
        except ToolError:
            complete = False
            continue
        try:
            entries, more = _names(handle, cancel)
        finally:
            handle.close()
        complete = complete and not more
        for name in entries:
            check_cancel(cancel)
            if name.startswith("."):
                continue
            if "\\" in name:
                complete = False
                continue
            path = name if folder == "." else f"{folder}/{name}"
            files += 1
            if files > FIND_FILES or len(names) + len(texts) >= FIND_RESULTS:
                return WorkspaceFindResult(words=args.words, found=names + texts, complete=False)
            try:
                item, path, info = _open(root, path, False, cancel)
            except ToolError as exc:
                if exc.code == "workspace_wrong_type":
                    folders.append(path)
                    if wanted in name.casefold():
                        names.append(WorkspaceFound(path=path + "/"))
                elif str(exc) != _LINK:  # Links are never followed; the rest was not looked at.
                    complete = False
                continue
            try:
                if wanted in name.casefold():
                    head = read_chunk(item, FIND_START)
                    starts = _starts(head)
                    whole = starts is not None and info.st_size == len(head)
                    names.append(WorkspaceFound(path=path, starts=starts, whole=whole))
                    continue
                if info.st_size > MAX_FILE_BYTES or info.st_size > budget:
                    complete = False
                    continue
                budget -= info.st_size
                content = bytearray()
                while len(content) <= MAX_FILE_BYTES and (chunk := read_chunk(item)):
                    content.extend(chunk)
            finally:
                item.close()
            try:
                text = content.decode("utf-8")
            except UnicodeDecodeError:
                continue
            if "\x00" not in text and wanted in text.casefold():
                hit = next((x for x in text.splitlines() if wanted in x.casefold()), "")
                texts.append(WorkspaceFound(path=path, line=hit.strip()[:200]))
    _root_live(root)
    return WorkspaceFindResult(words=args.words, found=names + texts, complete=complete)


@lru_cache(maxsize=1)
def libc_renameat2() -> Any:
    """glibc's renameat2 (2.28+). AttributeError if absent: the write grant then refuses."""
    import ctypes

    function = ctypes.CDLL(None, use_errno=True).renameat2
    function.argtypes = [
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_uint,
    ]
    function.restype = ctypes.c_int
    return function


RENAME_NOREPLACE = 1
RENAME_EXCHANGE = 2


def renameat2(
    source_dir: int, source: str, destination_dir: int, destination: str, flags: int
) -> None:
    """renameat2(2); raises OSError with the kernel's errno."""
    import ctypes

    function = libc_renameat2()
    if (
        function(source_dir, os.fsencode(source), destination_dir, os.fsencode(destination), flags)
        != 0
    ):
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


def file_info(handle: Handle) -> os.stat_result:
    return _fstat(handle)
