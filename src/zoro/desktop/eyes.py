"""Eyes that wake on change (D209). The compositor hands over the next picture of one window only
when something in it was drawn anew, so waiting costs nothing and nothing is asked again and again.
Used only from right before a click in a picture until its effect was seen, never all the time.

Protocols: ext-foreign-toplevel-list, ext-image-capture-source, ext-image-copy-capture. The pointer
is not painted into the pictures. Everything stays in this program's memory."""

import mmap
import os
import socket
import struct
import time

from zoro.desktop.backend import DesktopError
from zoro.desktop.geometry import Rect
from zoro.desktop.wayland import _Client, _message

_LIST = "ext_foreign_toplevel_list_v1"
_SOURCES = "ext_foreign_toplevel_image_capture_source_manager_v1"
_CAPTURE = "ext_image_copy_capture_manager_v1"
_TILE = 32  # Points. Changes are told apart in squares of this size.
_MOVING = 4  # A square that changed in so many pictures in a row is a video or a spinner.
# wl_shm format -> where red, green and blue are in its four bytes.
_FORMATS = {0: (2, 1, 0), 1: (2, 1, 0), 0x34324258: (0, 1, 2), 0x34324241: (0, 1, 2)}
_MOST = 64 * 1024 * 1024

type Tile = tuple[int, int]


class Eyes:
    def __init__(self, handle: str):
        self._client = _Client()
        self._memory: mmap.mmap | None = None
        try:
            shm = self._client.bind("wl_shm", "shared pictures")
            sources = self._client.bind(_SOURCES, "pictures of one window")
            capture = self._client.bind(_CAPTURE, "pictures on change")
            self._client.bind(_LIST, "list of windows")
            self._client.roundtrip()
            window = next(
                (
                    o
                    for (o, kind), b in self._client.seen.items()
                    if kind == 4 and _text(b) == handle
                ),
                None,
            )
            if window is None or window < 0xFF000000:
                raise DesktopError("desktop_element_gone", "The window is gone")
            source, self._session = self._client.new_id(), self._client.new_id()
            self._client.send(_message(sources, 0, source, window))
            self._client.send(_message(capture, 0, self._session, source, 0))
            self._formats: list[int] = []
            self._size = (0, 0)
            self._read(lambda target, kind: target == self._session and kind == 4, 1.0)
            self._buffer = self._share(shm)
            self.before = self._picture(first=True, seconds=1.0)
        except BaseException:
            self.close()
            raise
        if self.before is None:
            self.close()
            raise DesktopError("desktop_action_failed", "The window gave no picture")

    def close(self) -> None:
        self._client.close()
        if self._memory is not None:
            self._memory.close()
            self._memory = None

    @property
    def size(self) -> tuple[int, int]:
        return self._size

    def _share(self, shm: int) -> int:
        width, height = self._size
        kind = next((f for f in self._formats if f in _FORMATS), None)
        size = width * height * 4
        if kind is None or not 0 < size <= _MOST:
            raise DesktopError("desktop_unavailable", "The pictures have an unknown form")
        self._order = _FORMATS[kind]
        make = getattr(os, "memfd_create")  # noqa: B009  # Absent from Windows type stubs.
        file = make("zoro-eyes")
        try:
            os.truncate(file, size)
            self._memory = mmap.mmap(file, size)
            pool, buffer = self._client.new_id(), self._client.new_id()
            send = getattr(socket, "send_fds")  # noqa: B009
            send(self._client._socket, [_message(shm, 0, pool, size)], [file])
        finally:
            os.close(file)
        self._client.send(_message(pool, 0, buffer, 0, width, height, width * 4, kind))
        return buffer

    def _read(self, done: "object", seconds: float) -> bool:
        """Take events until `done(target, kind)`. False: nothing came in time."""
        assert callable(done)
        end = time.monotonic() + seconds
        while (left := end - time.monotonic()) > 0:
            self._client._socket.settimeout(left)
            try:
                target, kind, body = self._client._next()
            except TimeoutError:
                return False
            finally:
                self._client._socket.settimeout(2.0)
            if target == 1 and kind == 0:
                raise OSError("protocol error")
            if target == self._session and kind == 0:
                self._size = struct.unpack_from("=II", body)
            elif target == self._session and kind == 1:
                self._formats.append(struct.unpack_from("=I", body)[0])
            elif target == self._session and kind == 5:
                raise DesktopError("desktop_element_gone", "The window is gone")
            if done(target, kind):
                return True
        return False

    def _picture(self, *, first: bool = False, seconds: float) -> bytes | None:
        """The next picture that differs from the last one, or None when nothing was drawn."""
        assert self._memory is not None
        if first or self._frame is None:
            self._frame = self._client.new_id()
            self._client.send(_message(self._session, 0, self._frame))
            self._client.send(_message(self._frame, 1, self._buffer))
            if first:
                self._client.send(_message(self._frame, 2, 0, 0, *self._size))
            self._client.send(_message(self._frame, 3))
        frame, failed = self._frame, [False]

        def over(target: int, kind: int) -> bool:
            failed[0] = failed[0] or (target == frame and kind == 4)
            return target == frame and kind in (3, 4)

        if not self._read(over, seconds):
            return None  # It stays asked for: the next change is not missed.
        self._client.send(_message(frame, 0))
        self._frame = None
        if failed[0]:  # Mostly another size now.
            raise DesktopError("desktop_element_moved", "The window changed its size")
        return self._memory[:]

    _frame: int | None = None

    def change(self, patience: float = 0.6, rest: float = 0.15, most: float = 2.0) -> Rect | None:
        """Where the window looks different once it has come to rest, in points of the picture.
        None: nothing happened for `patience` seconds. What never rests is left out."""
        began = last = time.monotonic()
        assert self.before is not None
        previous, runs, moving = self.before, dict[Tile, int](), set[Tile]()
        self.now = previous
        while (now := time.monotonic()) - began < most:
            waiting = self.now is self.before
            left = patience - (now - began) if waiting else rest - (now - last)
            if left <= 0:
                break
            picture = self._picture(seconds=left)
            if picture is None:
                break
            fresh = tiles(previous, picture, self._size)
            runs = {t: runs.get(t, 0) + 1 for t in fresh}
            moving |= {t for t, many in runs.items() if many >= _MOVING}
            previous = self.now = picture
            if fresh - moving:
                last = time.monotonic()
        changed = tiles(self.before, self.now, self._size) - moving
        if not changed:
            return None
        columns, rows = [c for c, _ in changed], [r for _, r in changed]
        width, height = self._size
        return (
            min(columns) * _TILE,
            min(rows) * _TILE,
            min(width, (max(columns) + 1) * _TILE),
            min(height, (max(rows) + 1) * _TILE),
        )

    def cut(self, rect: Rect) -> tuple[int, int, bytes]:
        """That part of the newest picture, sharp, three bytes for each point."""
        left, top, right, bottom = rect
        width = self._size[0]
        rows = []
        for y in range(top, bottom):
            row = self.now[(y * width + left) * 4 : (y * width + right) * 4]
            out = bytearray(3 * (right - left))
            for place, colour in enumerate(self._order):
                out[place::3] = row[colour::4]
            rows.append(bytes(out))
        return right - left, bottom - top, b"".join(rows)

    now: bytes = b""


def _text(body: bytes) -> str:
    size = struct.unpack_from("=I", body)[0] if len(body) >= 4 else 0
    return body[4 : 4 + max(0, size - 1)].decode("utf-8", "replace")


def tiles(before: bytes, now: bytes, size: tuple[int, int]) -> set[Tile]:
    """The squares that are not the same in both pictures."""
    width, height = size
    found: set[Tile] = set()
    line, wide = width * 4, _TILE * 4
    for y in range(height):
        start = y * line
        if before[start : start + line] == now[start : start + line]:
            continue
        for column in range((width + _TILE - 1) // _TILE):
            a, b = start + column * wide, start + min(line, (column + 1) * wide)
            if (column, y // _TILE) not in found and before[a:b] != now[a:b]:
                found.add((column, y // _TILE))
    return found
