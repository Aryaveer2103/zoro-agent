"""Windows, focus and screen layout from the Wayland compositor (D141): Hyprland and Sway.

Both answer on a private Unix socket of the running session; no helper program is started. All
rectangles are in the compositor's layout coordinates (logical pixels). Which reply fields matter
and Hyprland's two focus commands were learnt from agent-sh/computer-use-linux (MIT, Avi Fenesh).
"""

import json
import os
import socket
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from zoro.desktop.backend import DesktopError
from zoro.desktop.geometry import Monitor, Rect, contains

_AF_UNIX: int = getattr(socket, "AF_UNIX", 1)
_TIMEOUT_S = 2.0
_MAX_REPLY = 8_000_000


@dataclass(frozen=True)
class Window:
    id: int
    title: str
    pid: int
    rect: Rect  # The app's own surface, without the compositor's border.
    focused: bool
    floating: bool
    visible: bool


class Compositor(Protocol):
    def windows(self) -> list[Window]: ...  # Focused first.
    def focus(self, window: int) -> None: ...
    def monitors(self) -> list[Monitor]: ...
    def overlays(self) -> list[Rect]: ...  # Bars, launchers and notifications above windows.
    def pointer(self) -> tuple[int, int] | None: ...  # None: this compositor does not say.


def covering(windows: list[Window], overlays: list[Rect], x: int, y: int) -> int | None:
    """The one window that surely receives a click here; None when nobody or nobody surely does."""
    if any(contains(rect, x, y) for rect in overlays):
        return None
    here = [w for w in windows if w.visible and contains(w.rect, x, y)]
    top = [w for w in here if w.floating] or here
    return top[0].id if len(top) == 1 else None


def _unavailable() -> DesktopError:
    return DesktopError("desktop_unavailable", "The compositor did not answer")


def _connect(path: Path) -> socket.socket:
    connection = socket.socket(_AF_UNIX, socket.SOCK_STREAM)
    connection.settimeout(_TIMEOUT_S)
    try:
        connection.connect(str(path))
    except OSError:
        connection.close()
        raise _unavailable() from None
    return connection


def _rect(row: Any) -> Rect:
    x, y = int(row["x"]), int(row["y"])
    return x, y, x + int(row["width"]), y + int(row["height"])


class Hyprland:
    def __init__(self, path: Path):
        self._path = path

    def _ask(self, command: str) -> str:
        with _connect(self._path) as connection:
            try:
                connection.sendall(command.encode())
                parts, size = [], 0
                while chunk := connection.recv(65536):
                    size += len(chunk)
                    if size > _MAX_REPLY:
                        raise _unavailable()
                    parts.append(chunk)
            except OSError:
                raise _unavailable() from None
        return b"".join(parts).decode("utf-8", "replace")

    def _json(self, command: str) -> Any:
        try:
            return json.loads(self._ask(f"j/{command}"))
        except ValueError:
            raise _unavailable() from None

    @staticmethod
    def parse_clients(rows: Any, active: int | None) -> list[Window]:
        kept = [r for r in rows if r.get("mapped", True) and not r.get("hidden", False)]
        kept.sort(key=lambda r: int(r.get("focusHistoryID", 1 << 30)))
        found = []
        for row in kept:
            (x, y), (width, height) = row["at"], row["size"]
            address = int(row["address"], 16)
            found.append(
                Window(
                    address,
                    str(row.get("title", "")),
                    int(row["pid"]),
                    (int(x), int(y), int(x) + int(width), int(y) + int(height)),
                    focused=address == active,
                    floating=bool(row.get("floating", False)),
                    visible=bool(row.get("visible", False)),
                )
            )
        return sorted(found, key=lambda w: not w.focused)

    def windows(self) -> list[Window]:
        front = self._json("activewindow")
        active = int(front["address"], 16) if isinstance(front, dict) and front else None
        return self.parse_clients(self._json("clients"), active)

    def focus(self, window: int) -> None:
        # Current versions take a Lua dispatcher, older ones a plain word; the wrong one is
        # answered with an error and does nothing. The caller checks what is in front after.
        target = f"address:{window:#x}"
        if self._ask(f'dispatch hl.dsp.focus({{ window = "{target}" }})').strip() != "ok":
            self._ask(f"dispatch focuswindow {target}")

    def monitors(self) -> list[Monitor]:
        found = []
        for index, row in enumerate(self._json("monitors")):
            scale = float(row.get("scale", 1)) or 1.0
            width, height = round(row["width"] / scale), round(row["height"] / scale)
            if int(row.get("transform", 0)) % 2:
                width, height = height, width
            x, y = int(row["x"]), int(row["y"])
            found.append(
                Monitor(index, (x, y, x + width, y + height), round(96 * scale), (x, y) == (0, 0))
            )
        return found

    def overlays(self) -> list[Rect]:
        found = []
        for monitor in self._json("layers").values():
            for level in ("2", "3"):  # top and overlay
                for row in monitor.get("levels", {}).get(level, []):
                    found.append((row["x"], row["y"], row["x"] + row["w"], row["y"] + row["h"]))
        return found

    def pointer(self) -> tuple[int, int] | None:
        at = self._json("cursorpos")
        return int(at["x"]), int(at["y"])


class Sway:
    _MAGIC = b"i3-ipc"
    _RUN, _OUTPUTS, _TREE = 0, 3, 4

    def __init__(self, path: Path):
        self._path = path

    def _ask(self, kind: int, payload: str = "") -> Any:
        data = payload.encode()
        with _connect(self._path) as connection:
            try:
                connection.sendall(self._MAGIC + struct.pack("=II", len(data), kind) + data)
                size, _ = struct.unpack("=II", self._read(connection, 14)[6:])
                if size > _MAX_REPLY:
                    raise _unavailable()
                return json.loads(self._read(connection, size))
            except (OSError, ValueError, struct.error):
                raise _unavailable() from None

    @staticmethod
    def _read(connection: socket.socket, size: int) -> bytes:
        parts = bytearray()
        while len(parts) < size:
            chunk = connection.recv(size - len(parts))
            if not chunk:
                raise OSError("closed")
            parts += chunk
        return bytes(parts)

    @staticmethod
    def parse_tree(tree: Any) -> list[Window]:
        found: list[Window] = []

        def walk(node: Any, floating: bool) -> None:
            if node.get("type") == "output" and node.get("name") == "__i3":
                return  # The scratchpad: nothing there is on screen.
            floating = floating or node.get("type") == "floating_con"
            if node.get("pid") and not node.get("nodes") and "rect" in node:
                x, y, _, _ = _rect(node["rect"])
                inner = node.get("window_rect") or {}
                if inner.get("width"):
                    left, top = x + int(inner["x"]), y + int(inner["y"])
                    rect = (left, top, left + int(inner["width"]), top + int(inner["height"]))
                else:
                    rect = _rect(node["rect"])
                found.append(
                    Window(
                        int(node["id"]),
                        str(node.get("name") or ""),
                        int(node["pid"]),
                        rect,
                        focused=bool(node.get("focused")),
                        floating=floating,
                        visible=bool(node.get("visible")),
                    )
                )
                return
            for child in node.get("nodes", []):
                walk(child, floating)
            for child in node.get("floating_nodes", []):
                walk(child, True)

        walk(tree, False)
        return sorted(found, key=lambda w: not w.focused)

    def windows(self) -> list[Window]:
        return self.parse_tree(self._ask(self._TREE))

    def focus(self, window: int) -> None:
        self._ask(self._RUN, f"[con_id={window}] focus")

    def _outputs(self) -> list[Any]:
        return [o for o in self._ask(self._OUTPUTS) if o.get("active")]

    def monitors(self) -> list[Monitor]:
        return [
            Monitor(
                index,
                _rect(row["rect"]),
                round(96 * float(row.get("scale") or 1)),
                (row["rect"]["x"], row["rect"]["y"]) == (0, 0),
            )
            for index, row in enumerate(self._outputs())
        ]

    def overlays(self) -> list[Rect]:
        found = []
        for output in self._outputs():
            left, top = int(output["rect"]["x"]), int(output["rect"]["y"])
            for layer in output.get("layer_shell_surfaces", []):
                if layer.get("layer") in ("top", "overlay"):
                    x, y, right, bottom = _rect(layer["extent"])
                    found.append((left + x, top + y, left + right, top + bottom))
        return found

    def pointer(self) -> tuple[int, int] | None:
        return None


def detect() -> Compositor:
    runtime = os.environ.get("XDG_RUNTIME_DIR", "")
    signature = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE", "")
    if signature and "/" not in signature and runtime:
        return Hyprland(Path(runtime) / "hypr" / signature / ".socket.sock")
    if sway := os.environ.get("SWAYSOCK"):
        return Sway(Path(sway))
    raise DesktopError(
        "desktop_unavailable", "Desktop control on Linux needs Hyprland or Sway for now"
    )
