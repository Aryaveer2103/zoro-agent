"""The kernel's own messages about folders (inotify, Linux). Only the standard library."""

import contextlib
import ctypes
import os
import struct

_NONBLOCK, _CLOEXEC = 0o4000, 0o2000000
_CLOSE_WRITE, _MOVED_FROM, _MOVED_TO, _CREATE, _DELETE = 0x8, 0x40, 0x80, 0x100, 0x200
_LOST, _GONE = 0x4000, 0x8000  # Events were dropped; the watched folder went away.
_WATCHED = _CLOSE_WRITE | _MOVED_FROM | _MOVED_TO | _CREATE | _DELETE | 0x01000000  # Folder only.
_EVENT = struct.Struct("iIII")


class Folders:
    """The kernel tells when a folder changes (inotify). Nothing is polled."""

    def __init__(self) -> None:
        self._libc = ctypes.CDLL(None, use_errno=True)
        self.fd = int(self._libc.inotify_init1(_NONBLOCK | _CLOEXEC))
        if self.fd < 0:
            raise OSError(ctypes.get_errno(), "inotify is not available")
        self._watched: dict[int, str] = {}

    def watch(self, wanted: set[str]) -> None:
        for number, path in list(self._watched.items()):
            if path not in wanted:
                self._libc.inotify_rm_watch(self.fd, number)
                del self._watched[number]
        for path in wanted - set(self._watched.values()):
            number = int(self._libc.inotify_add_watch(self.fd, os.fsencode(path), _WATCHED))
            if number >= 0:
                self._watched[number] = path

    def missing(self, wanted: set[str]) -> bool:
        return bool(wanted - set(self._watched.values()))

    def changed(self) -> dict[str, set[str]]:
        """Folder -> names. An empty set: look at the whole folder again."""
        out: dict[str, set[str]] = {}
        with contextlib.suppress(BlockingIOError):
            while True:
                data, at = os.read(self.fd, 65536), 0
                while at < len(data):
                    number, mask, _, size = _EVENT.unpack_from(data, at)
                    name = data[at + _EVENT.size : at + _EVENT.size + size].rstrip(b"\0")
                    at += _EVENT.size + size
                    if mask & _LOST:
                        out.update({path: set() for path in self._watched.values()})
                    elif mask & _GONE:
                        path = self._watched.pop(number, None)
                        if path is not None:
                            out[path] = set()
                    elif number in self._watched:
                        out.setdefault(self._watched[number], set()).add(os.fsdecode(name))
        return out

    def close(self) -> None:
        os.close(self.fd)
