"""The Linux backend: AT-SPI for controls, the compositor for windows (D141, D202).

Created and used on the zoro-uia worker thread only. A window is read once as a whole. Then the app
itself tells what changes (`Ear`), and only that is read again, always after the action and never
from memory. An element's runtime ID is its path of child numbers in the window plus a checksum of
the app's own object path; an app never gives an old object's path to a new one, so a control that
was replaced is never mistaken for the one the person saw.
"""

import contextlib
import os
import re
import shlex
import shutil
import subprocess
import threading
import time
import zlib
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from jeepney import DBusAddress, Properties
from jeepney.bus_messages import message_bus

from zoro.desktop import pictures
from zoro.desktop.backend import DesktopError, RawNode, RawTree, RawWindow, RuntimeId
from zoro.desktop.bundle import Bundle, Ear, Heard, Ref, _call
from zoro.desktop.compositor import Compositor, Hyprland, Window, covering, detect
from zoro.desktop.geometry import Monitor, Rect, contains, overlaps
from zoro.desktop.guard import asks_for_password, layer_problem, locker_running
from zoro.desktop.keys import NAMED, Stroke

if TYPE_CHECKING:
    from zoro.desktop.apps import App
    from zoro.desktop.eyes import Eyes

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
_PRESS = (
    "click", "press", "activate", "jump", "open", "push", "toggle", "check", "uncheck", "select",
    "clickancestor",
)  # fmt: skip
_TEXTUAL = frozenset({"text", "entry", "password text", "terminal", "paragraph", "label"})
_PLAIN = frozenset({"panel", "filler", "section", "scroll pane", "viewport", "unknown"})
_ROWS = frozenset({"list item", "table row"})  # Without a name only their content says something.
_MAX_VISITS = 1500
_READABLE = frozenset(
    {"text", "entry", "paragraph", "heading", "label", "terminal", "document text"}
)
_MAX_TEXT = 300  # Of one paragraph or field.
_SHEET = (70, 26, 4000)  # The most rows, columns and characters that are read of a sheet.
_REGISTRY = Ref("org.a11y.atspi.Registry", "/org/a11y/atspi/accessible/root")
_ANSWER_S = 1.2  # An app that opens a dialog answers a press only when the dialog is closed.
_ROW = 64  # Neighbours that are asked for together.
_NO_SIZE = 100_000  # No nameless box is this wide or high.
MAX_PICTURE = 1024  # An overview. What is needed sharp is zoomed at (D209).
ZOOM = 3  # Picture points for one point of the screen in a zoomed part (D195).
_TELLING = frozenset(
    {"label", "text", "entry", "paragraph", "heading", "status bar", "table", "progress bar"}
    | {"slider", "spin button", "alert", "notification", "document text", "terminal"}
)  # Where something usually shows what an action did.
_APPEARS = frozenset({"showing", "visible"})
_NUMBERS = frozenset({"slider", "spin button", "scroll bar", "dial"})
_VALUED = _NUMBERS | {"progress bar", "level bar"}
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
    "RIGHT": "Right", "HOME": "Home", "END": "End", "PAGEUP": "Prior", "PAGEDOWN": "Next",
    **{f"F{n}": f"F{n}" for n in range(1, 13)},
}  # fmt: skip
_KEY_NAMES = {code: _KEYSYMS[name] for name, code in NAMED.items()}


def _key(kind: str, value: str | int) -> str:
    """The keymap's name for one stroke; a shortcut keeps its modifiers: "CTRL+s"."""
    from zoro.desktop.wayland import symbol

    if kind == "chord":
        mods, name = str(value).rsplit("+", 1)
        return f"{mods}+{_KEYSYMS.get(name, name.lower())}"
    return symbol(str(value)) if kind == "char" else _KEY_NAMES[int(value)]


def _shortcut(kind: str, value: str | int, us: bool) -> tuple[str, str]:
    """Modifiers and key as Hyprland wants them: by number on a US keyboard, else by name."""
    from zoro.desktop.wayland import _CODES

    name, mods = _key(kind, value), ""
    if "+" in name:
        *held, name = name.split("+")
        mods = " ".join(held)
        name = name if len(name) > 1 else f"U{ord(name):04X}"
    if us and name in _CODES:
        code, shift = _CODES[name]
        return " ".join(filter(None, (mods, shift))), f"code:{code + 8}"
    if not us and (kind == "vk" or name in _KEYSYMS.values()):
        return mods, name
    plain = key_for(chr(int(name[1:], 16)), us) if re.fullmatch(r"U[0-9A-F]{4,6}", name) else None
    if plain is None:
        raise DesktopError(
            "desktop_action_failed",
            "Your keyboard layout has no single key for that; focus the window first",
        )
    return " ".join(filter(None, (mods, "SHIFT" if plain[0] else ""))), plain[1]


def _nameless(seen: "_Seen") -> bool:
    """A box that only holds others: nothing to read in it and nothing to press."""
    node = seen.node
    empty = node is None or not (node.name or node.actions or node.text)
    return seen.role in (*_PLAIN, "grouping") and empty


def _one_line(focused: list["_Seen"]) -> bool:
    """Whether each lies in the one before it: a list and its item, not two places at once."""
    pairs = zip(focused, focused[1:], strict=False)
    return all(b.path[: len(a.path)] == a.path for a, b in pairs)


def _rid(seen: "_Seen") -> RuntimeId:
    return (*seen.path, zlib.crc32(seen.ref.path.encode()))


def _letters(column: int) -> str:
    """0 is A, 26 is AA."""
    name = ""
    while column >= 0:
        name = chr(65 + column % 26) + name
        column = column // 26 - 1
    return name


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
    faces: tuple[str, ...] = ()
    menu: bool = False  # In a menu that a menu bar opened: GTK 3 lists it under its entry there.


@dataclass
class _Memory:
    """A window as it was read last, to compare with. No action relies on it: whatever is acted on
    is asked for again right before."""

    window: Window
    roots: list[tuple[Ref, tuple[int, ...]]]
    items: list[_Seen]
    notes: set[str]
    limits: tuple[int, int]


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
        self._bundle = Bundle(_TIMEOUT_MS / 1000)
        self._ear: Ear | None = None
        self._deaf = False  # This bus has no way to listen: then everything is read again.
        self._apps: dict[int, list[Ref]] = {}
        self._memory: dict[int, _Memory] = {}
        self._person: Any = None
        self._mouse: Any = None  # One warm pointer and one warm keyboard (D204).
        self._keyboard: Any = None
        self._focus: Ref | None = None
        self._own_input, self._own_pointer = 0.0, (-1, -1)
        self._own_begun = self._begun = 0
        self._held = ""  # The app whose new windows may not take the focus now.
        self.stopped = threading.Event()  # Set from another thread: nothing more is sent.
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

    def _watch_person(self) -> None:
        if self._person is None and not self.only_looking:
            from zoro.desktop.wayland import Person

            try:
                self._person = Person()
            except (OSError, DesktopError):
                pass  # An action asks again, and says why it cannot be done.

    def began(self) -> int:
        """Goes up when somebody else than Zoro starts to use the mouse or the keyboard."""
        if self._person is None:
            self.quiet(0)
        try:
            return int(self._person.began()) - self._own_begun
        except OSError:
            self._person = None
            raise DesktopError("desktop_unavailable", "The Wayland session is closed") from None

    def hold_focus(self, hwnd: int, on: bool) -> None:
        window = next((w for w in self._compositor.windows() if w.id == hwnd), None)
        if window is not None and window.app and isinstance(self._compositor, Hyprland):
            self._held = window.app if on else ""
            self._compositor.hold_focus(window.app, on)
        elif self._held and not on and isinstance(self._compositor, Hyprland):
            self._compositor.hold_focus(self._held, False)  # The window closed meanwhile.
            self._held = ""

    def quiet(self, seconds: float) -> bool:
        if self._person is None:
            from zoro.desktop.wayland import Person

            self._person = Person()
        recent = time.monotonic() - self._own_input < 1.0
        if recent and self._compositor.pointer() not in (None, self._own_pointer):
            recent = False  # The person moved it meanwhile: wait as after any other input.
        try:
            return bool(self._person.quiet(seconds, after_own=recent))
        except OSError:
            self._person = None
            raise DesktopError("desktop_unavailable", "The Wayland session is closed") from None

    def watch(self, hwnd: int) -> tuple[int, str, tuple[int, int] | None]:
        front = next((w for w in self._compositor.windows() if w.focused), None)
        where = (front.id, front.workspace) if front is not None else (0, "")
        return *where, self._compositor.pointer()

    # The accessibility tree.

    def _app(self, pid: int) -> list[Ref]:
        """The app's own root objects. Most programs have one."""
        listed = [r for r in self._bundle.children([_REGISTRY], _MAX_VISITS)[0] if r is not None]
        known = [r for r in self._apps.get(pid, []) if r in listed]
        if not known:
            asked = [message_bus.GetConnectionUnixProcessID(r.bus) for r in listed]
            known = [
                r for r, p in zip(listed, self._bundle.ask(asked, "u"), strict=True) if p == pid
            ]
            self._apps[pid] = known
        return known

    def _tops(self, pid: int) -> list[tuple[Ref, int, str, str]]:
        """Each showing top-level object of the app, with its states, role and name."""
        rows = self._bundle.children(self._app(pid), _MAX_VISITS)
        refs = [r for row in rows for r in row if r is not None]
        shown = int(self._a.StateType.SHOWING)
        flags, details = self._bundle.states(refs), self._bundle.details(refs)
        return [
            (ref, state, self._role(known[0]), known[1])
            for ref, state, known in zip(refs, flags, details, strict=True)
            if state is not None and known is not None and state >> shown & 1
        ]

    def _role(self, number: int) -> str:
        try:
            return str(self._a.role_get_name(number))
        except (TypeError, ValueError):  # A number this library does not know.
            return "unknown"

    def _roots(self, hwnd: int) -> tuple[Window, list[tuple[Ref, tuple[int, ...]]]]:
        """The app's own top-level object for this compositor window, with the open menus of the
        app before it, or a refusal. A menu is a small window of its own without a name, and only
        the front window of an app can have one."""
        windows = self._compositor.windows()
        window = next((w for w in windows if w.id == hwnd), None)
        if window is None:
            raise DesktopError("desktop_element_gone", "The window is gone; observe again")
        mine = [w for w in windows if w.pid == window.pid]
        tops = self._tops(window.pid)
        chosen = tops
        if len(tops) > 1 or len(mine) > 1:
            chosen = [t for t in tops if t[3] == window.title]
            if len(chosen) != 1 and window.focused:
                active = int(self._a.StateType.ACTIVE)
                chosen = [t for t in chosen or tops if t[3] and t[1] >> active & 1]
        if len(chosen) != 1:
            if chosen:
                raise DesktopError(
                    "desktop_ambiguous_window",
                    "Two windows of that app look the same; focus one first",
                )
            raise DesktopError(
                "desktop_no_accessibility", "That app does not describe its controls to Linux"
            )
        menus = [
            t[0]
            for t in tops
            if not t[3]
            and t[0] != chosen[0][0]
            and t[2] in ("window", "menu", "popup menu")
            and (window.focused or len(mine) == 1)
        ]
        return window, [*((m, (-1 - n,)) for n, m in enumerate(menus)), (chosen[0][0], ())]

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
        text: str = "",
        menu: bool = False,
    ) -> tuple[RawNode, str]:
        """One control from its raw answers, and the toolkit's own word for its role."""
        kind, (number, name, faces) = self._a.StateType, known
        role = self._role(number)

        def on(state: Any) -> bool:
            return bool(flags >> int(state) & 1)

        box: Rect = (window.rect[0], window.rect[1], window.rect[0], window.rect[1])
        popup = menu or (bool(path) and path[0] < 0)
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
        elif pressable and (role not in _TEXTUAL or role == "label" and "clickancestor" in actions):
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
        if value is not None and role in _VALUED:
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
            text="" if password else text,
        )
        return node, role

    def _read(self, wanted: list["_Seen"], window: Window) -> None:
        """Everything about these controls: what every control has in one bundle, then the rest."""
        wanted = [w for w in wanted if w.node is None]
        rows = self._bundle.whole([w.ref for w in wanted])
        having = [
            (w, known, place) for w, (known, place) in zip(wanted, rows, strict=True) if known
        ]
        acting = [w for w, d, _ in having if "Action" in d[2]]
        numbers = [w for w, d, _ in having if "Value" in d[2] and self._role(d[0]) in _VALUED]
        telling = [
            w
            for w, d, _ in having
            if "Text" in d[2]
            and self._role(d[0]) in _READABLE
            and (not d[1] or self._role(d[0]) not in ("label", "heading"))
        ]
        actions = dict(
            zip(map(id, acting), self._bundle.actions([w.ref for w in acting]), strict=True)
        )
        read = self._bundle.values([w.ref for w in numbers]) if numbers else []
        values = dict(zip(map(id, numbers), read, strict=True))
        said = self._bundle.texts([w.ref for w in telling], _MAX_TEXT) if telling else []
        texts = dict(zip(map(id, telling), said, strict=True))
        for seen, known, place in having:
            text = texts.get(id(seen), "")
            if text.count("\ufffc") * 2 > len(text.strip()):
                text = ""  # Only places of other controls, which are listed themselves.
            seen.faces = tuple(known[2])
            seen.node, seen.role = self._raw_node(
                seen.path, seen.ref, window, seen.flags, known, place, actions.get(id(seen), []),
                values.get(id(seen)), text, seen.menu,
            )  # fmt: skip
            if seen.role == "table" and "Table" in seen.faces and not seen.below:
                seen.node = replace(seen.node, text=self._sheet(seen))

    def _sheet(self, seen: "_Seen") -> str:
        """What a spreadsheet shows. It has millions of cells and lists none of them."""
        assert seen.node is not None
        place = self._bundle.extents([seen.ref])[0]
        if place is None or place[2] < 8 or place[3] < 8:
            return ""
        left, top, wide, high = place
        corners = [
            self._bundle.cell(seen.ref, x, y)
            for x, y in ((left + 3, top + 3), (left + wide - 4, top + high - 4))
        ]
        if None in corners:
            return ""
        first, last = self._bundle.spots(seen.ref, [c for c in corners if c is not None])
        if first is None or last is None:
            return ""
        rows = range(first[0], min(last[0] + 1, first[0] + _SHEET[0]))
        columns = range(first[1], min(last[1] + 1, first[1] + _SHEET[1]))
        spots = [(r, c) for r in rows for c in columns]
        cells = self._bundle.grid(seen.ref, spots)
        there = [(s, c) for s, c in zip(spots, cells, strict=True) if c is not None]
        texts = self._bundle.texts([c for _, c in there], 60)
        shown = {s: " ".join(t.split()) for (s, _), t in zip(there, texts, strict=True) if t}
        lines = [" ".join(["row", *(f"{_letters(c)}" for c in columns)])] if shown else []
        for r in rows:
            row = [shown.get((r, c), "") for c in columns]
            while row and not row[-1]:
                row.pop()
            if row:
                lines.append(f"{r + 1}: " + " | ".join(row))
        return "\n".join(lines)[: _SHEET[2]]

    def _walk(
        self,
        root: Ref,
        max_depth: int,
        notes: set[str],
        base: tuple[int, ...] = (),
        menu: bool = False,
    ) -> Iterator["_Seen"]:
        """Pre-order over what is showing. `notes` learns why the walk was cut short. Children are
        asked for in bundles, no more than the walk may still visit."""
        flags = self._bundle.states([root])[0]
        if flags is None:
            return
        stack: list[_Seen | list[tuple[Ref, tuple[int, ...]]]] = [
            _Seen(root, base, flags, [], menu=menu)
        ]
        visits, menus = 0, set[tuple[int, ...]]()
        kind = self._a.StateType
        while stack:
            seen = stack.pop()
            if isinstance(seen, list):  # The rest of a long row, not asked for yet.
                row = self._some(seen, int(kind.SHOWING))
                for one in row:
                    if isinstance(one, _Seen):
                        one.menu = one.path[:-1] in menus
                stack.extend(reversed(row))
                continue
            visits += 1
            if visits > _MAX_VISITS:
                notes.add("nodes")
                return
            yield seen
            if seen.menu or seen.role == "menu":
                menus.add(seen.path)
            if seen.below is None:  # Its neighbours will be asked next: all in one go.
                near = [s for s in seen.group if s.path >= seen.path] or [seen]
                rows = self._bundle.children([s.ref for s in near], _MAX_VISITS)
                for one, inside in zip(near, rows, strict=True):
                    one.below = inside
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
        window, roots = self._roots(hwnd)
        self._listen(roots[-1][0].bus)  # First, so that a change during the reading is heard.
        self._watch_person()  # It needs a moment to know whether somebody is typing.
        if not window.visible:
            self._draw(window)
        notes, items = set[str](), list[_Seen]()
        for root, base in roots:  # Menus first.
            items += self._items(root, base, window, max_depth, notes)
        memory = _Memory(window, roots, items, notes, (max_nodes, max_depth))
        self._memory[hwnd] = memory
        return self._compose(memory)

    def _items(
        self,
        root: Ref,
        base: tuple[int, ...],
        window: Window,
        max_depth: int,
        notes: set[str],
        menu: bool = False,
    ) -> list[_Seen]:
        found = []
        for seen in self._walk(root, max_depth, notes, base, menu):
            if seen.node is None:
                self._read([s for s in seen.group if s.path >= seen.path] or [seen], window)
            if seen.node is not None:  # Else it vanished while being read.
                found.append(seen)
        return found

    @staticmethod
    def _compose(memory: _Memory) -> RawTree:
        max_nodes, _ = memory.limits
        nodes: list[RawNode] = []
        notes = set(memory.notes)
        panes: list[tuple[tuple[int, ...], Rect]] = [((), memory.window.rect)]
        empty: list[tuple[int, ...]] = []  # Boxes without a size: nobody sees what is in them.
        for seen in memory.items:
            node = seen.node
            assert node is not None
            sized = node.rect[0] < node.rect[2] and node.rect[1] < node.rect[3]
            if not node.popup and sized:
                around = [r for p, r in panes if seen.path[: len(p)] == p]
                if not all(overlaps(node.rect, r) for r in around):
                    notes.add("scrolled_out")
                    continue
                if seen.role in ("scroll pane", "viewport"):
                    panes.append((seen.path, node.rect))
            inside_nothing = any(seen.path[: len(p)] == p for p in empty)
            if not sized and not node.popup:
                empty.append(seen.path)
            silent = not node.actions and not node.text
            if silent and inside_nothing:
                continue
            bare = seen.role in _PLAIN or seen.role in _ROWS or node.popup
            if bare and silent and not node.name:
                continue  # A layout box says nothing; its children keep their place and depth.
            if len(nodes) >= max_nodes:
                notes.add("nodes")
                break
            nodes.append(node)
        return RawTree(tuple(nodes), len(memory.items), tuple(sorted(notes, reverse=True)))

    # What changed.

    def _listen(self, bus: str) -> None:
        if self._deaf or self.only_looking:
            return
        try:
            if self._ear is None:
                self._ear = Ear()
            self._ear.listen(bus)
        except (OSError, EOFError, TimeoutError, DesktopError):
            self._deaf, self._ear = True, None

    @property
    def hears(self) -> bool:
        return self._ear is not None

    def _heard(self, seconds: float) -> list[Heard]:
        if self._ear is None:
            return []
        try:
            return self._ear.hear(seconds)
        except (OSError, EOFError):
            self._deaf, self._ear = True, None
            return []

    def after(
        self,
        hwnd: int,
        max_nodes: int,
        max_depth: int,
        windows: frozenset[int],
        patience: float,
        rest: float = 0.03,
    ) -> RawTree:
        """The window once the app has finished with what was just done. The app is asked a small
        question: its answer comes after everything that it said before. When it stays silent for
        a moment (`rest`), what it named is read again. `patience`: how long to wait for a first
        sign that something happened."""
        memory = self._memory.get(hwnd)
        if memory is None or self._ear is None:
            return self.tree(hwnd, max_nodes, max_depth)
        top = memory.roots[-1][0]
        began = last = time.monotonic()
        said: list[Heard] = []
        often: Counter[tuple[str, str]] = Counter()
        while (now := time.monotonic()) < began + 1.2:
            new = self._heard(0.012)
            often.update({(h.path, h.kind) for h in new})
            said += new
            # A clock or a blinking cursor speaks again and again; it is no reason to wait.
            if any(often[h.path, h.kind] <= 4 for h in new):
                last = time.monotonic()
                continue
            self._bundle.states([top])
            if now - last < (rest if said else 0.05):
                continue
            opened = any(w.id not in windows for w in self._compositor.windows())
            if opened or now - began >= patience or self._telling(memory, said):
                break
        tree = self._again(memory, hwnd, said)
        late = self._heard(0)  # Said while it was being read.
        if self._telling(memory, late):
            return self._again(self._memory[hwnd], hwnd, late)
        return tree

    @staticmethod
    def _telling(memory: _Memory, said: list[Heard]) -> bool:
        """More than that a button went down and up again, or that the focus moved."""
        return any(
            h.kind != "StateChanged" or h.detail not in ("focused", "armed", "pressed", "active")
            for h in said
        )

    def _again(self, memory: _Memory, hwnd: int, said: list[Heard]) -> RawTree:
        window, roots = self._roots(hwnd)
        max_nodes, max_depth = memory.limits
        known = {s.ref.path: n for n, s in enumerate(memory.items)}
        if (window.rect, roots[-1]) != (memory.window.rect, memory.roots[-1]):
            return self.tree(hwnd, max_nodes, max_depth)
        kind, items = self._a.StateType, memory.items
        shown = 1 << int(kind.SHOWING)
        flags = self._bundle.states([s.ref for s in items])
        # What it holds is asked for where a text usually changes, and where the app says so.
        named = {n for n in (known.get(told.path) for told in said) if n is not None}
        asked = [n for n, s in enumerate(items) if n in named or s.role in _TELLING or not s.path]
        rows = dict(zip(asked, self._bundle.whole([items[n].ref for n in asked]), strict=True))
        # Containers whose inside may be another one now.
        inside: set[int] = set()
        for told in said:
            at = known.get(told.path)
            if told.kind == "ChildrenChanged" and at is not None:
                inside.add(at)
            elif at is None and (told.kind == "ChildrenChanged" or told.detail in _APPEARS):
                at = self._above(Ref(roots[-1][0].bus, told.path), known)
                if at is None:
                    continue  # In another window of the app, or already gone again.
                inside.add(at)
        dirty: list[_Seen] = []
        for number, (seen, state) in enumerate(zip(items, flags, strict=True)):
            node = seen.node
            assert node is not None
            details, place = rows.get(number, (None, None))
            gone = number in rows and details is None
            if state is None or gone or (state ^ seen.flags) & shown:
                above = self._holder(items, number)
                if above is None:
                    return self.tree(hwnd, max_nodes, max_depth)
                inside.add(above)
                continue
            fresh = replace(seen, flags=state, node=None)
            if state != seen.flags or number in named:
                dirty.append(fresh)
            elif details is not None and (
                details[1] != node.name
                or self._moved(node, place, window)
                or {"Text", "Value", "Table"} & set(seen.faces)
            ):
                dirty.append(fresh)
            else:
                continue
            items[number] = fresh
        if not said and not inside:  # The app said nothing: are the same things still there?
            wide = [s for s in items if s.below]
            now = self._bundle.counts([s.ref for s in wide])
            if any(
                n is not None and min(n, _MAX_VISITS) != len(s.below or ())
                for s, n in zip(wide, now, strict=True)
            ):
                return self.tree(hwnd, max_nodes, max_depth)
        self._read(dirty, window)
        if any(s.node is None for s in dirty):
            return self.tree(hwnd, max_nodes, max_depth)
        if len(inside) > 12:
            return self.tree(hwnd, max_nodes, max_depth)
        notes = set(memory.notes)
        swaps: list[tuple[_Seen, list[_Seen]]] = []
        for at in sorted(inside):
            if any(items[at].path[: len(s.path)] == s.path for s, _ in swaps):
                continue  # Inside another one that is read again as a whole.
            old = items[at]
            swaps.append((old, self._items(old.ref, old.path, window, max_depth, notes, old.menu)))
        for old, new in swaps:
            depth = len(old.path)
            start = next(n for n, s in enumerate(items) if s is old)
            end = start + 1
            while end < len(items) and items[end].path[:depth] == old.path:
                end += 1
            items[start:end] = new
        menus, before = {r for r, _ in roots[:-1]}, {r for r, _ in memory.roots[:-1]}
        if menus != before or [b for _, b in roots] != [b for _, b in memory.roots]:
            items = [s for s in items if not s.path or s.path[0] >= 0]
            opened: list[_Seen] = []
            for root, base in roots[:-1]:
                opened += self._items(root, base, window, max_depth, notes)
            items = [*opened, *items]
        fresh_memory = _Memory(window, roots, items, notes, memory.limits)
        self._memory[hwnd] = fresh_memory
        return self._compose(fresh_memory)

    @staticmethod
    def _holder(items: list[_Seen], number: int) -> int | None:
        """The number of the control that this one lies in."""
        path = items[number].path
        for at in range(number - 1, -1, -1):
            if len(items[at].path) < len(path) and path[: len(items[at].path)] == items[at].path:
                return at
        return None

    def _above(self, ref: Ref, known: dict[str, int]) -> int | None:
        """The nearest known control around something that was not known."""
        for _ in range(12):
            asked = Properties(DBusAddress(ref.path, ref.bus, "org.a11y.atspi.Accessible"))
            row = self._bundle.ask([asked.get("Parent")], "v")[0]
            if row is None or row[0] != "(so)" or not row[1][0]:
                return None
            ref = Ref(*row[1])
            if ref.path in known:
                return known[ref.path]
        return None

    @staticmethod
    def _moved(node: RawNode, place: tuple[int, int, int, int] | None, window: Window) -> bool:
        if place is None or node.popup:
            return False
        left, top = window.rect[0] + place[0], window.rect[1] + place[1]
        return node.rect != (left, top, left + max(0, place[2]), top + max(0, place[3]))

    def _draw(self, window: Window) -> None:
        """Ask for frames for a window that nobody sees, or it would show old controls."""
        if self.only_looking:
            return
        if isinstance(self._compositor, Hyprland) and window.id not in self._drawn:
            self._compositor.keep_drawing(window.id)
            self._drawn.add(window.id)
            time.sleep(0.15)

    def _seen_as(self, hwnd: int, runtime_id: RuntimeId) -> tuple[Window, _Seen] | None:
        """One control, as it is right now. Its object is known by the app's own path of it."""
        window = self._window(hwnd)
        if window is None:
            raise DesktopError("desktop_element_gone", "The window is gone; observe again")
        memory = self._memory.get(hwnd)
        if memory is None:
            self.tree(hwnd, 1500, 60)
            memory = self._memory[hwnd]
        old = next((s for s in memory.items if _rid(s) == runtime_id), None)
        if old is None:
            return None
        flags = self._bundle.states([old.ref])[0]
        if flags is None:
            return None
        seen = replace(old, flags=flags, node=None, group=[])
        self._read([seen], replace(memory.window, rect=window.rect))
        return (window, seen) if seen.node is not None else None

    def find(self, hwnd: int, runtime_id: RuntimeId) -> RawNode | None:
        found = self._seen_as(hwnd, runtime_id)
        return found[1].node if found is not None else None

    def same_row(self, hwnd: int, ids: list[RuntimeId]) -> list[RawNode | None] | None:
        """These controls as they are now, while everything that holds them still holds the same;
        else None, and the whole window has to be read (D201)."""
        memory = self._memory.get(hwnd)
        if memory is None:
            return None
        places = {_rid(s): n for n, s in enumerate(memory.items)}
        if any(i not in places for i in ids):
            return None
        chosen = [memory.items[places[i]] for i in ids]
        holders: dict[int, _Seen] = {}
        for one in ids:
            at: int | None = places[one]
            for _ in range(3):
                at = self._holder(memory.items, at) if at is not None else None
                if at is not None:
                    holders[at] = memory.items[at]
        rows = self._bundle.children([h.ref for h in holders.values()], _MAX_VISITS)
        if any(row != h.below for h, row in zip(holders.values(), rows, strict=True)):
            return None
        flags = self._bundle.states([s.ref for s in chosen])
        fresh = [
            replace(s, flags=f, node=None, group=[]) if f is not None else None
            for s, f in zip(chosen, flags, strict=True)
        ]
        self._read([s for s in fresh if s is not None], memory.window)
        return [s.node if s is not None else None for s in fresh]

    # Acting.

    def _need(self, hwnd: int, runtime_id: RuntimeId) -> _Seen:
        found = self._seen_as(hwnd, runtime_id)
        if found is None:
            raise DesktopError("desktop_element_gone", "The element is gone; observe again")
        return found[1]

    def _press(self, ref: Ref, pid: int, wanted: tuple[str, ...] = _PRESS) -> bool:
        """An app that opens a dialog answers only when the dialog is closed again. Then a new
        window of that app shows that the press arrived."""
        names = self._bundle.actions([ref])[0]
        index = next((names.index(w) for w in wanted if w in names), None)
        if index is None:
            return False
        before = {w.id for w in self._compositor.windows()}
        answer, value = self._bundle.press(ref, index, 0.25)
        end = time.monotonic() + _ANSWER_S
        while answer == "late" and time.monotonic() < end:
            if {w.id for w in self._compositor.windows() if w.pid == pid} - before:
                return True
            time.sleep(0.05)
        if answer == "late":
            raise DesktopError(
                "desktop_action_failed", "The app did not confirm; the action may have happened"
            )
        return answer == "yes" and value is not False

    def _ask(self, ref: Ref, interface: str, method: str, signature: str, *body: Any) -> bool:
        answer, value = self._bundle.one(_call(ref, interface, method, signature, body), 1.5)
        if answer == "late":
            raise DesktopError(
                "desktop_action_failed", "The app did not confirm; the action may have happened"
            )
        return answer == "yes" and value is not False

    def perform(self, hwnd: int, runtime_id: RuntimeId, action: str, value: str | None) -> None:
        seen, found = self._need(hwnd, runtime_id), self._window(hwnd)
        ref, text, pid = seen.ref, value or "", found.pid if found is not None else 0
        if action == "value" and seen.role in _NUMBERS and "Value" in seen.faces:
            self._set_number(ref, text)  # Its text alone would not count until Enter.
            return
        if action == "value":
            around = self._parent(ref) if "\n" in text else None
            done = self._ask(ref, "EditableText", "SetTextContents", "s", text)
            if done and not self._until(lambda: self._holds(ref, text, around)):
                raise DesktopError(
                    "desktop_not_taken", "The field holds another text than the one Zoro set"
                )
        elif action == "select":
            done = self._select(ref, pid)
        elif action in ("expand", "collapse"):
            is_open = bool(seen.flags >> int(self._a.StateType.EXPANDED) & 1)
            if is_open == (action == "expand"):
                return
            done = self._press(ref, pid, ("expand or contract", "expand", *_PRESS))
        else:
            done = self._press(ref, pid)
        if not done:
            raise DesktopError("desktop_action_failed", "The app refused the action")

    def _select(self, ref: Ref, pid: int) -> bool:
        asked = Properties(DBusAddress(ref.path, ref.bus, "org.a11y.atspi.Accessible"))
        parent = self._bundle.ask([asked.get("Parent")], "v")[0]
        index = self._bundle.ask([_call(ref, "Accessible", "GetIndexInParent")], "i")[0]
        if parent is None or parent[0] != "(so)" or not parent[1][0] or index is None:
            raise DesktopError("desktop_no_pattern", "The list does not support selecting")
        holder = Ref(*parent[1])
        details = self._bundle.details([holder])[0]
        if details is None or "Selection" not in details[2]:
            if self._press(ref, pid):
                return True
            raise DesktopError("desktop_no_pattern", "The list does not support selecting")
        self._bundle.one(_call(holder, "Selection", "ClearSelection"), 1.0)
        return self._ask(holder, "Selection", "SelectChild", "i", index)

    def _parent(self, ref: Ref) -> Ref | None:
        asked = Properties(DBusAddress(ref.path, ref.bus, "org.a11y.atspi.Accessible"))
        row = self._bundle.ask([asked.get("Parent")], "v")[0]
        return Ref(*row[1]) if row is not None and row[0] == "(so)" and row[1][0] else None

    def _holds(self, ref: Ref, text: str, around: Ref | None = None) -> bool:
        """An office program makes a paragraph of each line: then they stand one after the other
        in the box `around` them."""
        if self._bundle.texts([ref], len(text) + 1)[0] == text:
            return True
        lines = text.split("\n")
        if around is None or len(lines) < 2:
            return False
        inside = [c for c in self._bundle.children([around], _MAX_VISITS)[0] if c is not None]
        now = self._bundle.texts(inside, max(map(len, lines)) + 1)
        return any(now[n : n + len(lines)] == lines for n in range(len(now) - len(lines) + 1))

    def _set_number(self, ref: Ref, text: str) -> None:
        """A slider or a number field. What it shows afterwards decides."""
        try:
            wanted = float(text.strip().rstrip("%").replace(",", "."))
        except ValueError:
            raise DesktopError("desktop_not_taken", "This control takes only a number") from None
        value = Properties(DBusAddress(ref.path, ref.bus, "org.a11y.atspi.Value"))
        self._bundle.one(value.set("CurrentValue", "d", wanted), 1.5)
        if not self._until(lambda: self._bundle.values([ref])[0] == wanted):
            now = self._bundle.values([ref])[0]
            shown = "nothing" if now is None else f"{now:g}"
            raise DesktopError("desktop_not_taken", f"The control shows {shown}, not {wanted:g}")

    def _until(self, check: Any, seconds: float = 1.0) -> bool:
        end = time.monotonic() + seconds
        while not check():
            if time.monotonic() > end:
                return False
            time.sleep(0.01)
        return True

    def focus_window(self, hwnd: int) -> bool:
        self._compositor.focus(hwnd)
        return self._until(lambda: self.foreground() == hwnd)

    def focus_element(self, hwnd: int, runtime_id: RuntimeId) -> bool:
        ref = self._focus = self._need(hwnd, runtime_id).ref
        if self._has_focus(ref):
            return True
        self._bundle.one(_call(ref, "Component", "GrabFocus"), 1.0)
        # The one control is watched; the caller then checks the whole window once.
        return self._until(lambda: self._has_focus(ref), 0.6)

    def focused(self) -> tuple[int, RuntimeId] | None:
        front, last_ref = self.foreground(), self._focus
        if not front:
            return None
        memory = self._memory.get(front)
        flag = int(self._a.StateType.FOCUSED)
        if last_ref is not None and memory is not None and not self._telling_focus():
            flags = self._bundle.states([s.ref for s in memory.items])
            on = [
                s
                for s, f in zip(memory.items, flags, strict=True)
                if f is not None and f >> flag & 1
            ]
            if on and on[-1].ref == last_ref and _one_line(on):
                return front, _rid(on[-1])
        _, roots = self._roots(front)
        found = [s for s in self._walk(roots[-1][0], 60, set()) if s.flags >> flag & 1]
        if not found or not _one_line(found):
            return None  # Two controls say so: nobody knows where the keys would go.
        last = found[-1]  # The deepest focused object.
        rid = _rid(last)
        memory = self._memory.get(front)
        if memory is None or all(_rid(s) != rid for s in memory.items):
            self.tree(front, *(memory.limits if memory is not None else (1500, 60)))
        return front, rid

    def _telling_focus(self) -> bool:
        """Whether the app said that the focus went somewhere. Without an ear nobody knows."""
        if self._ear is None or self._focus is None:
            return True
        said = [h for h in self._heard(0) if h.detail == "focused"]
        return any(h.path != self._focus.path for h in said)

    def _has_focus(self, ref: Ref) -> bool:
        flags = self._bundle.states([ref])[0]
        return flags is not None and bool(flags >> int(self._a.StateType.FOCUSED) & 1)

    def hit(
        self, hwnd: int, runtime_id: RuntimeId, x: int, y: int, inside: bool = False
    ) -> str | None:
        """The name under the point if a click there surely lands in this element, else None."""
        if covering(self._compositor.windows(), self._compositor.overlays(), x, y) != hwnd:
            return None
        memory = self._memory.get(hwnd)
        if memory is None or self._ear is None or self._heard(0):
            self.tree(hwnd, *(memory.limits if memory is not None else (1500, 60)))
            memory = self._memory[hwnd]
        window, items = self._window(hwnd), memory.items
        if window is None:
            return None
        flags = self._bundle.states([s.ref for s in items])
        boxes = self._bundle.extents([s.ref for s in items])
        top = next((b for s, b in zip(items, boxes, strict=True) if not s.path), None)
        width, height = window.rect[2] - window.rect[0], window.rect[3] - window.rect[1]
        if top is None or abs(top[2] - width) > 2 or abs(top[3] - height) > 2:
            return None  # The app draws its own shadow, so its coordinates are shifted.
        under: list[_Seen] = []
        shown = int(self._a.StateType.SHOWING)
        for seen, state, box in zip(items, flags, boxes, strict=True):
            if box is None or state is None or seen.path and seen.path[0] < 0:
                continue
            if max(box[2:]) > _NO_SIZE and _nameless(seen):
                continue  # GTK gives chance numbers for a box that was never laid out.
            if state >> shown & 1 or seen.flags >> shown & 1 == 0:
                left, up = window.rect[0] + box[0], window.rect[1] + box[1]
                if contains((left, up, left + max(0, box[2]), up + max(0, box[3])), x, y):
                    under.append(replace(seen, flags=state, node=None, group=[]))
        self._read(under[-1:], window)
        if not under or under[-1].node is None:
            return None
        last, path = under[-1].node, tuple(runtime_id[:-1])
        if last.runtime_id == runtime_id:
            return last.name
        inert = set(last.actions) <= {"text"}  # A label inside it, not another control.
        if tuple(last.runtime_id[: len(path)]) == path:
            return last.name if inert or inside else None
        # An empty box may lie over a list only to hold a hint. The app knows what gets the click.
        if _nameless(under[-1]):
            picked = self._picked(items, x - window.rect[0], y - window.rect[1])
            if picked is not None and picked.node is not None and picked.path[: len(path)] == path:
                plain = set(picked.node.actions) <= {"text"}
                if picked.path == path or plain or inside:
                    return picked.node.name
        return None

    def _picked(self, items: list["_Seen"], x: int, y: int) -> "_Seen | None":
        """The control that the app itself names for a point of its window."""
        known = {s.ref: s for s in items}
        at = next((s.ref for s in items if not s.path), None)
        found = None
        for _ in range(60):
            if at is None:
                break
            asked = _call(at, "Component", "GetAccessibleAtPoint", "iiu", (x, y, 1))
            answer = self._bundle.ask([asked], "(so)")[0]
            below = Ref(*answer) if answer is not None and answer[0] else None
            if below is None or below == at or below not in known:
                break
            found, at = known[below], below
        return found

    def click(self, x: int, y: int) -> None:
        self.mouse(self.foreground(), "left", x, y, (0, 0))

    def mouse(self, hwnd: int, kind: str, x: int, y: int, end: tuple[int, int]) -> None:
        from zoro.desktop import wayland

        rects = [m.rect for m in self._compositor.monitors()]
        layout = (
            min(r[0] for r in rects), min(r[1] for r in rects),
            max(r[2] for r in rects), max(r[3] for r in rects),
        )  # fmt: skip

        self._begin()

        def still() -> bool:
            """Asked when the pointer is there, right before the button goes down."""
            windows, layers = self._compositor.windows(), self._compositor.overlays()
            points = [(x, y), end] if kind == "drag" else [(x, y)]
            return self.foreground() == hwnd and all(
                covering(windows, layers, *point) == hwnd for point in points
            )

        def at() -> tuple[int, int] | None:
            if self.stopped.is_set():
                raise DesktopError("desktop_stopped", "You stopped it")
            return self._compositor.pointer()

        if self._mouse is None or self._mouse.layout != layout:
            if self._mouse is not None:
                self._mouse.close()
            self._mouse = wayland.Mouse(layout, at)
        try:
            if kind == "scroll":
                wayland.scroll(self._mouse, x, y, still, *end)
            elif kind == "drag":
                wayland.drag(self._mouse, (x, y), end, still)
            else:
                button, times = (
                    ("right", 1) if kind == "right" else ("left", 1 + (kind == "double"))
                )
                wayland.click(self._mouse, x, y, still, button, times)
        except BaseException:  # The next one starts with a new pointer.
            self._mouse.close()
            self._mouse = None
            raise
        finally:
            self._acted(self._compositor.pointer())

    def _begin(self) -> None:
        """Right before Zoro's own input: what begins from here on is Zoro."""
        if self._person is not None:
            try:
                self._begun = int(self._person.began())
            except OSError:
                self._person = None

    def _acted(self, pointer: tuple[int, int] | None = None) -> None:
        """Zoro's own input is not the person's."""
        self._own_input = time.monotonic()
        if self._person is not None:
            try:
                self._own_begun += int(self._person.began()) - self._begun
            except OSError:
                self._person = None
        if pointer is not None:
            self._own_pointer = pointer

    def keys_to(self, hwnd: int, strokes: tuple[Stroke, ...]) -> None:
        window = self._window(hwnd)
        if not isinstance(self._compositor, Hyprland) or window is None or window.x11:
            raise DesktopError(
                "desktop_not_foreground", "Keys can go only to the front window here; focus it"
            )
        us = self._compositor.layout() == "us"
        keys = [_shortcut(kind, value, us) for kind, value in strokes]
        self._draw(window)
        if us:  # A numbered key means the same on every US keyboard, and one is surely there.
            self._board().ready()
        for mods, key in keys:
            if self.stopped.is_set():
                raise DesktopError("desktop_stopped", "You stopped it; part of the keys was typed")
            self._compositor.key_to(hwnd, mods, key)
            time.sleep(0.01)
        self._acted()

    def _board(self) -> Any:
        from zoro.desktop.wayland import Keyboard

        if self._keyboard is None:
            self._keyboard = Keyboard()
        return self._keyboard

    def keys(self, strokes: tuple[Stroke, ...], to_window: bool = False) -> None:
        from zoro.desktop.service import FINANCIAL

        front, last = self.foreground(), None if to_window else self._focus

        def may_go_on() -> bool:
            if self.foreground() != front:
                return False
            if last is not None and self._has_focus(last):
                return True  # Nothing moved: it was checked right before the first key.
            pair = self.focused()
            if pair is None and to_window:  # The card names the window, not one control.
                known = self._memory.get(front)
                items = known.items if known is not None else []
                nodes = [s.node for s in items if s.node is not None]
                return not any(n.password for n in nodes)
            if pair is None or pair[0] != front:
                return False
            node = self.find(*pair)
            if node is None or node.password:
                return False
            return node.role in ("window", "document") or not FINANCIAL.search(node.name)

        self._begin()
        names = [_key(kind, value) for kind, value in strokes]
        try:
            self._board().type(names, may_go_on, self.stopped.is_set)
        except BaseException:
            if self._keyboard is not None:
                self._keyboard.close()
            self._keyboard = None
            raise
        finally:
            self._acted()

    def selected_text(self, hwnd: int, runtime_id: RuntimeId, limit: int) -> str | None:
        seen = self._need(hwnd, runtime_id)
        if "Text" not in seen.faces:
            return None
        return self._bundle.between(seen.ref, limit)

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
        # grim itself shrinks it, with all points counted: small text stays readable.
        scale = f"{min(1.0, MAX_PICTURE / max(wide, high, 1)):.4f}"
        width, height, pixels = pictures.read(
            self._grim(program, ["-t", "ppm", "-s", scale, "-T", window.handle])
        )
        # A picture of another shape would come from a window that is just being changed.
        if abs(width * high - height * wide) > 4 * max(width, height, wide, high):
            raise DesktopError("desktop_element_moved", "The window is changing; look again")
        return pictures.png(width, height, pixels), "image/png", width, height

    def eyes(self, hwnd: int) -> "Eyes | None":
        """D209: pictures of this window that come only when it changes, or None where the desktop
        has no such thing. Opened right before an action and closed after its effect was seen."""
        from zoro.desktop.eyes import Eyes

        window = self._window(hwnd)
        if window is None or not window.handle:
            return None
        try:
            eyes = Eyes(window.handle)
        except (DesktopError, OSError):
            return None
        wide, high = window.rect[2] - window.rect[0], window.rect[3] - window.rect[1]
        if abs(eyes.size[0] * high - eyes.size[1] * wide) > 4 * max(*eyes.size, wide, high):
            eyes.close()
            return None
        return eyes

    def part(self, hwnd: int, rect: Rect) -> tuple[bytes, int, int, bytes]:
        program = shutil.which("grim")
        if program is None:
            raise DesktopError("desktop_unavailable", "Pictures of windows need the grim package")
        left, top, right, bottom = rect
        behind = self._window(hwnd)
        if behind is not None and behind.handle and not behind.focused:
            self._draw(behind)
            wide, high, pixels = pictures.read(
                self._grim(program, ["-t", "ppm", "-s", str(ZOOM), "-T", behind.handle])
            )
            x, y = (left - behind.rect[0]) * ZOOM, (top - behind.rect[1]) * ZOOM
            width, height = (right - left) * ZOOM, (bottom - top) * ZOOM
            full = (behind.rect[2] - behind.rect[0]) * ZOOM
            if abs(wide - full) > 2 * ZOOM or x + width > wide or y + height > high:
                raise DesktopError("desktop_element_moved", "The window is changing; look again")
            pixels = pictures.cut(wide, pixels, (x, y, x + width, y + height))
            return pictures.png(width, height, pixels), width, height, pixels
        window = self._clear(hwnd, rect)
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
        with contextlib.suppress(DesktopError, OSError):
            self.hold_focus(0, False)  # Never stays after Zoro.
        self._bundle.close()
        if self._ear is not None:
            self._ear.close()
        for one in (self._person, self._mouse, self._keyboard):
            if one is not None:
                one.close()
