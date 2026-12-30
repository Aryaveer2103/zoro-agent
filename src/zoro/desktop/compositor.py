"""Windows, focus and screen layout from the Wayland compositor (D141): Hyprland and Sway.

Both answer on a private Unix socket of the running session; no helper program is started. All
rectangles are in the compositor's layout coordinates (logical pixels). Which reply fields matter
and Hyprland's two focus commands were learnt from agent-sh/computer-use-linux (MIT, Avi Fenesh).
"""

import contextlib
import json
import os
import re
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
WORKSPACE = "zoro"  # Where Zoro opens apps that it uses in the background.


def _lua(text: str) -> str:
    """The text as a Lua string: everything but plain characters as a three-digit escape."""
    plain = b"abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 /._-:[]"
    return '"' + "".join(chr(b) if b in plain else f"\\{b:03d}" for b in text.encode()) + '"'


@dataclass(frozen=True)
class Window:
    id: int
    title: str
    pid: int
    rect: Rect  # The app's own surface, without the compositor's border.
    focused: bool
    floating: bool
    visible: bool
    app: str = ""  # Its class or app ID, as the app chose it.
    workspace: str = ""
    x11: bool = False  # Through XWayland.
    handle: str = ""  # The name under which a picture of it can be taken while it is hidden.


class Compositor(Protocol):
    def windows(self) -> list[Window]: ...  # Focused first.
    def focus(self, window: int) -> None: ...
    def monitors(self) -> list[Monitor]: ...
    def overlays(self) -> list[Rect]: ...  # Bars, launchers and notifications above windows.
    def pointer(self) -> tuple[int, int] | None: ...  # None: this compositor does not say.
    def layers(self) -> list[str]: ...  # The names of what lies above the windows.
    def locked(self) -> bool | None: ...  # None: this compositor does not say.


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
                    app=str(row.get("class", "")),
                    workspace=str((row.get("workspace") or {}).get("name", "")),
                    x11=bool(row.get("xwayland", False)),
                    handle=str(row.get("stableId", "")),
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

    def layers(self) -> list[str]:
        return [
            str(row.get("namespace", ""))
            for monitor in self._json("layers").values()
            for level in ("2", "3")
            for row in monitor.get("levels", {}).get(level, [])
        ]

    def locked(self) -> bool | None:
        try:
            said = self._json("locked")
        except DesktopError:
            return None  # Before 0.41 there is no such question.
        answer = said.get("locked") if isinstance(said, dict) else None
        return answer if isinstance(answer, bool) else None

    # Work where nobody looks (D194). The commands and their Lua forms were learnt from
    # IlyasKhallouki/hypruse (MIT, Copyright (c) 2026 Ilyas Khallouki).

    def _do(self, lua: str, plain: str) -> None:
        if self._ask(f"dispatch {lua}").strip() != "ok":
            if self._ask(f"dispatch {plain}").strip() != "ok":
                raise DesktopError(
                    "desktop_action_failed",
                    "Hyprland refused that. It cannot be done in the background now; ask the "
                    "person whether to bring the window to the front",
                )

    def key_to(self, window: int, mods: str, key: str) -> None:
        """One key to that window only. The focus does not move."""
        to = f"address:{window:#x}"
        self._do(
            f'hl.dsp.send_shortcut({{ mods = "{mods}", key = "{key}", window = "{to}" }})',
            f"sendshortcut {mods}, {key}, {to}",
        )

    def keep_drawing(self, window: int) -> None:
        """A window that nobody sees gets no frames, and its controls would go stale."""
        to = f"address:{window:#x}"
        with contextlib.suppress(DesktopError):  # Older versions: it only draws less often.
            self._do(
                f'hl.dsp.window.set_prop({{ prop = "render_unfocused", value = "1", '
                f'window = "{to}" }})',
                f"setprop {to} renderunfocused 1",
            )

    def hold_focus(self, app: str, on: bool) -> None:
        """While Zoro works in an app behind the person's own window, a dialog that the app opens
        must not catch what they are typing (D207). The rule ends with the action; versions
        without it answer with an error, and the caller looks who is in front."""
        name = "zoro-quiet-" + re.sub(r"[^A-Za-z0-9]", "-", app)
        self._ask(
            f"eval hl.window_rule({{ name = {_lua(name)}, enabled = {str(on).lower()}, "
            f"match = {{ class = {_lua(f'^({re.escape(app)})$')} }}, no_initial_focus = true, "
            'suppress_event = "activate activatefocus" })'
        )

    def open_hidden(self, command: str) -> None:
        """Start a program on Zoro's own workspace, without going there."""
        text = f"[workspace name:{WORKSPACE} silent] {command}"
        self._do(f"hl.dsp.exec_cmd({_lua(text)})", f"exec {text}")

    # Keys that Zoro adds while it runs (D226).

    def binds(self) -> Any:
        return self._json("binds")

    def bind(self, held: list[str], key: str, command: str, note: str) -> bool:
        lua = (
            f"eval hl.bind({_lua(' + '.join([*held, key]))}, hl.dsp.exec_cmd({_lua(command)}), "
            f"{{ description = {_lua(note)} }})"
        )
        if self._ask(lua).strip() == "ok":
            return True
        plain = f"keyword bindd {' '.join(held)},{key},{note},exec,{command}"
        return self._ask(plain).strip() == "ok"

    def unbind(self, held: list[str], key: str) -> None:
        if self._ask(f"eval hl.unbind({_lua(' + '.join([*held, key]))})").strip() != "ok":
            self._ask(f"keyword unbind {' '.join(held)},{key}")

    def events(self) -> socket.socket:
        connection = _connect(self._path.with_name(".socket2.sock"))
        connection.settimeout(None)
        return connection

    def layout(self) -> str:
        keyboards = self._json("devices").get("keyboards", [])
        # Zoro's own keyboard is a US one and says nothing about the person's.
        real = [k for k in keyboards if not str(k.get("name")).startswith("hl-virtual")]
        main = next((k for k in real or keyboards if k.get("main")), next(iter(real), None))
        return str((main or {}).get("layout", "")).split(",")[0]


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
                        app=str(
                            node.get("app_id")
                            or (node.get("window_properties") or {}).get("class")
                            or ""
                        ),
                        x11=node.get("shell") == "xwayland",
                        handle=str(node.get("foreign_toplevel_identifier") or ""),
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

    def layers(self) -> list[str]:
        return [
            str(layer.get("namespace", ""))
            for output in self._outputs()
            for layer in output.get("layer_shell_surfaces", [])
            if layer.get("layer") in ("top", "overlay")
        ]

    def locked(self) -> bool | None:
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
