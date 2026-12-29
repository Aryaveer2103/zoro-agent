"""The Linux backend: AT-SPI for controls, the compositor for windows (D141).

Created and used on the zoro-uia worker thread only. Every object's cache is emptied before it is
read: without its main loop libatspi would keep answering with old values. (Turning its cache off
with a mask is not an option: libatspi 2.62.2 then hung in 11 of 12 tries.) An element's
runtime ID is its path of child numbers in the window plus a checksum of the app's own object
path, so a control that was replaced is never mistaken for the one the person saw.
"""

import os
import shlex
import shutil
import subprocess
import time
import zlib
from collections.abc import Iterator
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from zoro.desktop import pictures
from zoro.desktop.backend import DesktopError, RawNode, RawTree, RawWindow, RuntimeId
from zoro.desktop.bundle import Bundle, Ref
from zoro.desktop.compositor import Compositor, Hyprland, Window, covering, detect
from zoro.desktop.geometry import Monitor, Rect, contains, overlaps
from zoro.desktop.guard import asks_for_password, layer_problem, locker_running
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
_ROWS = frozenset({"list item", "table row"})  # Without a name only their content says something.
_MAX_VISITS = 1500
_ROW = 64  # Neighbours that are asked for together.
MAX_PICTURE = 1280
ZOOM = 3  # Picture points for one point of the screen in a zoomed part (D195).
_NUMBERS = frozenset({"slider", "spin button", "scroll bar", "dial"})
_SHIFTED = dict(zip('~!@#$%^&*()_+{}|:"<>?', "`1234567890-=[]\\;',./", strict=True))
_NAMES = {
    " ": "space", "`": "grave", "-": "minus", "=": "equal", "[": "bracketleft",
    "]": "bracketright", "\\": "backslash", ";": "semicolon", "'": "apostrophe",
    ",": "comma", ".": "period", "/": "slash",
}  # fmt: skip


def key_for(character: str, us: bool) -> tuple[bool, str] | None:
    """With Shift or not, and the key's name. Beyond letters and space only the US layout is known;
    a guess could type something else."""
    if character.isascii() and character.isalpha():
        return character.isupper(), character.lower()
    if character == " ":
        return False, "space"
    plain = _SHIFTED.get(character, character)
    if not us or not (plain.isascii() and (plain.isdigit() or plain in _NAMES)):
        return None
    return character in _SHIFTED, _NAMES.get(plain, plain)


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


@dataclass(eq=False)
class _Seen:
    """A control that is showing, as far as it was asked for."""

    ref: Ref
    path: tuple[int, ...]
    flags: int
    group: list["_Seen"]  # Its neighbours: they are read together.
    node: RawNode | None = None
    role: str = ""
    below: list[Ref | None] | None = None


class AtspiBackend:
    only_looking = False  # The doctor: not even frames are asked for.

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
        self._bundle = Bundle(_TIMEOUT_MS / 1000)
        self._person: Any = None
        self._drawn: set[int] = set()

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
            window.id,
            window.title,
            window.pid,
            process_name(window.pid),
            integrity,
            window.rect,
            window.app,
            window.visible,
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

    def background(self) -> bool:
        return isinstance(self._compositor, Hyprland)

    def blocked(self) -> str | None:
        locked = self._compositor.locked()
        if locked or (locked is None and locker_running()):
            return "locked"
        if problem := layer_problem(self._compositor.layers()):
            return problem
        for window in self._compositor.windows():
            if asks_for_password(process_name(window.pid), window.app):
                return "prompt"
        return None

    def quiet(self, seconds: float) -> bool:
        if self._person is None:
            from zoro.desktop.wayland import Person

            self._person = Person()
        try:
            return bool(self._person.quiet(seconds))
        except OSError:
            self._person = None
            raise DesktopError("desktop_unavailable", "The Wayland session is closed") from None

    def watch(self, hwnd: int) -> tuple[int, str, tuple[int, int] | None]:
        front = next((w for w in self._compositor.windows() if w.focused), None)
        where = (front.id, front.workspace) if front is not None else (0, "")
        return *where, self._compositor.pointer()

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

    def _menus(self, window: Window) -> list[Any]:
        """The open menus of the app. Each is a small window of its own without a name, and only
        the front window of an app can have one."""
        mine = [w for w in self._compositor.windows() if w.pid == window.pid]
        if not window.focused and len(mine) > 1:
            return []
        found = []
        for _, app in self._children(self._root):
            try:
                if int(app.get_process_id()) == window.pid:
                    found += [
                        top
                        for _, top in self._children(app)
                        if not top.get_name()
                        and str(top.get_role_name()) in ("window", "menu", "popup menu")
                        and self._shown(top)
                    ]
            except self._errors:
                continue
        return found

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

    def _raw_node(
        self,
        path: tuple[int, ...],
        ref: Ref,
        window: Window,
        flags: int,
        known: tuple[int, str, list[str]],
        extents: tuple[int, int, int, int] | None,
        actions: list[str],
        value: float | None = None,
    ) -> tuple[RawNode, str]:
        """One control from its raw answers, and the toolkit's own word for its role."""
        kind, (number, name, faces) = self._a.StateType, known
        try:
            role = str(self._a.role_get_name(number))
        except (TypeError, ValueError):  # A number this library does not know.
            role = "unknown"

        def on(state: Any) -> bool:
            return bool(flags >> int(state) & 1)

        box: Rect = (window.rect[0], window.rect[1], window.rect[0], window.rect[1])
        popup = bool(path) and path[0] < 0
        if extents is not None and not popup:
            x, y, width, height = extents
            left, top = window.rect[0] + x, window.rect[1] + y
            box = (left, top, left + max(0, width), top + max(0, height))
        password = role == "password text"
        found: list[str] = []
        pressable = any(wanted in actions for wanted in _PRESS)
        if role in _TOGGLES and pressable:
            found.append("toggle")
        elif role in _SELECTABLE and on(kind.SELECTABLE):
            found.append("select")
        elif on(kind.EXPANDABLE) and actions:
            found.append("expand")
        elif pressable and role not in _TEXTUAL:
            found.append("invoke")
        if on(kind.EDITABLE) and "EditableText" in faces:
            found.append("value")
        elif role in _NUMBERS and "Value" in faces:
            found.append("value")
        if role in _TEXTUAL and not password and "Text" in faces:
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
        if value is not None:
            marks.append(f"value {value:g}")
        node = RawNode(
            runtime_id=(*path, zlib.crc32(ref.path.encode())),
            role=_ROLES.get(role, role.replace(" ", "")[:30] or "custom"),
            name=name,
            automation_id="",
            enabled=on(kind.SENSITIVE) or on(kind.ENABLED),
            focused=on(kind.FOCUSED),
            offscreen=not on(kind.SHOWING)
            or (not popup and (box[0] >= box[2] or box[1] >= box[3])),
            password=password,
            rect=box,
            depth=len(path),
            actions=tuple(found),
            states=tuple(marks),
            popup=popup,
        )
        return node, role

    def _read(self, wanted: list["_Seen"], window: Window) -> None:
        """Everything about these controls, in two bundles."""
        wanted = [w for w in wanted if w.node is None]
        details = self._bundle.details([w.ref for w in wanted])
        having = [(w, d) for w, d in zip(wanted, details, strict=True) if d is not None]
        placed = [w for w, d in having if "Component" in d[2]]
        acting = [w for w, d in having if "Action" in d[2]]
        extents = dict(
            zip(map(id, placed), self._bundle.extents(w.ref for w in placed), strict=True)
        )
        actions = dict(
            zip(map(id, acting), self._bundle.actions([w.ref for w in acting]), strict=True)
        )
        numbers = [w for w, d in having if "Value" in d[2]]
        read = self._bundle.values([w.ref for w in numbers]) if numbers else []
        values = dict(zip(map(id, numbers), read, strict=True))
        for seen, known in having:
            seen.node, seen.role = self._raw_node(
                seen.path, seen.ref, window, seen.flags, known,
                extents.get(id(seen)), actions.get(id(seen), []), values.get(id(seen)),
            )  # fmt: skip

    def _ref(self, node: Any) -> Ref:
        return Ref(str(node.app.bus_name), str(node.path))

    def _walk(
        self, top: Any, max_depth: int, notes: set[str], base: tuple[int, ...] = ()
    ) -> Iterator["_Seen"]:
        """Pre-order over what is showing. `notes` learns why the walk was cut short. Children are
        asked for in bundles, no more than the walk may still visit."""
        root = self._ref(top)
        flags = self._bundle.states([root])[0]
        if flags is None:
            return
        stack: list[_Seen | list[tuple[Ref, tuple[int, ...]]]] = [_Seen(root, base, flags, [])]
        visits = 0
        kind = self._a.StateType
        while stack:
            seen = stack.pop()
            if isinstance(seen, list):  # The rest of a long row, not asked for yet.
                stack.extend(reversed(self._some(seen, int(kind.SHOWING))))
                continue
            visits += 1
            if visits > _MAX_VISITS:
                notes.add("nodes")
                return
            yield seen
            if seen.below is None:  # Its neighbours will be asked next: all in one go.
                near = [s for s in seen.group if s.path >= seen.path] or [seen]
                rows = self._bundle.children([s.ref for s in near], _MAX_VISITS)
                for one, row in zip(near, rows, strict=True):
                    one.below = row
            below = seen.below or []
            if below and len(seen.path) >= max_depth:
                notes.add("depth")
                continue
            inner = [(c, (*seen.path, n)) for n, c in enumerate(below) if c is not None]
            # GTK 3 says that the inside of a scrolled area is not showing once it was scrolled,
            # although everything in it is.
            if seen.role == "scroll pane" and len(inner) <= 4:
                stack.extend(reversed(self._some(inner, int(kind.VISIBLE))))
            else:
                stack.append(inner)

    def _some(self, row: list[tuple[Ref, tuple[int, ...]]], shown: int) -> list[Any]:
        part, rest = row[:_ROW], row[_ROW:]
        flags = self._bundle.states([ref for ref, _ in part])
        group: list[_Seen] = []
        for (ref, path), known in zip(part, flags, strict=True):
            if known is not None and known >> shown & 1:
                group.append(_Seen(ref, path, known, group))
        return [*group, rest] if rest else list(group)

    def tree(self, hwnd: int, max_nodes: int, max_depth: int) -> RawTree:
        """What can be seen of the window: what is scrolled away is only noted."""
        top, window = self._top(hwnd)
        if not window.visible:
            self._draw(window)
        nodes: list[RawNode] = []
        count, notes = 0, set[str]()
        roots = [(menu, (-1 - n,)) for n, menu in enumerate(self._menus(window))]  # Menus first.
        for root, base in [*roots, (top, ())]:
            panes: list[tuple[tuple[int, ...], Rect]] = [(base, window.rect)]
            for seen in self._walk(root, max_depth, notes, base):
                if seen.node is None:
                    self._read([s for s in seen.group if s.path >= seen.path] or [seen], window)
                node = seen.node
                if node is None:
                    continue  # It vanished while being read.
                count += 1
                if not node.popup and node.rect[0] < node.rect[2] and node.rect[1] < node.rect[3]:
                    around = [r for p, r in panes if seen.path[: len(p)] == p]
                    if not all(overlaps(node.rect, r) for r in around):
                        notes.add("scrolled_out")
                        continue
                    if seen.role in ("scroll pane", "viewport"):
                        panes.append((seen.path, node.rect))
                bare = seen.role in _PLAIN or seen.role in _ROWS or node.popup
                if bare and not node.name and not node.actions:
                    continue  # A layout box says nothing; its children keep their place and depth.
                if len(nodes) >= max_nodes:
                    notes.add("nodes")
                    break
                nodes.append(node)
        return RawTree(tuple(nodes), count, tuple(sorted(notes, reverse=True)))

    def _draw(self, window: Window) -> None:
        """Ask for frames for a window that nobody sees, or it would show old controls."""
        if self.only_looking:
            return
        if isinstance(self._compositor, Hyprland) and window.id not in self._drawn:
            self._compositor.keep_drawing(window.id)
            self._drawn.add(window.id)
            time.sleep(0.15)

    def _node(self, node: Any, path: tuple[int, ...], window: Window) -> RawNode | None:
        """One control, live."""
        ref = self._ref(node)
        flags = self._bundle.states([ref])[0]
        if flags is None:
            return None
        seen = _Seen(ref, path, flags, [])
        self._read([seen], window)
        return seen.node

    def _resolve(self, hwnd: int, runtime_id: RuntimeId) -> tuple[Any, RawNode] | None:
        node, window = self._top(hwnd)
        path = tuple(runtime_id[:-1])
        try:
            below = path
            if path and path[0] < 0:  # In an open menu.
                menus = self._menus(window)
                if -path[0] > len(menus):
                    return None
                node, below = menus[-path[0] - 1], path[1:]
            for index in below:
                node.clear_cache_single()
                if index >= node.get_child_count():
                    return None
                node = node.get_child_at_index(index)
                if node is None:
                    return None
            node.clear_cache_single()
            if self._rid(path, node) != runtime_id:
                return None
            found = self._node(node, path, window)
            return (node, found) if found is not None else None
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
            number = str(node.get_role_name()) in _NUMBERS and node.get_value_iface() is not None
            if action == "value" and number:  # Its text alone would not count until Enter.
                self._set_number(node, value or "")
                return
            if action == "value":
                done = a.EditableText.set_text_contents(node, value or "")
                if done and not self._until(lambda: self._holds(node, value or "")):
                    raise DesktopError(
                        "desktop_not_taken", "The field holds another text than the one Zoro set"
                    )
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

    def _holds(self, node: Any, text: str) -> bool:
        count = int(self._a.Text.get_character_count(node))
        return count == len(text) and str(self._a.Text.get_text(node, 0, count) or "") == text

    def _set_number(self, node: Any, text: str) -> None:
        """A slider or a number field. What it shows afterwards decides."""
        value = self._a.Value
        try:
            wanted = float(text.strip().rstrip("%").replace(",", "."))
        except ValueError:
            raise DesktopError("desktop_not_taken", "This control takes only a number") from None
        value.set_current_value(node, wanted)
        ref = [self._ref(node)]
        if not self._until(lambda: self._bundle.values(ref)[0] == wanted):
            now = self._bundle.values(ref)[0]
            shown = "nothing" if now is None else f"{now:g}"
            raise DesktopError("desktop_not_taken", f"The control shows {shown}, not {wanted:g}")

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
        # The one control is watched; the caller then checks the whole window once.
        return self._until(lambda: self._has_focus(node))

    def focused(self) -> tuple[int, RuntimeId] | None:
        front = self.foreground()
        if not front:
            return None
        top, _ = self._top(front)
        flag, last = int(self._a.StateType.FOCUSED), None
        for seen in self._walk(top, 40, set()):
            if seen.flags >> flag & 1:
                last = seen  # The deepest focused object.
        if last is None:
            return None
        return front, (*last.path, zlib.crc32(last.ref.path.encode()))

    def _has_focus(self, node: Any) -> bool:
        flags = self._bundle.states([self._ref(node)])[0]
        return flags is not None and bool(flags >> int(self._a.StateType.FOCUSED) & 1)

    def hit(
        self, hwnd: int, runtime_id: RuntimeId, x: int, y: int, inside: bool = False
    ) -> str | None:
        """The name under the point if a click there surely lands in this element, else None."""
        top, window = self._top(hwnd)
        if covering(self._compositor.windows(), self._compositor.overlays(), x, y) != hwnd:
            return None
        box = self._a.Component.get_extents(top, self._a.CoordType.WINDOW)
        width, height = window.rect[2] - window.rect[0], window.rect[3] - window.rect[1]
        if abs(box.width - width) > 2 or abs(box.height - height) > 2:
            return None  # The app draws its own shadow, so its coordinates are shifted.
        everything = list(self._walk(top, 40, set()))
        under: list[_Seen] = []
        for seen, box in zip(
            everything, self._bundle.extents(s.ref for s in everything), strict=True
        ):
            if box is not None:
                left, up = window.rect[0] + box[0], window.rect[1] + box[1]
                if contains((left, up, left + max(0, box[2]), up + max(0, box[3])), x, y):
                    under.append(seen)
        self._read(under[-1:], window)
        if not under or under[-1].node is None:
            return None
        last, path = under[-1].node, tuple(runtime_id[:-1])
        if last.runtime_id == runtime_id:
            return last.name
        inert = set(last.actions) <= {"text"}  # A label inside it, not another control.
        within = tuple(last.runtime_id[: len(path)]) == path and (inert or inside)
        return last.name if within else None

    def click(self, x: int, y: int) -> None:
        self.mouse(self.foreground(), "left", x, y, (0, 0))

    def mouse(self, hwnd: int, kind: str, x: int, y: int, end: tuple[int, int]) -> None:
        from zoro.desktop import wayland

        rects = [m.rect for m in self._compositor.monitors()]
        layout = (
            min(r[0] for r in rects), min(r[1] for r in rects),
            max(r[2] for r in rects), max(r[3] for r in rects),
        )  # fmt: skip

        def still() -> bool:
            """Asked when the pointer is there, right before the button goes down."""
            windows, layers = self._compositor.windows(), self._compositor.overlays()
            points = [(x, y), end] if kind == "drag" else [(x, y)]
            return self.foreground() == hwnd and all(
                covering(windows, layers, *point) == hwnd for point in points
            )

        at = self._compositor.pointer
        if kind == "scroll":
            wayland.scroll(x, y, layout, at, still, *end)
        elif kind == "drag":
            wayland.drag((x, y), end, layout, at, still)
        else:
            button, times = ("right", 1) if kind == "right" else ("left", 1 + (kind == "double"))
            wayland.click(x, y, layout, at, still, button, times)

    def keys_to(self, hwnd: int, strokes: tuple[Stroke, ...]) -> None:
        window = self._window(hwnd)
        if not isinstance(self._compositor, Hyprland) or window is None or window.x11:
            raise DesktopError(
                "desktop_not_foreground", "Keys can go only to the front window here; focus it"
            )
        us, keys = self._compositor.layout() == "us", []
        for kind, value in strokes:
            key = _KEY_NAMES[int(value)] if kind == "vk" else None
            found = (False, key) if key is not None else key_for(str(value), us)
            if found is None:
                raise DesktopError(
                    "desktop_action_failed",
                    "Your keyboard layout has no single key for that; focus the window first",
                )
            keys.append(found)
        self._draw(window)
        for shift, key in keys:
            self._compositor.key_to(hwnd, shift, str(key))
            time.sleep(0.01)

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

        found = self._window(hwnd)
        if found is not None and found.handle and not found.focused:
            return self._alone(found, program)
        window = self._clear(hwnd)
        left, top, right, bottom = window.rect
        width, height = right - left, bottom - top
        scale = min(1.0, MAX_PICTURE / max(width, height, 1))
        shown = ["-s", f"{scale:.4f}", "-g", f"{left},{top} {width}x{height}"]
        data = self._grim(program, ["-t", "jpeg", "-q", "70", *shown])
        if self._clear(hwnd).rect != window.rect:  # Something may have come in front in between.
            raise DesktopError("desktop_element_moved", "The window moved; look again")
        return data, "image/jpeg", round(width * scale), round(height * scale)

    def _clear(self, hwnd: int, part: Rect | None = None) -> Window:
        """The front window, with nothing of anybody else over it (or over this part of it)."""
        windows = self._compositor.windows()
        window = next((w for w in windows if w.id == hwnd), None)
        if window is None:
            raise DesktopError("desktop_element_gone", "The window is gone")
        if not window.focused:
            raise DesktopError("desktop_not_foreground", "Focus the window first")
        others = [w.rect for w in windows if w.visible and w.id != hwnd]
        others += self._compositor.overlays()
        if any(overlaps(part or window.rect, other) for other in others):
            raise DesktopError(
                "desktop_occluded", "Another window or a notification covers part of it"
            )
        return window

    @staticmethod
    def _grim(program: str, options: list[str]) -> bytes:
        try:
            return subprocess.run(
                [program, *options, "-"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=5,
                check=True,
            ).stdout
        except (OSError, subprocess.SubprocessError):
            raise DesktopError("desktop_action_failed", "The picture could not be taken") from None

    def _alone(self, window: Window, program: str) -> tuple[bytes, str, int, int]:
        """D194: a window that is hidden or behind others, from its own surface."""
        self._draw(window)
        wide, high = window.rect[2] - window.rect[0], window.rect[3] - window.rect[1]
        width, height, pixels = pictures.read(
            self._grim(program, ["-t", "ppm", "-T", window.handle])
        )
        step = max(1, -(-max(width, height) // MAX_PICTURE))
        # A picture of another shape would come from a window that is just being changed.
        if abs(width * high - height * wide) > 4 * max(width, height, wide, high):
            raise DesktopError("desktop_element_moved", "The window is changing; look again")
        width, height, pixels = pictures.smaller(width, height, pixels, step)
        return pictures.png(width, height, pixels), "image/png", width, height

    def part(self, hwnd: int, rect: Rect) -> tuple[bytes, int, int, bytes]:
        program = shutil.which("grim")
        if program is None:
            raise DesktopError("desktop_unavailable", "Pictures of windows need the grim package")
        window = self._clear(hwnd, rect)
        left, top, right, bottom = rect
        place = f"{left},{top} {right - left}x{bottom - top}"
        raw = self._grim(program, ["-t", "ppm", "-s", str(ZOOM), "-g", place])
        if self._clear(hwnd, rect).rect != window.rect:  # Nothing may have come in between.
            raise DesktopError("desktop_element_moved", "The window moved; look again")
        width, height, pixels = pictures.read(raw)
        return pictures.png(width, height, pixels), width, height, pixels

    def launch(self, entry: "App", hidden: bool = False) -> None:
        assert entry.launch is not None
        kind, target = entry.launch
        opener = [target] if kind == "exe" else ["xdg-open", target]
        if hidden:
            if not isinstance(self._compositor, Hyprland):
                raise DesktopError(
                    "desktop_unavailable", "Opening apps in the background needs Hyprland"
                )
            self._compositor.open_hidden(shlex.join(opener))
            return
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
        self._bundle.close()
        if self._person is not None:
            self._person.close()
