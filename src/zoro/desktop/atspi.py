"""The Linux backend: AT-SPI for controls, the compositor for windows (D141).

Created and used on the zoro-uia worker thread only. Every object's cache is emptied before it is
read: without its main loop libatspi would keep answering with old values. (Turning its cache off
with a mask is not an option: libatspi 2.62.2 then hung in 11 of 12 tries.) An element's
runtime ID is its path of child numbers in the window plus a checksum of the app's own object
path, so a control that was replaced is never mistaken for the one the person saw.
"""

import os
import shutil
import subprocess
import time
import zlib
from collections.abc import Iterator
from typing import TYPE_CHECKING, Any

from zoro.desktop.backend import DesktopError, RawNode, RawTree, RawWindow, RuntimeId
from zoro.desktop.compositor import Compositor, Window, covering, detect
from zoro.desktop.geometry import Monitor, Rect, contains, overlaps
from zoro.desktop.keys import NAMED, Stroke

if TYPE_CHECKING:
    from zoro.desktop.apps import App

_ROLES = {
    "push button": "button", "button": "button", "toggle button": "button", "switch": "checkbox",
    "check box": "checkbox", "check menu item": "menuitem", "radio menu item": "menuitem",
    "radio button": "radiobutton", "combo box": "combobox", "text": "edit", "entry": "edit",
    "password text": "edit", "spin button": "spinner", "link": "hyperlink", "label": "text",
    "static": "text", "paragraph": "text", "heading": "text", "list item": "listitem",
    "list box": "list", "list": "list", "menu item": "menuitem", "menu bar": "menubar",
    "menu": "menu", "page tab": "tabitem", "page tab list": "tab", "tree item": "treeitem",
    "table cell": "dataitem", "table row": "dataitem", "tool bar": "toolbar",
    "status bar": "statusbar", "progress bar": "progressbar", "scroll bar": "scrollbar",
    "slider": "slider", "frame": "window", "dialog": "window", "window": "window",
    "alert": "window", "document web": "document", "document text": "document",
    "document frame": "document", "image": "image", "icon": "image", "panel": "pane",
    "filler": "pane", "section": "group", "grouping": "group", "tree": "tree",
    "tree table": "tree", "table": "table", "tool tip": "tooltip", "separator": "separator",
}  # fmt: skip
_TOGGLES = frozenset(
    {"check box", "toggle button", "switch", "check menu item", "radio menu item", "radio button"}
)
_SELECTABLE = frozenset({"list item", "page tab", "table cell", "table row", "tree item", "icon"})
_PRESS = ("click", "press", "activate", "jump", "open", "push", "toggle", "select")
_TEXTUAL = frozenset({"text", "entry", "password text", "terminal", "paragraph", "label"})
_PLAIN = frozenset({"panel", "filler", "section", "scroll pane", "viewport", "unknown"})
_MAX_VISITS = 1500
MAX_PICTURE = 1280
_TIMEOUT_MS = 1500
_KEYSYMS = {
    "ENTER": "Return", "TAB": "Tab", "ESC": "Escape", "BACKSPACE": "BackSpace",
    "DELETE": "Delete", "SPACE": "space", "UP": "Up", "DOWN": "Down", "LEFT": "Left",
    "RIGHT": "Right", "HOME": "Home", "END": "End",
}  # fmt: skip
_KEY_NAMES = {code: _KEYSYMS[name] for name, code in NAMED.items()}


def process_name(pid: int) -> str:
    try:
        return os.path.basename(os.readlink(f"/proc/{pid}/exe")).removesuffix(" (deleted)").lower()
    except OSError:
        return ""


def _parent(pid: int) -> int | None:
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8", errors="replace") as handle:
            return int(handle.read().rsplit(")", 1)[1].split()[1])
    except (OSError, ValueError, IndexError):
        return None


def descends_from(pid: int, ancestor: int) -> bool:
    """The process itself or one below it. An unreadable table counts as below: refusing is the
    safe direction."""
    for _ in range(32):
        if pid == ancestor:
            return True
        if pid <= 1:
            return False
        above = _parent(pid)
        if above is None:
            return True
        pid = above
    return True


def _rank(uid: int) -> int:
    """Root's windows count as elevated, as administrator windows do on Windows."""
    return 1 if uid == 0 else 0


class AtspiBackend:
    def __init__(self, compositor: Compositor | None = None) -> None:
        self._compositor = compositor or detect()
        try:
            import gi

            gi.require_version("Atspi", "2.0")
            from gi.repository import Atspi, GLib
        except (ImportError, ValueError):
            raise DesktopError(
                "desktop_unavailable", "Desktop control needs the at-spi2-core package"
            ) from None
        self._a: Any = Atspi
        self._errors = (GLib.Error, RuntimeError, TypeError, AttributeError, ValueError)
        if Atspi.init() not in (0, 1):
            raise DesktopError("desktop_unavailable", "The accessibility bus is not running")
        Atspi.set_timeout(_TIMEOUT_MS, _TIMEOUT_MS)
        self._root: Any = Atspi.get_desktop(0)

    # Windows.

    def owned(self, pid: int) -> bool:
        return descends_from(pid, os.getpid())

    def own_integrity(self) -> int | None:
        return _rank(os.stat("/proc/self").st_uid)

    def monitors(self) -> list[Monitor]:
        return self._compositor.monitors()

    def _raw(self, window: Window) -> RawWindow:
        try:
            integrity: int | None = _rank(os.stat(f"/proc/{window.pid}").st_uid)
        except OSError:
            integrity = None
        return RawWindow(
            window.id, window.title, window.pid, process_name(window.pid), integrity, window.rect
        )

    def windows(self, limit: int) -> list[RawWindow]:
        return [self._raw(w) for w in self._compositor.windows()[:limit]]

    def _window(self, hwnd: int) -> Window | None:
        return next((w for w in self._compositor.windows() if w.id == hwnd), None)

    def window(self, hwnd: int) -> RawWindow | None:
        found = self._window(hwnd)
        return self._raw(found) if found is not None else None

    def foreground(self) -> int:
        return next((w.id for w in self._compositor.windows() if w.focused), 0)

    # The accessibility tree.

    def _children(self, node: Any) -> Iterator[tuple[int, Any]]:
        node.clear_cache_single()
        for index in range(min(int(node.get_child_count()), _MAX_VISITS)):
            child = node.get_child_at_index(index)
            if child is not None:
                child.clear_cache_single()
                yield index, child

    def _top(self, hwnd: int) -> tuple[Any, Window]:
        """The app's own top-level object for this compositor window, or a refusal."""
        window = self._window(hwnd)
        if window is None:
            raise DesktopError("desktop_element_gone", "The window is gone; observe again")
        mine = [w for w in self._compositor.windows() if w.pid == window.pid]
        tops = []
        for _, app in self._children(self._root):
            try:
                if int(app.get_process_id()) == window.pid:
                    tops += [top for _, top in self._children(app) if self._shown(top)]
            except self._errors:
                continue  # Another app is closing or does not answer.
        if len(tops) > 1 or len(mine) > 1:
            tops = [t for t in tops if (t.get_name() or "") == window.title]
            if len(tops) > 1 and window.focused:
                state = self._a.StateType.ACTIVE
                tops = [t for t in tops if t.get_state_set().contains(state)]
        if len(tops) == 1:
            return tops[0], window
        if tops:
            raise DesktopError(
                "desktop_ambiguous_window", "Two windows of that app look the same; focus one first"
            )
        raise DesktopError(
            "desktop_no_accessibility", "That app does not describe its controls to Linux"
        )

    def _shown(self, node: Any) -> bool:
        return bool(node.get_state_set().contains(self._a.StateType.SHOWING))

    def _actions(self, node: Any) -> list[str]:
        if node.get_action_iface() is None:
            return []
        return [
            (self._a.Action.get_action_name(node, i) or "").lower()
            for i in range(self._a.Action.get_n_actions(node))
        ]

    def _press_index(self, node: Any) -> int | None:
        names = self._actions(node)
        for wanted in _PRESS:
            if wanted in names:
                return names.index(wanted)
        return None

    def _rid(self, path: tuple[int, ...], node: Any) -> RuntimeId:
        return (*path, zlib.crc32(str(node.path).encode()))

    def _node(self, node: Any, path: tuple[int, ...], window: Window) -> RawNode:
        states, role = node.get_state_set(), str(node.get_role_name())
        kind = self._a.StateType

        def on(state: Any) -> bool:
            return bool(states.contains(state))

        box: Rect = (window.rect[0], window.rect[1], window.rect[0], window.rect[1])
        if node.get_component_iface() is not None:
            r = self._a.Component.get_extents(node, self._a.CoordType.WINDOW)
            left, top = window.rect[0] + r.x, window.rect[1] + r.y
            box = (left, top, left + max(0, r.width), top + max(0, r.height))
        password = role == "password text"
        found: list[str] = []
        pressable = self._press_index(node) is not None
        if role in _TOGGLES and pressable:
            found.append("toggle")
        elif role in _SELECTABLE and on(kind.SELECTABLE):
            found.append("select")
        elif on(kind.EXPANDABLE) and self._actions(node):
            found.append("expand")
        elif pressable and role not in _TEXTUAL:
            found.append("invoke")
        if on(kind.EDITABLE) and node.get_editable_text_iface() is not None:
            found.append("value")
        if role in _TEXTUAL and not password and node.get_text_iface() is not None:
            found.append("text")
        marks: list[str] = []
        if role in _TOGGLES:
            mixed = on(kind.INDETERMINATE)
            pressed = on(kind.CHECKED) or on(kind.PRESSED)
            marks.append("mixed" if mixed else "on" if pressed else "off")
        if on(kind.EXPANDABLE):
            marks.append("expanded" if on(kind.EXPANDED) else "collapsed")
        if on(kind.SELECTED):
            marks.append("selected")
        return RawNode(
            runtime_id=self._rid(path, node),
            role=_ROLES.get(role, role.replace(" ", "")[:30] or "custom"),
            name=node.get_name() or "",
            automation_id="",
            enabled=on(kind.SENSITIVE) or on(kind.ENABLED),
            focused=on(kind.FOCUSED),
            offscreen=not on(kind.SHOWING) or box[0] >= box[2] or box[1] >= box[3],
            password=password,
            rect=box,
            depth=len(path),
            actions=tuple(found),
            states=tuple(marks),
        )

    def _walk(
        self, hwnd: int, max_depth: int, notes: set[str]
    ) -> Iterator[tuple[Any, RawNode, str]]:
        """Pre-order over what is showing. `notes` learns why the walk was cut short."""
        top, window = self._top(hwnd)
        stack: list[tuple[Any, tuple[int, ...]]] = [(top, ())]
        visits = 0
        while stack:
            node, path = stack.pop()
            visits += 1
            if visits > _MAX_VISITS:
                notes.add("nodes")
                return
            try:
                if path and not self._shown(node):
                    continue
                yield node, self._node(node, path, window), str(node.get_role_name())
                below = [(child, (*path, index)) for index, child in self._children(node)]
            except self._errors:
                continue  # It vanished while being read.
            if below and len(path) >= max_depth:
                notes.add("depth")
                continue
            stack.extend(reversed(below))

    def tree(self, hwnd: int, max_nodes: int, max_depth: int) -> RawTree:
        nodes: list[RawNode] = []
        seen, notes = 0, set[str]()
        for _, node, role in self._walk(hwnd, max_depth, notes):
            seen += 1
            if role in _PLAIN and not node.name and not node.actions:
                continue  # A layout box says nothing; its children keep their place and depth.
            if len(nodes) >= max_nodes:
                notes.add("nodes")
                break
            nodes.append(node)
        return RawTree(tuple(nodes), seen, tuple(sorted(notes, reverse=True)))

    def _resolve(self, hwnd: int, runtime_id: RuntimeId) -> tuple[Any, RawNode] | None:
        node, window = self._top(hwnd)
        path = tuple(runtime_id[:-1])
        try:
            for index in path:
                node.clear_cache_single()
                if index >= node.get_child_count():
                    return None
                node = node.get_child_at_index(index)
                if node is None:
                    return None
            node.clear_cache_single()
            if self._rid(path, node) != runtime_id:
                return None
            return node, self._node(node, path, window)
        except self._errors:
            return None

    def find(self, hwnd: int, runtime_id: RuntimeId) -> RawNode | None:
        found = self._resolve(hwnd, runtime_id)
        return found[1] if found is not None else None

    # Acting.

    def _need(self, hwnd: int, runtime_id: RuntimeId) -> Any:
        found = self._resolve(hwnd, runtime_id)
        if found is None:
            raise DesktopError("desktop_element_gone", "The element is gone; observe again")
        return found[0]

    def perform(self, hwnd: int, runtime_id: RuntimeId, action: str, value: str | None) -> None:
        node = self._need(hwnd, runtime_id)
        a = self._a
        try:
            if action == "value":
                done = a.EditableText.set_text_contents(node, value or "")
            elif action == "select":
                parent = node.get_parent()
                if parent is None or parent.get_selection_iface() is None:
                    raise DesktopError("desktop_no_pattern", "The list does not support selecting")
                done = a.Selection.select_child(parent, node.get_index_in_parent())
            elif action in ("expand", "collapse"):
                is_open = bool(node.get_state_set().contains(a.StateType.EXPANDED))
                if is_open == (action == "expand"):
                    return
                names = self._actions(node)
                index = next((i for i, n in enumerate(names) if "expand" in n), None)
                index = self._press_index(node) if index is None else index
                done = index is not None and a.Action.do_action(node, index)
            else:
                index = self._press_index(node)
                done = index is not None and a.Action.do_action(node, index)
        except self._errors:
            raise DesktopError(
                "desktop_action_failed", "The app did not confirm; the action may have happened"
            ) from None
        if not done:
            raise DesktopError("desktop_action_failed", "The app refused the action")

    def _until(self, check: Any, seconds: float = 1.0) -> bool:
        end = time.monotonic() + seconds
        while not check():
            if time.monotonic() > end:
                return False
            time.sleep(0.03)
        return True

    def focus_window(self, hwnd: int) -> bool:
        self._compositor.focus(hwnd)
        return self._until(lambda: self.foreground() == hwnd)

    def focus_element(self, hwnd: int, runtime_id: RuntimeId) -> bool:
        node = self._need(hwnd, runtime_id)
        try:
            self._a.Component.grab_focus(node)
        except self._errors:
            return False
        return self._until(lambda: self.focused() == (hwnd, runtime_id))

    def focused(self) -> tuple[int, RuntimeId] | None:
        front = self.foreground()
        if not front:
            return None
        found = [n.runtime_id for _, n, _ in self._walk(front, 40, set()) if n.focused]
        return (front, found[-1]) if found else None  # The deepest focused object.

    def hit(self, hwnd: int, runtime_id: RuntimeId, x: int, y: int) -> str | None:
        """The name under the point if a click there surely lands in this element, else None."""
        top, window = self._top(hwnd)
        if covering(self._compositor.windows(), self._compositor.overlays(), x, y) != hwnd:
            return None
        box = self._a.Component.get_extents(top, self._a.CoordType.WINDOW)
        width, height = window.rect[2] - window.rect[0], window.rect[3] - window.rect[1]
        if abs(box.width - width) > 2 or abs(box.height - height) > 2:
            return None  # The app draws its own shadow, so its coordinates are shifted.
        under = [n for _, n, _ in self._walk(hwnd, 40, set()) if contains(n.rect, x, y)]
        if not under:
            return None
        last, path = under[-1], tuple(runtime_id[:-1])
        if last.runtime_id == runtime_id:
            return last.name
        inert = set(last.actions) <= {"text"}  # A label inside it, not another control.
        inside = tuple(last.runtime_id[: len(path)]) == path and inert
        return last.name if inside else None

    def click(self, x: int, y: int) -> None:
        from zoro.desktop.wayland import click

        rects = [m.rect for m in self._compositor.monitors()]
        layout = (
            min(r[0] for r in rects), min(r[1] for r in rects),
            max(r[2] for r in rects), max(r[3] for r in rects),
        )  # fmt: skip

        def arrived() -> bool:
            at = self._compositor.pointer()
            return at is None or (abs(at[0] - x) <= 2 and abs(at[1] - y) <= 2)

        click(x, y, layout, arrived)

    def keys(self, strokes: tuple[Stroke, ...]) -> None:
        from zoro.desktop.wayland import symbol, type_keys

        front = self.foreground()

        def may_go_on() -> bool:
            pair = self.focused()
            if pair is None or pair[0] != front:
                return False
            node = self.find(*pair)
            return node is not None and not node.password

        names = [
            symbol(str(value)) if kind == "char" else _KEY_NAMES[int(value)]
            for kind, value in strokes
        ]
        type_keys(names, may_go_on)

    def selected_text(self, hwnd: int, runtime_id: RuntimeId, limit: int) -> str | None:
        node = self._need(hwnd, runtime_id)
        text = self._a.Text
        try:
            if node.get_text_iface() is None or text.get_n_selections(node) < 1:
                return None
            chosen = text.get_selection(node, 0)
            end = min(chosen.end_offset, chosen.start_offset + limit)
            return str(text.get_text(node, chosen.start_offset, end) or "")
        except self._errors:
            return None

    def capture(self, hwnd: int) -> tuple[bytes, str, int, int]:
        program = shutil.which("grim")
        if program is None:
            raise DesktopError("desktop_unavailable", "Pictures of windows need the grim package")

        def clear() -> Window:
            windows = self._compositor.windows()
            window = next((w for w in windows if w.id == hwnd), None)
            if window is None:
                raise DesktopError("desktop_element_gone", "The window is gone")
            if not window.focused:
                raise DesktopError("desktop_not_foreground", "Focus the window first")
            others = [w.rect for w in windows if w.visible and w.id != hwnd]
            if any(overlaps(window.rect, r) for r in others + self._compositor.overlays()):
                raise DesktopError(
                    "desktop_occluded", "Another window or a notification covers part of it"
                )
            return window

        window = clear()
        left, top, right, bottom = window.rect
        width, height = right - left, bottom - top
        scale = min(1.0, MAX_PICTURE / max(width, height, 1))
        try:
            data = subprocess.run(
                [program, "-t", "jpeg", "-q", "70", "-s", f"{scale:.4f}", "-g",
                 f"{left},{top} {width}x{height}", "-"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=5,
                check=True,
            ).stdout  # fmt: skip
        except (OSError, subprocess.SubprocessError):
            raise DesktopError("desktop_action_failed", "The picture could not be taken") from None
        if clear().rect != window.rect:  # Something may have come in front in between.
            raise DesktopError("desktop_element_moved", "The window moved; look again")
        return data, "image/jpeg", round(width * scale), round(height * scale)

    def launch(self, entry: "App") -> None:
        assert entry.launch is not None
        kind, target = entry.launch
        opener = [target] if kind == "exe" else ["xdg-open", target]
        try:
            # setsid --fork hands the app to the session, so it is not one of Zoro's own children.
            subprocess.run(
                ["setsid", "--fork", *opener],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
                check=True,
            )
        except (OSError, subprocess.SubprocessError):
            raise DesktopError("desktop_launch_failed", "The app could not be started") from None

    def close(self) -> None:
        self._root = None
