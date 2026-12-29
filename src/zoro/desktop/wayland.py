"""One click, or a few keys, through the compositor's virtual input protocols (D141).

A tiny Wayland client for `zwlr_virtual_pointer_manager_v1` and `zwp_virtual_keyboard_manager_v1`.
No /dev/uinput, no root, no extra program, and typed text never appears in a process list. Hyprland,
Sway and other wlroots compositors offer both. The one-key-per-character keymap is wtype's idea.
"""

import os
import socket
import struct
import tempfile
import time
import unicodedata
from collections.abc import Callable
from pathlib import Path

from zoro.desktop.backend import DesktopError
from zoro.desktop.geometry import Rect, contains

_AF_UNIX: int = getattr(socket, "AF_UNIX", 1)
_POINTERS = "zwlr_virtual_pointer_manager_v1"
_KEYBOARDS = "zwp_virtual_keyboard_manager_v1"
_DISPLAY = 1
_LEFT = 0x110
_SETTLE_S = 0.08
_KEY_SETTLE_S = 0.03


def _message(target: int, opcode: int, *values: int | str) -> bytes:
    body = b""
    for value in values:
        if isinstance(value, str):
            raw = value.encode() + b"\0"
            body += struct.pack("=I", len(raw)) + raw + b"\0" * (-len(raw) % 4)
        else:
            body += struct.pack("=I", value)
    return struct.pack("=II", target, (8 + len(body)) << 16 | opcode) + body


class _Client:
    def __init__(self) -> None:
        display = os.environ.get("WAYLAND_DISPLAY", "")
        runtime = os.environ.get("XDG_RUNTIME_DIR", "")
        if not display or not runtime:
            raise DesktopError("desktop_unavailable", "No Wayland session is running")
        self._socket = socket.socket(_AF_UNIX, socket.SOCK_STREAM)
        self._socket.settimeout(2.0)
        self._pending = b""
        self._last_id = _DISPLAY
        self.registry = self.new_id()
        self.globals: dict[str, int] = {}
        self._screens: list[int] = []
        self.seen: dict[tuple[int, int], bytes] = {}  # The last event of each kind.
        try:
            self._socket.connect(str(Path(runtime) / display))
        except OSError:
            self._socket.close()
            raise DesktopError("desktop_unavailable", "The Wayland session is closed") from None

    def close(self) -> None:
        self._socket.close()

    def new_id(self) -> int:
        """The protocol wants object numbers handed out one after another."""
        self._last_id += 1
        return self._last_id

    def send(self, *messages: bytes) -> None:
        self._socket.sendall(b"".join(messages))

    def bind(self, interface: str, missing: str) -> int:
        if not self.globals:
            self.send(_message(_DISPLAY, 1, self.registry))
            self.roundtrip()
        name = self.globals.get(interface)
        if name is None:
            raise DesktopError("desktop_unavailable", f"This compositor offers no {missing}")
        bound = self.new_id()
        self.send(_message(self.registry, 0, name, interface, 1, bound))
        return bound

    def outputs(self) -> dict[tuple[int, int], int]:
        """Every screen by the position of its top left corner in the layout."""
        bound = []
        for name in self._screens:
            bound.append(self.new_id())
            self.send(_message(self.registry, 0, name, "wl_output", 1, bound[-1]))
        self.roundtrip()
        places = {o: self.seen[o, 0] for o in bound if (o, 0) in self.seen}
        return {(p[0], p[1]): o for o, b in places.items() if (p := struct.unpack_from("=ii", b))}

    def send_file(self, message: bytes, content: bytes) -> None:
        """One message that carries an open file. The file has no name in any folder."""
        with tempfile.TemporaryFile() as handle:
            handle.write(content)
            handle.flush()
            send = getattr(socket, "send_fds")  # noqa: B009  # Absent from Windows type stubs.
            send(self._socket, [message], [handle.fileno()])

    def roundtrip(self) -> None:
        """Wait until the compositor has handled everything sent so far."""
        callback = self.new_id()
        self.send(_message(_DISPLAY, 0, callback))
        while True:
            target, opcode, body = self._next()
            if target == callback:
                return
            if target == _DISPLAY and opcode == 0:
                raise OSError("protocol error")
            if target == self.registry and opcode == 0:
                name, size = struct.unpack_from("=II", body)
                interface = body[8 : 8 + size - 1].decode("ascii", "replace")
                self.globals[interface] = name
                if interface == "wl_output":
                    self._screens.append(name)
            else:
                self.seen[target, opcode] = body

    def _next(self) -> tuple[int, int, bytes]:
        def need(size: int) -> None:
            while len(self._pending) < size:
                chunk = self._socket.recv(65536)
                if not chunk:
                    raise OSError("closed")
                self._pending += chunk

        need(8)
        target, word = struct.unpack_from("=II", self._pending)
        size = word >> 16
        need(size)
        body, self._pending = self._pending[8:size], self._pending[size:]
        return target, word & 0xFFFF, body


def _now() -> int:
    return int(time.monotonic() * 1000) & 0xFFFFFFFF


def click(x: int, y: int, layout: Rect, arrived: Callable[[], bool]) -> None:
    """Move to (x, y) of the whole layout, ask `arrived`, then press and release once."""
    if not contains(layout, x, y):
        raise DesktopError("desktop_element_offscreen", "The point is outside the screens")
    client = _Client()
    try:
        manager = client.bind(_POINTERS, "virtual pointer to click with")
        pointer = client.new_id()
        width, height = layout[2] - layout[0], layout[3] - layout[1]

        def move(at: int) -> None:
            client.send(
                _message(pointer, 1, _now(), at - layout[0], y - layout[1], width, height),
                _message(pointer, 4),
            )
            client.roundtrip()

        client.send(_message(manager, 0, 0, pointer))
        move(x)
        # Without a mouse in the seat, apps learn only now that a pointer exists. Hyprland then
        # says that it is at (-1, -1) and stays silent until it moves: a click would be lost and
        # still be reported as done. One pixel aside and back tells the app the real place.
        time.sleep(_SETTLE_S)
        move(x - 1 if x > layout[0] else x + 1)
        move(x)
        if not arrived():
            raise DesktopError("desktop_pointer_moved", "The pointer is not on the element")
        for pressed in (1, 0):
            client.send(_message(pointer, 2, _now(), _LEFT, pressed), _message(pointer, 4))
            client.roundtrip()
        time.sleep(_SETTLE_S)  # Leaving takes the pointer away again.
    except OSError:
        raise DesktopError("desktop_action_failed", "The click could not be sent") from None
    finally:
        client.close()


def symbol(character: str) -> str:
    """The keymap's name for one character."""
    known = {"\n": "Return", "\t": "Tab", " ": "space"}
    if character in known:
        return known[character]
    if unicodedata.category(character) in ("Cc", "Cs"):
        raise DesktopError("desktop_action_failed", "The text has a character that is not a key")
    return f"U{ord(character):04X}"


def keymap(symbols: list[str]) -> bytes:
    codes = "".join(f"<K{i}> = {i + 8};\n" for i in range(1, len(symbols) + 1))
    keys = "".join(f"key <K{i}> {{[ {name} ]}};\n" for i, name in enumerate(symbols, start=1))
    return (
        "xkb_keymap {\n"
        f'xkb_keycodes "zoro" {{ minimum = 8; maximum = {len(symbols) + 9};\n{codes}}};\n'
        'xkb_types "zoro" { include "complete" };\n'
        'xkb_compatibility "zoro" { include "complete" };\n'
        f'xkb_symbols "zoro" {{\n{keys}}};\n'
        "};\n"
    ).encode() + b"\0"


def type_keys(symbols: list[str], may_go_on: Callable[[], bool]) -> None:
    """Press each key once. `may_go_on` is asked first and after every named key, because Enter or
    Tab can move the focus somewhere else."""
    distinct = list(dict.fromkeys(symbols))
    content = keymap(distinct)
    client, typed = _Client(), 0
    try:
        manager = client.bind(_KEYBOARDS, "virtual keyboard to type with")
        seat = client.bind("wl_seat", "input seat")
        keyboard = client.new_id()
        client.send(_message(manager, 0, seat, keyboard))
        # The file descriptor itself travels beside the message, not in it.
        client.send_file(_message(keyboard, 0, 1, len(content)), content)
        client.send(_message(keyboard, 2, 0, 0, 0, 0))
        client.roundtrip()
        time.sleep(_SETTLE_S)  # The app must learn the keymap, or it drops the first key.
        check = True
        for name in symbols:
            if check and not may_go_on():
                part = "; only part of the keys was typed" if typed else ""
                raise DesktopError("desktop_focus_refused", f"The focus moved{part}")
            code = distinct.index(name) + 1
            for pressed in (1, 0):
                client.send(_message(keyboard, 1, _now(), code, pressed))
                client.roundtrip()
            typed += 1
            check = not name.startswith("U") or name == "Up"
            if check:
                time.sleep(_KEY_SETTLE_S)
        time.sleep(_SETTLE_S)
    except OSError:
        raise DesktopError(
            "desktop_action_failed", "Typing failed; part of the keys may be typed"
        ) from None
    finally:
        client.close()
