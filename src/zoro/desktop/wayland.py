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
_IDLE = "ext_idle_notifier_v1"
BUTTONS = {"left": 0x110, "right": 0x111}
_WHEEL = 15.0  # What one notch of a common wheel moves.
_STEP_S = 0.01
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
        self.versions: dict[str, int] = {}
        self.latest: dict[int, int] = {}  # The kind of the last event of each object.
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

    def bind(self, interface: str, missing: str, version: int = 1) -> int:
        if not self.globals:
            self.send(_message(_DISPLAY, 1, self.registry))
            self.roundtrip()
        name = self.globals.get(interface)
        if name is None:
            raise DesktopError("desktop_unavailable", f"This compositor offers no {missing}")
        bound = self.new_id()
        version = min(version, self.versions.get(interface, 1))
        self.send(_message(self.registry, 0, name, interface, version, bound))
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
                self.versions[interface] = struct.unpack_from("=I", body, len(body) - 4)[0]
                if interface == "wl_output":
                    self._screens.append(name)
            else:
                self.seen[target, opcode] = body
                self.latest[target] = opcode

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


class _Mouse:
    """A virtual pointer that never goes on when it is not where it should be."""

    def __init__(self, layout: Rect, at: Callable[[], tuple[int, int] | None]):
        self._layout, self._at = layout, at
        self._client = _Client()
        try:
            manager = self._client.bind(_POINTERS, "virtual pointer to click with", 2)
            self._pointer = self._client.new_id()
            self._client.send(_message(manager, 0, 0, self._pointer))
        except BaseException:
            self._client.close()
            raise

    def __enter__(self) -> "_Mouse":
        return self

    def __exit__(self, *_: object) -> None:
        self._client.close()  # Leaving takes the pointer away again.

    def _send(self, *messages: bytes) -> None:
        self._client.send(*messages, _message(self._pointer, 4))
        self._client.roundtrip()

    def move(self, x: int, y: int) -> None:
        left, top, right, bottom = self._layout
        size = (right - left, bottom - top)
        self._send(_message(self._pointer, 1, _now(), x - left, y - top, *size))

    def go(self, x: int, y: int) -> None:
        """To the point, so that the app under it knows. Then check that it is really there."""
        self.move(x, y)
        # Without a mouse in the seat, apps learn only now that a pointer exists. Hyprland then
        # says that it is at (-1, -1) and stays silent until it moves: a click would be lost and
        # still be reported as done. One pixel aside and back tells the app the real place.
        time.sleep(_SETTLE_S)
        self.move(x - 1 if x > self._layout[0] else x + 1, y)
        self.move(x, y)
        self.check(x, y)

    def check(self, x: int, y: int) -> None:
        at = self._at()
        if at is not None and (abs(at[0] - x) > 2 or abs(at[1] - y) > 2):
            raise DesktopError(
                "desktop_pointer_moved", "The mouse was moved meanwhile, so Zoro stopped"
            )

    def button(self, name: str, down: bool) -> None:
        self._send(_message(self._pointer, 2, _now(), BUTTONS[name], int(down)))

    def wheel(self, across: int, notches: int) -> None:
        """`across` 0 is up and down, 1 is sideways; more than 0 goes down or right."""
        value = int(notches * _WHEEL * 256) & 0xFFFFFFFF
        source = _message(self._pointer, 5, 0)
        if self._client.versions.get(_POINTERS, 1) >= 2:
            turn = _message(self._pointer, 7, _now(), across, value, notches & 0xFFFFFFFF)
        else:
            turn = _message(self._pointer, 3, _now(), across, value)
        self._send(source, turn)


type Where = Callable[[], tuple[int, int] | None]


def _inside(layout: Rect, *points: tuple[int, int]) -> None:
    if not all(contains(layout, *point) for point in points):
        raise DesktopError("desktop_element_offscreen", "The point is outside the screens")


def click(
    x: int,
    y: int,
    layout: Rect,
    at: Where,
    still: Callable[[], bool],
    button: str = "left",
    times: int = 1,
) -> None:
    """Move to (x, y) of the whole layout, look once more, then press and release."""
    _inside(layout, (x, y))
    try:
        with _Mouse(layout, at) as mouse:
            mouse.go(x, y)
            if not still():
                raise DesktopError("desktop_occluded", "Something came in front of it")
            for _ in range(times):
                mouse.button(button, True)
                mouse.button(button, False)
            time.sleep(_SETTLE_S)
    except OSError:
        raise DesktopError("desktop_action_failed", "The click could not be sent") from None


def scroll(
    x: int, y: int, layout: Rect, at: Where, still: Callable[[], bool], across: int, notches: int
) -> None:
    _inside(layout, (x, y))
    try:
        with _Mouse(layout, at) as mouse:
            mouse.go(x, y)
            if not still():
                raise DesktopError("desktop_occluded", "Something came in front of it")
            for _ in range(abs(notches)):
                mouse.check(x, y)
                mouse.wheel(across, 1 if notches > 0 else -1)
                time.sleep(_STEP_S)
            time.sleep(_SETTLE_S)
    except OSError:
        raise DesktopError("desktop_action_failed", "Scrolling could not be sent") from None


def drag(
    start: tuple[int, int],
    end: tuple[int, int],
    layout: Rect,
    at: Where,
    still: Callable[[], bool],
) -> None:
    """Hold, move in small steps, let go. If the person takes the mouse, it goes back to where it
    began and lets go there, so nothing lands in a wrong place."""
    _inside(layout, start, end)
    far = max(abs(end[0] - start[0]), abs(end[1] - start[1]))
    steps = min(100, max(20, far // 10))
    try:
        with _Mouse(layout, at) as mouse:
            mouse.go(*start)
            if not still():
                raise DesktopError("desktop_occluded", "Something came in front of it")
            mouse.button("left", True)
            place = start
            try:
                time.sleep(_SETTLE_S)
                for n in range(1, steps + 1):
                    mouse.check(*place)
                    place = (
                        start[0] + round((end[0] - start[0]) * n / steps),
                        start[1] + round((end[1] - start[1]) * n / steps),
                    )
                    mouse.move(*place)
                    time.sleep(_STEP_S)
                time.sleep(_SETTLE_S)
                mouse.check(*end)
            except BaseException:
                mouse.move(*start)
                raise
            finally:
                mouse.button("left", False)
            time.sleep(_SETTLE_S)
    except OSError:
        raise DesktopError("desktop_action_failed", "Dragging could not be finished") from None


class Person:
    """Whether somebody uses the mouse or the keyboard right now. The compositor tells only that,
    never which key. Zoro's own input counts too, for as long as `QUIET_S`."""

    QUIET_S = 0.4

    def __init__(self) -> None:
        self._client = _Client()
        try:
            seat = self._client.bind("wl_seat", "input seat")
            manager = self._client.bind(_IDLE, "way to see whether somebody is typing", 2)
            self._note = self._client.new_id()
            # The second one also ends while a video keeps the screen awake.
            kind = 2 if self._client.versions[_IDLE] >= 2 else 1
            quiet = int(self.QUIET_S * 1000)
            self._client.send(_message(manager, kind, self._note, quiet, seat))
            self._client.roundtrip()
        except BaseException:
            self._client.close()
            raise

    def quiet(self, seconds: float) -> bool:
        """Wait until nobody has touched anything for a moment, at most `seconds`."""
        end = time.monotonic() + seconds
        while True:
            self._client.roundtrip()
            if self._client.latest.get(self._note) == 0:
                return True
            if time.monotonic() >= end:
                return False
            time.sleep(0.03)

    def close(self) -> None:
        self._client.close()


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
