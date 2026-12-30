"""A fake UI Automation backend: the desktop suite runs off Windows with no real UI."""

import threading
from dataclasses import dataclass, field, replace

from zoro.desktop.backend import DesktopError, RawNode, RawTree, RawWindow
from zoro.desktop.geometry import Monitor

MEDIUM, HIGH = 0x2000, 0x3000
OWN_PID = 4242


def node(rid, role, name, rect, *, depth=1, actions=(), states=(), **flags):
    return RawNode(
        runtime_id=tuple(rid),
        role=role,
        name=name,
        automation_id=flags.pop("automation_id", ""),
        enabled=flags.pop("enabled", True),
        focused=flags.pop("focused", False),
        offscreen=flags.pop("offscreen", False),
        password=flags.pop("password", False),
        rect=tuple(rect),
        depth=depth,
        actions=tuple(actions),
        states=tuple(states),
        popup=flags.pop("popup", False),
    )


def demo_nodes():
    """The fake 'Form' window: the same controls as tests/desktop_app.py."""
    return [
        node((42, 1), "window", "Zoro desktop test", (100, 100, 700, 500), depth=0),
        node((42, 2), "button", "Add one", (120, 120, 220, 150), actions=("invoke",)),
        node((42, 3), "edit", "Name", (120, 170, 420, 195), actions=("value",)),
        node((42, 4), "edit", "Secret", (120, 210, 420, 235), actions=("value",), password=True),
        node((42, 5), "checkbox", "Remember me", (120, 250, 320, 275), actions=("toggle",)),
        node((42, 6), "list", "Colour", (120, 290, 320, 360)),
        node((42, 7), "listitem", "Red", (121, 291, 319, 310), depth=2, actions=("select",)),
        node((42, 8), "listitem", "Green", (121, 311, 319, 330), depth=2, actions=("select",)),
        node((42, 9), "combobox", "Size", (120, 380, 320, 405), actions=("expand",)),
        node((42, 10), "button", "Buy now", (120, 420, 220, 450), actions=("invoke",)),
        node((42, 11), "button", "Drawn", (240, 120, 340, 150)),  # no pattern: input fallback
    ]


@dataclass
class FakeDesktop:
    """Synchronous; called only on the zoro-uia worker thread, which the tests check."""

    windows_list: list = field(default_factory=list)
    trees: dict = field(default_factory=dict)
    monitors_list: list = field(
        default_factory=lambda: [
            Monitor(index=0, rect=(0, 0, 2880, 1800), dpi=192, primary=True),
            Monitor(index=1, rect=(-1920, 0, 0, 1080), dpi=96, primary=False),
        ]
    )
    foreground_hwnd: int = 10
    focused_pair: tuple | None = None
    own_integrity_rid: int | None = MEDIUM
    point_owner: dict = field(default_factory=dict)
    selection: str | None = None
    performed: list = field(default_factory=list)
    clicks: list = field(default_factory=list)
    key_log: list = field(default_factory=list)
    launched: list = field(default_factory=list)
    threads: set = field(default_factory=set)
    children: set = field(default_factory=set)  # PIDs that descend from Zoro
    gate: threading.Event | None = None  # When set, tree() blocks until released.
    focus_ok: bool = True
    closed: bool = False
    mouse_log: list = field(default_factory=list)
    hidden_keys: list = field(default_factory=list)
    block: str | None = None  # "locked" or "prompt"
    can_hide: bool = False  # Hyprland: keys can go to a window behind.
    busy: int = 0  # How many more times the person is still typing.
    effect: object = None  # Called with (kind, ...) after each action, to change the window.
    parts: list = field(default_factory=list)  # Pixels for the next zoomed pictures.

    def __post_init__(self):
        if not self.windows_list:
            self.windows_list = [
                RawWindow(
                    10, "Zoro desktop test", 900, "desktopapp.exe", MEDIUM, (100, 100, 700, 500)
                ),
                RawWindow(11, "Inbox - private subject", 901, "mail.exe", MEDIUM, (0, 0, 800, 600)),
                RawWindow(12, "Admin console", 902, "admintool.exe", HIGH, (0, 0, 500, 500)),
                RawWindow(13, "Zoro", OWN_PID, "python.exe", MEDIUM, (0, 0, 400, 300)),
            ]
        if not self.trees:
            self.trees = {
                10: demo_nodes(),
                11: [node((7, 1), "window", "Inbox", (0, 0, 800, 600), depth=0)],
            }

    def _seen(self):
        self.threads.add(threading.current_thread().name)

    # The DesktopBackend protocol.

    def own_pid(self):
        return OWN_PID

    def owned(self, pid):
        return pid == OWN_PID or pid in self.children

    def own_integrity(self):
        return self.own_integrity_rid

    def monitors(self):
        self._seen()
        return list(self.monitors_list)

    def windows(self, limit):
        self._seen()
        return list(self.windows_list[:limit])

    def window(self, hwnd):
        self._seen()
        return next((w for w in self.windows_list if w.hwnd == hwnd), None)

    def foreground(self):
        return self.foreground_hwnd

    def tree(self, hwnd, max_nodes, max_depth):
        self._seen()
        if self.gate is not None:
            self.gate.wait(5)
        nodes, truncated = [], []
        for item in self.trees.get(hwnd, []):
            if item.depth > max_depth:
                if "depth" not in truncated:
                    truncated.append("depth")
                continue
            if len(nodes) >= max_nodes:
                truncated.append("nodes")
                break
            nodes.append(item)
        return RawTree(nodes=tuple(nodes), seen=len(nodes), truncated=tuple(truncated))

    def find(self, hwnd, runtime_id):
        self._seen()
        return next(
            (n for n in self.trees.get(hwnd, []) if n.runtime_id == tuple(runtime_id)), None
        )

    def perform(self, hwnd, runtime_id, action, value):
        self._seen()
        found = self.find(hwnd, runtime_id)
        wanted = {
            "value": "value",
            "invoke": "invoke",
            "toggle": "toggle",
            "select": "select",
            "expand": "expand",
            "collapse": "expand",
        }[action]
        if found is None or wanted not in found.actions:
            raise DesktopError("desktop_no_pattern", "missing")
        self.performed.append((hwnd, tuple(runtime_id), action, value))
        self._happen(action, tuple(runtime_id))

    def focus_window(self, hwnd):
        self._seen()
        if self.focus_ok:
            self.foreground_hwnd = hwnd
        return self.focus_ok

    def focus_element(self, hwnd, runtime_id):
        self._seen()
        if self.focus_ok:
            self.focused_pair = (hwnd, tuple(runtime_id))
            self.foreground_hwnd = hwnd
        return self.focus_ok

    def focused(self):
        return self.focused_pair

    def element_at(self, x, y):
        return self.point_owner.get((x, y))

    def hit(self, hwnd, runtime_id, x, y, inside=False):
        if self.element_at(x, y) != runtime_id:
            return None
        return next(n.name for n in self.trees[hwnd] if n.runtime_id == runtime_id)

    def click(self, x, y):
        self._seen()
        self.clicks.append((x, y))

    def keys(self, strokes):
        self._seen()
        self.key_log.append(tuple(strokes))

    def mouse(self, hwnd, kind, x, y, end):
        self._seen()
        self.mouse_log.append((hwnd, kind, x, y, end))
        self._happen(kind, (x, y))

    def keys_to(self, hwnd, strokes):
        self._seen()
        self.hidden_keys.append((hwnd, tuple(strokes)))

    def background(self):
        return self.can_hide

    def blocked(self):
        self._seen()
        return self.block

    def quiet(self, seconds):
        self._seen()
        self.busy -= 1
        return self.busy < 0

    def watch(self, hwnd):
        return self.foreground_hwnd, "1", (5, 5)

    def part(self, hwnd, rect):
        self._seen()
        width, height = rect[2] - rect[0], rect[3] - rect[1]
        make = self.parts.pop(0) if self.parts else _dots
        return b"png", width, height, make(width, height)

    def _happen(self, *what):
        if self.effect is not None:
            self.effect(*what)

    def selected_text(self, hwnd, runtime_id, limit):
        self._seen()
        return None if self.selection is None else self.selection[:limit]

    def capture(self, hwnd):
        self._seen()
        return b"\xff\xd8picture", "image/jpeg", 600, 400

    def launch(self, entry, hidden=False):
        self._seen()
        self.launched.append((entry.name, "hidden") if hidden else entry.name)

    def close(self):
        self.closed = True

    # Test helpers.

    def move(self, rid, dx):
        tree = self.trees[10]
        index = next(i for i, n in enumerate(tree) if n.runtime_id == rid)
        rect = tree[index].rect
        tree[index] = replace(tree[index], rect=(rect[0] + dx, rect[1], rect[2] + dx, rect[3]))

    def remove(self, rid):
        self.trees[10] = [n for n in self.trees[10] if n.runtime_id != rid]

    def set_node(self, rid, **changes):
        tree = self.trees[10]
        index = next(i for i, n in enumerate(tree) if n.runtime_id == rid)
        tree[index] = replace(tree[index], **changes)


def _dots(width, height):
    """A picture with something to see everywhere."""
    points = ((x, y) for y in range(height) for x in range(width))
    return bytes((x * 7 + y * 13 + c) % 256 for x, y in points for c in b"abc")


class FakeHighlighter:
    def __init__(self):
        self.shown = []
        self.open = []

    def show(self, rect):
        handle = FakeHandle(self, rect)
        self.shown.append(rect)
        self.open.append(handle)
        return handle

    def close_all(self):
        for handle in list(self.open):
            handle.close()


class FakeHandle:
    def __init__(self, owner, rect):
        self.owner, self.rect = owner, rect

    def close(self):
        if self in self.owner.open:
            self.owner.open.remove(self)
