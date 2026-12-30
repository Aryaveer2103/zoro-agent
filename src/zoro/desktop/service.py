"""Desktop control on the asyncio loop: snapshots, element bindings, checks and actions.

The loop thread owns all controller state. Backend calls run as jobs on the zoro-uia
worker; a job that acts re-resolves and re-checks its element inside the same job, so no
other UIA call runs between the check and the action (D56).
"""

import asyncio
import contextlib
import json
import re
import sys
import threading
import unicodedata
from collections import Counter
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import Field

from zoro.contracts import Model, Picture
from zoro.desktop import pictures
from zoro.desktop.apps import AllowList, App
from zoro.desktop.backend import (
    DesktopBackend,
    DesktopError,
    Highlighter,
    HighlightHandle,
    RawNode,
    RawTree,
    RawWindow,
    RuntimeId,
)
from zoro.desktop.geometry import Monitor, Rect, center, contains, monitor_for
from zoro.desktop.guard import is_password_manager
from zoro.desktop.hand import Hand
from zoro.desktop.keys import Stroke
from zoro.desktop.worker import UiaWorker
from zoro.policy.approvals import _DIRECTION
from zoro.tools.base import ToolCall

MAX_NODES = 700
MAX_DEPTH = 60  # GTK 4, Chromium and LibreOffice put their content 20 to 30 boxes deep (D202).
MAX_ELEMENT_BYTES = 7000  # Of the short lines that the model reads, not of the record.
MAX_WINDOWS = 40
MAX_MONITORS = 8
MAX_SELECTED = 2000
NAME_CHARS = 80
AUTOMATION_ID_CHARS = 64
TITLE_CHARS = 120
_WINDOW_IDS = 256
# Rule 23 defence in depth: a control with one of these words is never acted on. Approval
# remains the guard; this list is not a guarantee.
FINANCIAL = re.compile(
    r"\b(buy|purchase|pay|payment|checkout|check out|subscribe|place order|add funds|donate)\b",
    re.IGNORECASE,
)
_FALLBACK_BLOCKERS = frozenset({"invoke", "toggle", "select", "expand", "value"})


def clean(text: str, limit: int) -> str:
    """One line, no control or direction characters, capped (page/UI text is untrusted)."""
    text = text.replace("\u200b", "").replace("\ufeff", "")  # Nobody sees these.
    kept = "".join(
        c for c in text if c not in _DIRECTION and (c.isspace() or unicodedata.category(c) != "Cc")
    )
    return " ".join(kept.split())[:limit].rstrip()


def _clean_block(text: str) -> str:
    """Selected text keeps line breaks and tabs; other controls and direction marks go."""
    return "".join(
        c
        for c in text
        if c not in _DIRECTION and (c in "\n\t" or unicodedata.category(c) not in ("Cc", "Cf"))
    )


class WindowView(Model):
    id: str
    title: str
    process: str
    pid: int
    elevated: bool
    allowed: bool


class WindowList(Model):
    windows: list[WindowView]
    truncated: bool
    untrusted: bool = True


class SnapshotWindow(Model):
    id: str
    title: str
    process: str
    pid: int
    elevated: bool


class MonitorView(Model):
    index: int
    rect: list[int]
    dpi: int
    primary: bool


class ElementView(Model):
    id: str
    role: str
    name: str
    automation_id: str
    state: list[str]
    rect: list[int]
    monitor: int | None
    depth: int
    actions: list[str]
    text: str = ""  # What a paragraph, a field or a sheet holds, or the start of it.


class Snapshot(Model):
    snapshot: str
    window: SnapshotWindow
    monitors: list[MonitorView]
    elements: list[ElementView]
    truncated: bool
    truncation: list[str]
    nodes_seen: int
    untrusted: bool = True


class SelectedText(Model):
    text: str
    window: str
    truncated: bool
    untrusted: bool = True


type Method = Literal["pattern", "input", "uri", "exe", "focus"]


class Change(Model):
    """What the window shows differently now. IDs that are not named here stay as they were."""

    changed: list[ElementView] = Field(default_factory=list)  # New or different controls.
    gone: list[str] = Field(default_factory=list)
    new_windows: list[str] = Field(default_factory=list)
    more: bool = False  # Not all of it is listed here; observe for the rest.
    # The new window, already read, when there is exactly one. Only its IDs work then.
    opened: Snapshot | None = None


class ActionResult(Model):
    done: bool = True
    action: str
    method: Method
    snapshot_stale: bool = Field(default=True)
    now: Change | None = None
    note: str | None = None
    untrusted: bool = True
    picture: Picture | None = Field(default=None, exclude=True, repr=False)


class ShowResult(Model):
    """D196. Something changed in the window: most likely the person did the step."""

    person_acted: bool
    snapshot_stale: bool
    now: Change | None = None
    note: str | None = None
    untrusted: bool = True


class StepsResult(Model):
    """D193. `ran` counts the steps that were done; `stopped` says why the rest was not."""

    done: bool
    ran: int
    of: int
    stopped: str | None = None
    snapshot_stale: bool = True
    now: Change | None = None
    note: str | None = None
    untrusted: bool = True
    picture: Picture | None = Field(default=None, exclude=True, repr=False)


@dataclass(frozen=True)
class ElementBinding:
    """Trusted: what one element ID meant in one snapshot. The model never sees it."""

    element_id: str
    snapshot: int
    hwnd: int
    pid: int
    window: str  # cleaned "title (process)"
    runtime_id: RuntimeId
    rect: Rect
    role: str
    name: str  # as UIA reported it, compared exactly before acting
    shown_name: str
    password: bool
    actions: tuple[str, ...]
    popup: bool = False
    states: tuple[str, ...] = ()
    near: tuple[str, ...] = ()  # The texts in the same row: which "Delete" this is.
    twin: bool = False  # Another control of the window has the same role and name.
    near_ids: tuple[RuntimeId, ...] = ()
    text: str = ""  # What it held then.

    @property
    def beside(self) -> str:
        """For the card: its row, when the name does not say which one it is. Quotes inside a text
        are marked, so that a name cannot pretend to be in another row."""
        if not self.near or not (self.twin or not self.shown_name):
            return ""
        out = ""
        for text in self.near[:3]:
            quoted = json.dumps(
                text if len(text) <= 40 else text[:39] + "\u2026", ensure_ascii=False
            )
            if len(json.dumps(out + quoted)) > 600:  # A card has room for so much.
                break
            out += (", " if out else " beside ") + quoted
        return out

    @property
    def target(self) -> str:
        return f"{self.role} {json.dumps(self.shown_name, ensure_ascii=False)}{self.beside}"

    @property
    def switch(self) -> str:
        """What a toggle does, in words."""
        now = next((s for s in self.states if s in ("on", "off")), None)
        return f"from {now} to {'off' if now == 'on' else 'on'}" if now else "to its other state"


@dataclass(frozen=True)
class Step:
    """One prepared step of a list. The model's IDs are already resolved."""

    action: str
    binding: ElementBinding
    value: "Value" = None


@dataclass(frozen=True)
class Scroll:
    direction: Literal["up", "down", "left", "right"]
    amount: int = 5  # Notches of a wheel.
    to_end: bool = False


type Value = str | bool | Scroll | ElementBinding | None


@dataclass(frozen=True)
class View:
    """Trusted: what one zoomed picture showed, for a click in it (D195)."""

    number: int
    hwnd: int
    pid: int
    window: str
    whole: Rect  # The window when the picture was taken.
    rect: Rect  # The part that the picture shows.
    scale: int
    width: int
    height: int
    data: bytes
    pixels: bytes
    first: tuple[int, int] = (0, 0)  # The point that was zoomed at: the model's first answer.
    looks: int = 1  # How many times it zoomed for this one.


@dataclass(frozen=True)
class Overview:
    """Trusted: the last picture that was not zoomed. A window, or the part of it that changed."""

    hwnd: int
    pid: int
    whole: Rect
    rect: Rect
    width: int
    height: int


@dataclass(frozen=True)
class WindowBinding:
    window_id: str
    hwnd: int
    pid: int
    shown: str


class Pointer:
    """The approval-time highlight. close() is idempotent and safe on any path."""

    def __init__(self) -> None:
        self._task: asyncio.Task[None] | None = None
        self._handle: HighlightHandle | None = None
        self._lock = threading.Lock()  # attach() runs on a helper thread, close() on the loop.
        self.closed = False

    def attach(self, handle: HighlightHandle) -> None:
        """Keep the outline, or close it at once if the card already ended."""
        with self._lock:
            if not self.closed:
                self._handle = handle
                return
        handle.close()

    def close(self) -> None:
        with self._lock:
            self.closed = True
            handle, self._handle = self._handle, None
        if self._task is not None:
            self._task.cancel()
        if handle is not None:
            handle.close()


def _default_backend() -> DesktopBackend:
    if sys.platform != "win32":
        from zoro.desktop.atspi import AtspiBackend

        return AtspiBackend()
    from zoro.desktop.uia import UiaBackend  # Lazy: comtypes loads on the worker thread only.

    return UiaBackend()


class DesktopController:
    # The mouse beyond a click, background work and pictures exist only on Linux (D192-D195).
    full_hands = sys.platform.startswith("linux")

    def __init__(
        self,
        allow: AllowList,
        *,
        backend_factory: Callable[[], DesktopBackend] = _default_backend,
        highlighter: Highlighter | None = None,
        queue_size: int = 4,
        observe_timeout_s: float = 5.0,
        act_timeout_s: float = 10.0,
        point_timeout_s: float = 2.0,
        pause_s: float = 30.0,
        show_s: float = 45.0,
    ):
        self.allow = allow
        self.hand: Hand | None = None  # D231: the window the person gave to this task.
        self.away = False  # The person is not there: what needs no question should not wait.
        self._real_backend = backend_factory is _default_backend
        self._worker = UiaWorker(backend_factory, queue_size=queue_size)
        self._highlighter = highlighter
        self._observe_s = observe_timeout_s
        self._act_s = act_timeout_s
        self._point_s = point_timeout_s
        self._pause_s, self._show_s = pause_s, show_s
        self._ids = 0  # The last element number of the current snapshot.
        self._shown: dict[str, ElementView] = {}
        self._left_out: set[tuple[RuntimeId, str, str]] = set()
        self._views: dict[str, View] = {}
        self._looked: Overview | None = None
        self._menu: tuple[tuple[Step, ...], frozenset[RuntimeId]] = ((), frozenset())
        # Whether pictures may go to the chosen model now. Set with the look tools (D209).
        self.sends_pictures: Callable[[], bool] = lambda: False
        self._view_seq = 0
        self._snapshot_seq = 0
        self._snapshot: int | None = None
        self._elements: dict[str, ElementBinding] = {}
        self._window_ids: dict[tuple[int, int], str] = {}
        self._windows: dict[str, WindowBinding] = {}
        self._pointers: set[Pointer] = set()

    async def __aenter__(self) -> "DesktopController":
        if self._real_backend:
            from zoro import platform
            from zoro.platform import Feature

            if not platform.available(Feature.DESKTOP):  # D127: before the worker or comtypes.
                refusal = platform.refusal(Feature.DESKTOP)
                raise DesktopError(refusal.code, str(refusal)) from refusal
        await self._worker.start()
        if self._highlighter is None:
            if sys.platform == "win32":
                from zoro.desktop.highlight import LayeredHighlighter

                self._highlighter = LayeredHighlighter()
            elif self._real_backend:
                from zoro.desktop.outline import WaylandHighlighter

                self._highlighter = WaylandHighlighter()
        return self

    async def __aexit__(self, *exc: object) -> None:
        for pointer in list(self._pointers):
            pointer.close()
        try:
            if self._highlighter is not None:
                await asyncio.to_thread(self._highlighter.close_all)
        finally:
            await self._worker.close()

    # Checks that run inside worker jobs.

    def _admit(self, b: DesktopBackend, window: RawWindow) -> None:
        if b.owned(window.pid):
            # Zoro's own windows, and its child processes' windows (its Playwright browser:
            # driving that through the desktop path would bypass destination trust).
            raise DesktopError("desktop_self_target", "Zoro never acts on its own windows")
        if self._elevated(b, window):
            raise DesktopError(
                "desktop_elevated_target",
                "That window runs with administrator rights; Zoro never acts on it",
            )
        if is_password_manager(window.process, window.app):
            raise DesktopError(  # Also when the person put it on the list (D192).
                "desktop_password_app",
                "That is a password app. Zoro does not read or use it; do this step yourself",
            )
        if not self.allow.allows(window.process):
            raise DesktopError(
                "desktop_app_not_allowed", "That app is not in the desktop allowlist"
            )

    @staticmethod
    def _free(b: DesktopBackend) -> None:
        """Nothing is done while the screen is locked or the system asks for a password (D192)."""
        why = b.blocked()
        if why == "locked":
            raise DesktopError("desktop_locked", "The screen is locked; Zoro waits for you")
        if why is not None:
            raise DesktopError(
                "desktop_system_prompt",
                "Your system is asking for a password or a permission. Answer it yourself first",
            )

    async def _hand_back(self, hwnd: int, steps: tuple[Step, ...] = ()) -> None:
        """D221: whoever answers a card is in Zoro's own window for that moment. The app they came
        from gets the keyboard back before an approved step in it; any other window stays behind.
        A step that Zoro can do behind the person's window leaves the focus alone."""
        behind = bool(steps) and not any(_needs_front(s) for s in steps)

        def job(b: DesktopBackend) -> bool:
            """Whether the person is still typing or moving the mouse in Zoro's window."""
            if behind and b.background():
                return False
            front = b.window(b.foreground())
            if front is None or front.hwnd == hwnd or not b.owned(front.pid):
                return False
            before = next((w for w in b.windows(MAX_WINDOWS) if not b.owned(w.pid)), None)
            if before is None or before.hwnd != hwnd:
                return False
            if not b.quiet(0.3):
                return True
            self._free(b)
            b.focus_window(hwnd)
            return False

        end = asyncio.get_running_loop().time() + self._pause_s
        while await self._worker.call(job, self._act_s):
            if asyncio.get_running_loop().time() >= end:
                return  # They go on writing there: the step then says that it needs the front.
            await asyncio.sleep(0.05)

    async def _note_menu(self, step: Step) -> None:
        """Remember how the open menu was reached: by approved steps that only open something."""

        def job(b: DesktopBackend) -> frozenset[RuntimeId]:
            tree = b.tree(step.binding.hwnd, MAX_NODES, MAX_DEPTH)
            return frozenset(n.runtime_id for n in tree.nodes if n.popup)

        way, inside = self._menu
        self._menu = ((), frozenset())
        if step.binding.role not in ("menu", "combobox") or step.action not in ("invoke", "expand"):
            return
        with contextlib.suppress(DesktopError):
            if entries := await self._worker.call(job, self._observe_s):
                deeper = step.binding.popup and step.binding.runtime_id in inside
                self._menu = ((*way, step) if deeper else (step,), entries)

    async def _menu_again(self, binding: ElementBinding) -> None:
        """D222: saying yes in Zoro's window closes the menu of the app. When the approved entry was
        in it, the approved steps that opened it are done again, and nothing else. The entry itself
        is compared with the card afterwards, as always."""
        way, inside = self._menu
        if not way or binding.runtime_id not in inside or way[0].binding.hwnd != binding.hwnd:
            return

        def there(b: DesktopBackend, wanted: ElementBinding) -> bool:
            node = b.find(wanted.hwnd, wanted.runtime_id)
            return node is not None and not node.offscreen

        if await self._worker.call(lambda b: there(b, binding), self._observe_s):
            return
        wanted = [*(s.binding for s in way[1:]), binding]
        for step, then in zip(way, wanted, strict=True):
            await self._do(step.binding, step.action, step.value, still=False, again=True)
            for _ in range(30):
                if await self._worker.call(lambda b, n=then: there(b, n), self._observe_s):  # type: ignore[misc]
                    break
                await asyncio.sleep(0.05)

    async def _calm(self, hwnd: int, mouse: bool) -> None:
        """Pause while the person uses the mouse, or types in that window."""

        def busy(b: DesktopBackend) -> bool:
            return (mouse or b.foreground() == hwnd) and not b.quiet(0.6)

        end = asyncio.get_running_loop().time() + self._pause_s
        while await self._worker.call(busy, self._act_s):
            if asyncio.get_running_loop().time() >= end:
                raise DesktopError(
                    "desktop_person_active",
                    "You are using the mouse or keyboard, so Zoro stopped. Nothing was done",
                )
            await asyncio.sleep(0.1)

    @staticmethod
    def _elevated(b: DesktopBackend, window: RawWindow) -> bool:
        own = b.own_integrity()
        return window.integrity is None or own is None or window.integrity > own

    def _recheck(
        self,
        b: DesktopBackend,
        binding: ElementBinding,
        *,
        enabled: bool = True,
        still: bool = True,
        again: bool = False,
        nodes: tuple[RawNode, ...] | None = None,
    ) -> RawNode:
        """The same control as the one on the card. In a list, an earlier step may enable a later
        control (`enabled`) or push it to another place (`still`); it never becomes another one.
        Lists reuse their rows: the same button may stand beside other words now. After a step with
        this very control (`again`) only the first word of its row has to be the same."""
        window = b.window(binding.hwnd)
        if window is None or window.pid != binding.pid:
            raise DesktopError("desktop_element_gone", "The window is gone; observe again")
        self._admit(b, window)
        node = b.find(binding.hwnd, binding.runtime_id)
        if node is None:
            raise DesktopError("desktop_element_gone", "The element is gone; observe again")
        same = (node.role, node.name) == (binding.role, binding.name)
        # A menu has no known place, and it may open a little elsewhere the next time (D222).
        placed = not (node.popup and binding.popup and not binding.twin)
        if not same or (still and placed and node.rect != binding.rect):
            raise DesktopError(
                "desktop_element_moved", "The element changed since the snapshot; observe again"
            )
        if not node.enabled and enabled:
            raise DesktopError("desktop_element_disabled", "The element is disabled")
        if node.offscreen:
            raise DesktopError("desktop_element_offscreen", "The element is off screen")
        if not again and _switched(node.states) != _switched(binding.states):
            raise DesktopError(
                "desktop_element_moved", "Its state changed since the snapshot; observe again"
            )
        if binding.near:
            near = self._row_now(b, binding, node) if nodes is None else _near(node, nodes)
            if near[:1] != binding.near[:1] or (not again and near != binding.near):
                raise DesktopError(
                    "desktop_element_moved", "Its row shows something else now; observe again"
                )
        elif binding.twin and node.rect != binding.rect:
            raise DesktopError(
                "desktop_element_moved", "Zoro cannot tell which one it is now; observe again"
            )
        return node

    @staticmethod
    def _row_now(b: DesktopBackend, binding: ElementBinding, node: RawNode) -> tuple[str, ...]:
        """The texts beside it, read again. While the row still holds the same controls only these
        are asked for; else the whole window is."""
        same_row = getattr(b, "same_row", None)
        if same_row is not None and binding.near_ids:
            row = same_row(binding.hwnd, list(binding.near_ids))
            if row is not None and None not in row:
                return _near(node, tuple(row))
        return _near(node, b.tree(binding.hwnd, MAX_NODES, MAX_DEPTH).nodes)

    # Read tools.

    def _window_id(self, window: RawWindow) -> str:
        key = (window.hwnd, window.pid)
        if key not in self._window_ids:
            if len(self._window_ids) >= _WINDOW_IDS:
                self._window_ids.clear()
                self._windows.clear()
            self._window_ids[key] = f"w{len(self._window_ids) + 1}"
        window_id = self._window_ids[key]
        shown = f"{clean(window.title, TITLE_CHARS)} ({window.process or 'unknown'})"
        self._windows[window_id] = WindowBinding(window_id, window.hwnd, window.pid, shown)
        return window_id

    async def connect(self) -> None:
        """The first question to the accessibility bus is slow; ask it early (D197). The answer is
        thrown away."""
        await self._worker.call(lambda b: b.watch(b.foreground()), self._act_s)

    async def list_windows(self) -> WindowList:
        def job(b: DesktopBackend) -> tuple[list[RawWindow], set[int], int | None, bool]:
            rows = b.windows(MAX_WINDOWS + 1)
            owned = {w.pid for w in rows if b.owned(w.pid)}
            return rows, owned, b.own_integrity(), len(rows) > MAX_WINDOWS

        rows, owned, own, truncated = await self._worker.call(job, self._observe_s)
        views = []
        for window in rows[:MAX_WINDOWS]:
            elevated = window.integrity is None or own is None or window.integrity > own
            views.append(
                WindowView(
                    id=self._window_id(window),
                    title=clean(window.title, TITLE_CHARS),
                    process=window.process,
                    pid=window.pid,
                    elevated=elevated,
                    allowed=window.pid not in owned and self.allow.allows(window.process),
                )
            )
        return WindowList(windows=views, truncated=truncated)

    async def front(self) -> Hand | None:
        """The window the person is in, for the widget: its name only, nothing is read."""

        def job(b: DesktopBackend) -> RawWindow | None:
            window = b.window(b.foreground())
            if window is None or b.owned(window.pid):
                window = next((w for w in b.windows(MAX_WINDOWS) if not b.owned(w.pid)), None)
            if window is None or self._elevated(b, window):
                return None
            return None if is_password_manager(window.process, window.app) else window

        window = await self._worker.call(job, self._observe_s)
        if window is None:
            return None
        title = clean(window.title, TITLE_CHARS)
        return Hand(self._window_id(window), window.pid, window.process, title)

    def hand_over(self, hand: Hand, *, away: bool = False) -> None:
        """Only the person's click leads here; `take_back` ends it with the task."""
        self.window_binding(hand.window_id)  # It must be one that `front` found.
        self.allow.lend(hand.process)
        self.hand, self.away = hand, away

    def take_back(self) -> None:
        self.allow.lend("")
        self.hand, self.away = None, False

    def window_binding(self, window_id: str) -> WindowBinding:
        binding = self._windows.get(window_id)
        if binding is None:
            raise DesktopError("desktop_stale_window", "Unknown window ID; list windows again")
        return binding

    async def observe(self, window_id: str | None = None, find: str | None = None) -> Snapshot:
        chosen = self.window_binding(window_id) if window_id is not None else None

        def job(b: DesktopBackend) -> tuple[RawWindow, RawTree, list[Monitor], bool]:
            if chosen is not None:
                window = b.window(chosen.hwnd)
                if window is None or window.pid != chosen.pid:
                    raise DesktopError("desktop_stale_window", "That window is gone")
            else:
                window = b.window(b.foreground())
                if window is None or b.owned(window.pid):
                    # The shell itself is in front: use the frontmost window that is not Zoro's.
                    window = next((w for w in b.windows(MAX_WINDOWS) if not b.owned(w.pid)), None)
                if window is None:
                    raise DesktopError("desktop_no_window", "No window to observe")
            self._admit(b, window)
            tree = b.tree(window.hwnd, MAX_NODES, MAX_DEPTH)
            return window, tree, b.monitors()[:MAX_MONITORS], self._elevated(b, window)

        window, tree, monitors, elevated = await self._worker.call(job, self._observe_s)
        return self._snapshot_from(window, tree, monitors, elevated, find)

    def _snapshot_from(
        self,
        window: RawWindow,
        tree: RawTree,
        monitors: list[Monitor],
        elevated: bool,
        find: str | None = None,
    ) -> Snapshot:
        self._snapshot_seq += 1
        number = self._snapshot_seq
        window_id = self._window_id(window)
        shown_window = self._windows[window_id].shown
        bindings: dict[str, ElementBinding] = {}
        truncation = list(tree.truncated)
        twins, worth = _twins(tree.nodes), _worth(tree.nodes)
        if find is not None:
            wanted = find.casefold()
            worth = [n for n in worth if wanted in f"{n.name} {n.text}".casefold()]
        views = [_view(f"d{number}e{n}", node, monitors) for n, node in enumerate(worth, start=1)]
        kept = _chosen(worth, [_cost(v) for v in views], MAX_ELEMENT_BYTES)
        if len(kept) < len(views):
            truncation.append("bytes")
        for index, (view, node) in enumerate(zip(views, worth, strict=True)):
            if index in kept:
                bindings[view.id] = _bind(
                    view, node, number, window, shown_window, tree.nodes, twins
                )
        elements = [v for index, v in enumerate(views) if index in kept]
        self._snapshot, self._elements = number, bindings
        self._shown, self._ids = {v.id: v for v in elements}, len(views)
        # What was not listed: it is no news when something else changes.
        self._left_out = {
            (n.runtime_id, n.role, n.name) for i, n in enumerate(worth) if i not in kept
        }
        if find is not None:
            self._left_out = {(n.runtime_id, n.role, n.name) for n in _worth(tree.nodes)} - {
                (b.runtime_id, b.role, b.name) for b in bindings.values()
            }
        if find is not None and not elements:
            truncation.append("nothing in view has these words; scroll, or observe without find")
        return Snapshot(
            snapshot=f"d{number}",
            window=SnapshotWindow(
                id=window_id,
                title=clean(window.title, TITLE_CHARS),
                process=window.process,
                pid=window.pid,
                elevated=elevated,
            ),
            monitors=[
                MonitorView(index=m.index, rect=list(m.rect), dpi=m.dpi, primary=m.primary)
                for m in monitors
            ],
            elements=elements,
            truncated=bool(truncation),
            truncation=truncation,
            nodes_seen=tree.seen,
        )

    def _compare(
        self, snapshot: int, window: RawWindow, tree: RawTree, monitors: list[Monitor]
    ) -> Change:
        """After an action: what is new, different or gone. A control that is still the same one
        keeps its ID, so the model needs no new reading (D193)."""
        old = {(e.runtime_id, e.role, e.name): e.element_id for e in self._elements.values()}
        shown = self._windows[self._window_id(window)].shown
        bindings: dict[str, ElementBinding] = {}
        views: dict[str, ElementView] = {}
        change = Change()
        used, twins = 2, _twins(tree.nodes)
        for node in _worth(tree.nodes):
            known = old.get((node.runtime_id, node.role, node.name))
            if known is None and (node.runtime_id, node.role, node.name) in self._left_out:
                continue  # The first reading already said that not everything is listed.
            if known is None:
                self._ids += 1
            view = _view(known or f"d{snapshot}e{self._ids}", node, monitors)
            before = self._shown.get(view.id)
            bindings[view.id] = _bind(view, node, snapshot, window, shown, tree.nodes, twins)
            views[view.id] = view
            # Only another place says nothing about what the action did.
            if before is None or _facts(before) != _facts(view):
                used += _cost(view)
                if used > MAX_ELEMENT_BYTES:
                    change.more = True
                else:
                    change.changed.append(view)
        gone = [i for i in self._shown if i not in views]
        change.gone, change.more = gone[:40], change.more or len(gone) > 40
        self._elements, self._shown = bindings, views
        return change

    async def look(self, window_id: str | None = None) -> tuple[Picture, int, int, str]:
        """D142: a picture of a window, under the same rules as reading it."""
        chosen = self.window_binding(window_id) if window_id is not None else None

        def job(b: DesktopBackend) -> tuple[bytes, str, int, int, RawWindow]:
            window = b.window(chosen.hwnd if chosen is not None else b.foreground())
            if window is None or (chosen is not None and window.pid != chosen.pid):
                raise DesktopError("desktop_no_window", "No window to look at")
            self._admit(b, window)
            return *b.capture(window.hwnd), window

        data, kind, width, height, window = await self._worker.call(job, self._act_s)
        self._window_id(window)
        self._looked = Overview(window.hwnd, window.pid, window.rect, window.rect, width, height)
        title = clean(window.title, TITLE_CHARS)
        return Picture(data=data, media_type=kind), width, height, title

    async def zoom(self, x: int, y: int, again: str | None = None) -> tuple[Picture, View]:
        """One part of the last picture, sharp. Only in such a part can a point be clicked.
        `again` names a sharp part in which the model pointed at another place than before."""
        old = self._views.get(again) if again is not None else None
        if self._looked is None or (again is not None and old is None):
            raise DesktopError("desktop_no_picture", "Look at the window first")
        seen: Overview | View = old or self._looked
        hwnd, pid, rect, shown = seen.hwnd, seen.pid, seen.whole, seen.rect
        if not (0 <= x < seen.width and 0 <= y < seen.height):
            raise DesktopError("desktop_no_picture", "That point is not in the last picture")
        wide, high = rect[2] - rect[0], rect[3] - rect[1]
        at = (
            shown[0] + x * (shown[2] - shown[0]) // seen.width,
            shown[1] + y * (shown[3] - shown[1]) // seen.height,
        )
        size = (min(ZOOM_SIZE[0], wide), min(ZOOM_SIZE[1], high))
        left = min(max(at[0] - size[0] // 2, rect[0]), rect[2] - size[0])
        top = min(max(at[1] - size[1] // 2, rect[1]), rect[3] - size[1])
        part = (left, top, left + size[0], top + size[1])

        def job(b: DesktopBackend) -> tuple[RawWindow, tuple[bytes, int, int, bytes]]:
            window = b.window(hwnd)
            if window is None or window.pid != pid or window.rect != rect:
                raise DesktopError("desktop_element_moved", "The window changed; look again")
            self._admit(b, window)
            return window, b.part(hwnd, part)

        window, (data, broad, tall, pixels) = await self._worker.call(job, self._act_s)
        self._view_seq += 1
        name = self._windows[self._window_id(window)].shown
        view = View(
            self._view_seq, hwnd, pid, name, rect, part,
            max(1, broad // size[0]), broad, tall, data, pixels, at, 1 + (old.looks if old else 0),
        )  # fmt: skip
        self._views = {f"p{view.number}": view}  # The newest one only.
        return Picture(data=data, media_type="image/png"), view

    async def named_in(self, view: View) -> list[str]:
        """What the app itself says is in that part, to check the picture against (D209)."""

        def job(b: DesktopBackend) -> list[str]:
            found = []
            for n in b.tree(view.hwnd, MAX_NODES, MAX_DEPTH).nodes:
                x, y = (n.rect[0] + n.rect[2]) // 2, (n.rect[1] + n.rect[3]) // 2
                if not n.name.strip() or not contains(view.rect, x, y) or n.role in _DRAWN:
                    continue
                if set(n.actions) - {"text"} and n.role not in _BOXES and not n.offscreen:
                    x, y = (x - view.rect[0]) * view.scale, (y - view.rect[1]) * view.scale
                    found.append(f'{n.role} "{clean(n.name, 60)}" at {x},{y}')
            return found[:12]

        with contextlib.suppress(DesktopError):
            return await self._worker.call(job, self._observe_s)
        return []

    def view(self, picture: str, x: int, y: int) -> View:
        view = self._views.get(picture)
        if view is None:
            raise DesktopError("desktop_no_picture", "Zoom in first; only the newest part counts")
        if not (0 <= x < view.width and 0 <= y < view.height):
            raise DesktopError("desktop_no_picture", "That point is not in the picture")
        if pictures.is_plain(_around(view, x, y)):
            raise DesktopError("desktop_unclear_point", "There is nothing to see at that point")
        # D209: found twice, in the overview and in the sharp part. Two answers that differ are
        # looked at once more, and then it is not pressed.
        at = (view.rect[0] + x // view.scale, view.rect[1] + y // view.scale)
        if max(abs(at[0] - view.first[0]), abs(at[1] - view.first[1])) > NEAR:
            if view.looks > 1:
                raise DesktopError(
                    "desktop_unclear_point",
                    "The place was different again, so nothing was pressed; ask the person",
                )
            raise DesktopError(
                "desktop_unclear_point",
                f"That is not the place you zoomed at. Zoom once more, at {x},{y} with "
                f"again={picture}, and click in that picture",
            )
        return view

    async def click_at(self, view: View, x: int, y: int) -> ActionResult:
        await self._hand_back(view.hwnd)
        at = (view.rect[0] + x // view.scale, view.rect[1] + y // view.scale)

        def job(b: DesktopBackend) -> Any:
            self._free(b)
            window = b.window(view.hwnd)
            if window is None or window.pid != view.pid or window.rect != view.whole:
                raise DesktopError("desktop_element_moved", "The window changed; look again")
            self._admit(b, window)
            if b.foreground() != view.hwnd:
                raise DesktopError("desktop_not_foreground", "Focus the window first")
            if (control := self._control_at(b, view, *at)) is not None:
                raise DesktopError(
                    "desktop_has_controls",
                    f"The app describes what is there: {control}. Use its ID instead of a picture",
                )
            _, width, _, pixels = b.part(view.hwnd, view.rect)
            now = View(**{**vars(view), "pixels": pixels, "width": width})
            if pictures.differs(_around(view, x, y), _around(now, x, y)) or pictures.differs(
                _card(view, x, y)[0], _card(now, x, y)[0]
            ):
                raise DesktopError(
                    "desktop_picture_changed", "That spot looks different now; look again"
                )
            eyes = self._open_eyes(b, view.hwnd)
            try:
                b.mouse(view.hwnd, "left", *at, (0, 0))
            except BaseException:
                if eyes is not None:
                    eyes.close()
                raise
            return eyes

        await self._calm(view.hwnd, mouse=True)
        try:
            eyes = await self._run(job)
        finally:
            self._views = {}
        picture, note = await self._changed_part(eyes, view.hwnd)
        return ActionResult(action="click_at", method="input", note=note, picture=picture)

    def _open_eyes(self, b: DesktopBackend, hwnd: int) -> Any:
        """Only for a window that the model already sees in pictures."""
        if self._looked is None or self._looked.hwnd != hwnd or not self.sends_pictures():
            return None
        eyes: Any = getattr(b, "eyes", None)
        return eyes(hwnd) if eyes is not None else None

    async def _changed_part(self, eyes: Any, hwnd: int) -> tuple[Picture | None, str]:
        """D209: what looks different after an action, sharp and alone, or the whole window again
        when most of it is new. The compositor says when something changed; nothing is polled."""
        if eyes is None:
            return None, "Look again to see the result"

        def job(b: DesktopBackend) -> tuple[Picture | None, str]:
            try:
                changed = eyes.change()
                if changed is None:
                    return None, (
                        "It was sent. Nothing in the window looks different, and some apps show "
                        "nothing: do not do it again. If you cannot see that it worked, say so"
                    )
                window = b.window(hwnd)
                if window is None:
                    return None, "The window closed"
                self._admit(b, window)
                wide, high = window.rect[2] - window.rect[0], window.rect[3] - window.rect[1]
                full = eyes.size
                part = _with_edge(changed, full)
                size = (part[2] - part[0]) * (part[3] - part[1])
                if 2 * size > full[0] * full[1] or max(part[2] - part[0], part[3] - part[1]) > 1280:
                    data, kind, width, height = b.capture(hwnd)
                    rect, note = window.rect, "Most of the window changed; it is attached"
                else:
                    width, height, pixels = eyes.cut(part)
                    data, kind = pictures.png(width, height, pixels), "image/png"
                    rect = (
                        window.rect[0] + part[0] * wide // full[0],
                        window.rect[1] + part[1] * high // full[1],
                        window.rect[0] + part[2] * wide // full[0],
                        window.rect[1] + part[3] * high // full[1],
                    )
                    note = "The part that changed is attached; it is the last picture now"
                self._looked = Overview(hwnd, window.pid, window.rect, rect, width, height)
                return Picture(data=data, media_type=kind), note
            finally:
                eyes.close()

        try:
            return await self._worker.call(job, self._observe_s)
        except (DesktopError, OSError):
            return None, "Look again to see the result"

    @staticmethod
    def _control_at(b: DesktopBackend, view: View, x: int, y: int) -> str | None:
        """What the app itself says is at that point. A drawing surface or the whole page is no
        control: it cannot be pressed by name at one place (D205)."""
        try:
            tree = b.tree(view.hwnd, MAX_NODES, MAX_DEPTH)
        except DesktopError as exc:
            if exc.code == "desktop_no_accessibility":
                return None
            raise
        left, top, right, bottom = view.whole
        large = (right - left) * (bottom - top) // 4
        for n in reversed(tree.nodes):
            named = n.role not in ("window", "document") and FINANCIAL.search(n.name)
            if named and contains(n.rect, x, y):  # However it is drawn, the app has said it.
                raise DesktopError(
                    "desktop_financial_blocked",
                    "The app says that a purchase or payment is there; that is for the person",
                )
            useful = set(n.actions) - {"text"}
            size = (n.rect[2] - n.rect[0]) * (n.rect[3] - n.rect[1])
            drawn = n.role in _DRAWN or size > large
            if contains(n.rect, x, y) and (n.password or (useful and not drawn)):
                return f'{n.role} "{clean(n.name, NAME_CHARS)}"'
        if {"nodes", "depth"} & set(tree.truncated):
            return "more controls than Zoro can check"
        return None

    async def selected_text(self) -> SelectedText:
        def job(b: DesktopBackend) -> tuple[str, str | None]:
            pair = b.focused()
            if pair is None:
                return "", None
            hwnd, runtime_id = pair
            window = b.window(hwnd)
            if window is None:
                return "", None
            self._admit(b, window)
            node = b.find(hwnd, runtime_id)
            if node is not None and node.password:
                raise DesktopError("desktop_password_field", "Zoro never reads password fields")
            title = clean(window.title, TITLE_CHARS)
            return title, b.selected_text(hwnd, runtime_id, MAX_SELECTED + 1)

        title, text = await self._worker.call(job, self._observe_s)
        text = _clean_block(text or "")
        return SelectedText(
            text=text[:MAX_SELECTED], window=title, truncated=len(text) > MAX_SELECTED
        )

    # Acting: prepare-time checks on the loop, execution as one worker job.

    def binding(self, element_id: str) -> ElementBinding:
        binding = self._elements.get(element_id)
        if binding is None or binding.snapshot != self._snapshot:
            raise DesktopError(
                "desktop_stale_element", "Element ID is not from the latest snapshot; observe again"
            )
        return binding

    def check_element(self, binding: ElementBinding, action: str) -> None:
        """Refusals decided from the snapshot alone, before any approval card."""
        if FINANCIAL.search(binding.name) or FINANCIAL.search(binding.shown_name):
            raise DesktopError(
                "desktop_financial_blocked",
                "Purchases and payments stay blocked; do this step yourself",
            )
        if binding.popup and action != "invoke" and action not in _BY_PATTERN:
            raise DesktopError("desktop_no_pattern", "An entry of an open menu can only be pressed")
        if action in ("set_text", "send_keys") and binding.password:
            raise DesktopError(
                "desktop_password_field", "Zoro never types into password fields; do it yourself"
            )
        needed = {"set_text": "value", "toggle": "toggle", "select": "select", "expand": "expand"}
        if action in needed and needed[action] not in binding.actions:
            offered = ", ".join(a for a in binding.actions if a != "text") or "none"
            offered = offered.replace("value", "set_text")
            raise DesktopError(
                "desktop_no_pattern", f"The element does not support {action}, only: {offered}"
            )
        if action == "invoke" and "invoke" not in binding.actions:
            if _FALLBACK_BLOCKERS & set(binding.actions):
                raise DesktopError(
                    "desktop_no_pattern", "No invoke pattern; use the tool for its other pattern"
                )

    async def act(self, binding: ElementBinding, action: str, value: Value = None) -> ActionResult:
        await self._hand_back(binding.hwnd, (Step(action, binding, value),))
        await self._menu_again(binding)
        async with self._watching(binding.hwnd) as eyes:
            result = await self._act(binding, action, value, eyes)
        await self._note_menu(Step(action, binding, value))
        return result

    async def _act(
        self, binding: ElementBinding, action: str, value: Value, eyes: Any
    ) -> ActionResult:
        before = await self._start(binding, action, value)
        try:
            method = await self._do(binding, action, value)
        except BaseException as exc:
            await self._quiet(binding, on=False)
            if not isinstance(exc, DesktopError) or exc.code in _UNSURE:
                self._invalidate(binding.snapshot)
            raise  # Refused: nothing was done, and each ID is checked again before its use.
        label = action if action != "expand" else ("expand" if value else "collapse")
        change, note = await self._after(binding, before, _kind(action, value))
        picture, note = await self._unsaid(eyes, binding.hwnd, change, note)
        stale = change is None
        return ActionResult(
            action=label,
            method=method,
            snapshot_stale=stale,
            now=change,
            note=note,
            picture=picture,
        )

    @contextlib.asynccontextmanager
    async def _watching(self, hwnd: int) -> AsyncIterator[Any]:
        """Eyes for one approved action, in a window that the model already sees in pictures."""
        eyes = None
        if self._looked is not None and self._looked.hwnd == hwnd and self.sends_pictures():
            eyes = await self._worker.call(lambda b: self._open_eyes(b, hwnd), self._act_s)
        try:
            yield eyes
        finally:
            if eyes is not None:
                with contextlib.suppress(DesktopError):
                    await self._worker.call(lambda b: eyes.close(), self._act_s)

    async def _unsaid(
        self, eyes: Any, hwnd: int, change: Change | None, note: str | None
    ) -> tuple[Picture | None, str | None]:
        """Controls first: only when they say nothing about the effect is it looked for."""
        if eyes is None or note is not None or change is None:
            return None, note
        if change.changed or change.gone or change.opened or change.new_windows:
            return None, note
        return await self._changed_part(eyes, hwnd)

    async def steps(self, steps: tuple[Step, ...]) -> StepsResult:
        """D193: a short list that was approved as a whole. Every element is checked before the
        first step and again right before its own; the first surprise ends the list."""
        await self._hand_back(steps[0].binding.hwnd, steps)
        await self._menu_again(steps[0].binding)
        async with self._watching(steps[0].binding.hwnd) as eyes:
            result = await self._steps(steps, eyes)
        await self._note_menu(steps[max(0, result.ran - 1)])
        return result

    async def _steps(self, steps: tuple[Step, ...], eyes: Any) -> StepsResult:
        first = steps[0].binding

        def check(b: DesktopBackend) -> None:
            self._free(b)
            for step in steps:
                self._recheck(b, step.binding, enabled=step is steps[0])

        await self._worker.call(check, self._act_s)
        surprise = False
        ran, stopped, before = 0, None, await self._start(first, steps[0].action, steps[0].value)
        try:
            touched = await self._worker.call(_begun, self._act_s)
        except BaseException:
            await self._quiet(first, on=False)
            raise
        used: set[RuntimeId] = set()
        for step in steps:
            try:
                if ran:
                    await self._alone(step, touched)
                again = step.binding.runtime_id in used
                await self._do(step.binding, step.action, step.value, still=not ran, again=again)
            except DesktopError as exc:
                was = "may or may not have been done" if exc.code in _UNSURE else "was not done"
                if not ran:
                    await self._quiet(first, on=False)
                    if exc.code in _UNSURE:
                        self._invalidate(first.snapshot)
                    raise DesktopError(exc.code, f"Step 1 {was}, and no other: {exc}") from None
                stopped = f"Step {ran + 1} {was}: {exc}"
                break
            except BaseException:
                self._invalidate(first.snapshot)
                await self._quiet(first, on=False)
                raise
            ran += 1
            used.add(step.binding.runtime_id)
            if (other := await self._went_elsewhere(step)) is not None:
                surprise = True
                stopped = f"After step {ran}: {other}"
                break
            if ran < len(steps):
                opened, _ = await self._opened(first, before)
                if opened:
                    stopped = f"After step {ran} a new window opened: {opened[0]}"
                    break
        last = steps[max(0, ran - 1)]
        change, note = await self._after(first, before, _kind(last.action, last.value))
        picture, note = await self._unsaid(eyes, first.hwnd, change, note)
        return StepsResult(
            done=ran == len(steps) and not surprise,
            ran=ran,
            of=len(steps),
            stopped=stopped,
            snapshot_stale=change is None,
            now=change,
            note=note,
            picture=picture,
        )

    async def _went_elsewhere(self, step: Step) -> str | None:
        """D211: the card said which control gets the text. When another one has it now, the
        list ends, the person hears of it, and the app's own undo is offered."""
        typed = _typed(step)
        if typed is None or step.binding.role == "window":
            return None
        binding = step.binding

        def job(b: DesktopBackend) -> str | None:
            node = b.find(binding.hwnd, binding.runtime_id)
            if node is None or typed in _flat(node.text) or typed in _flat(node.name):
                return None
            for other in b.tree(binding.hwnd, MAX_NODES, MAX_DEPTH).nodes:
                if other.runtime_id == binding.runtime_id or typed not in _flat(other.text):
                    continue
                known = next(
                    (e for e in self._elements.values() if e.runtime_id == other.runtime_id), None
                )
                # A new field that has the focus took it; a new line of text only repeats it.
                took = other.focused and "value" in other.actions
                # Inside each other they are the same text; one that had it before is no surprise.
                before = took if known is None else typed not in _flat(known.text)
                if not before or _nested(binding, other):
                    continue
                return f'{other.role} "{clean(other.name, 60)}"'
            return None

        try:
            place = await self._worker.call(job, self._observe_s)
        except DesktopError:
            return None
        if place is None:
            return None
        return (
            f"the text went into {place} and not into the control that the card named. Nothing "
            "more was done. Tell the person, and offer to undo it in the app with {CTRL+Z}"
        )

    async def _alone(self, step: Step, touched: int | None) -> None:
        """Between two steps: when the person began to do something, nothing more is done. Before
        the first step Zoro waits for a pause; here the person has seen it work and stepped in."""
        hwnd, mouse = step.binding.hwnd, _uses_mouse(step)

        def job(b: DesktopBackend) -> bool:
            if not (mouse or b.foreground() == hwnd):
                return False  # They work in another window, and Zoro does not disturb it.
            return _begun(b) != touched or not b.quiet(0.6)

        if await self._worker.call(job, self._act_s):
            raise DesktopError(
                "desktop_person_active", "You used the mouse or keyboard, so Zoro stopped"
            )

    async def _run[T](self, job: Callable[[DesktopBackend], T]) -> T:
        """An acting job. When it is stopped or takes too long, keys and mouse moves that were not
        sent yet are not sent any more."""
        stop = threading.Event()

        def guarded(b: DesktopBackend) -> T:
            if hasattr(b, "stopped"):
                b.stopped = stop
            return job(b)

        try:
            return await self._worker.call(guarded, self._act_s)
        except BaseException:
            stop.set()
            raise

    async def _do(
        self,
        binding: ElementBinding,
        action: str,
        value: Value,
        *,
        still: bool = True,
        again: bool = False,
    ) -> Method:
        job = self._job(binding, action, value, still, again)
        if not (isinstance(value, Scroll) and value.to_end):
            return await self._run(job)
        last, pointer = None, None

        def round_(b: DesktopBackend) -> tuple[Any, Any]:
            if pointer is not None and b.watch(binding.hwnd)[2] != pointer:
                raise DesktopError(
                    "desktop_person_active", "You moved the mouse, so Zoro stopped scrolling"
                )
            job(b)
            return b.tree(binding.hwnd, MAX_NODES, MAX_DEPTH).nodes, b.watch(binding.hwnd)[2]

        def look(b: DesktopBackend) -> Any:
            return b.tree(binding.hwnd, MAX_NODES, MAX_DEPTH).nodes

        for _ in range(60):  # Each round is a job of its own, so that a stop is a stop.
            now, pointer = await self._run(round_)
            await asyncio.sleep(0.03)
            for _ in range(4):  # Long lists load their next part a moment later.
                if now != last:
                    break
                await asyncio.sleep(0.08)
                now = await self._worker.call(look, self._act_s)
            else:
                if now == last:
                    return "input"
            last = now
        raise DesktopError("desktop_action_failed", "The end was not reached")

    async def _start(self, binding: ElementBinding, action: str, value: Value) -> "_Before":
        await self._calm(binding.hwnd, action in _MOUSE or _needs_click(binding, action))

        def job(b: DesktopBackend) -> _Before:
            hold = getattr(b, "hold_focus", None)
            if hold is not None and action != "show" and b.foreground() != binding.hwnd:
                hold(binding.hwnd, True)
            return _Before(frozenset(w.hwnd for w in b.windows(MAX_WINDOWS)), b.watch(binding.hwnd))

        try:
            return await self._worker.call(job, self._act_s)
        except BaseException:
            await self._quiet(binding, on=False)
            raise

    async def _quiet(self, binding: ElementBinding, on: bool) -> None:
        """D207: whether new windows of that app may take the focus again."""

        def job(b: DesktopBackend) -> None:
            hold = getattr(b, "hold_focus", None)
            if hold is not None:
                hold(binding.hwnd, on)

        with contextlib.suppress(DesktopError):
            await self._worker.call(job, self._act_s)

    async def _opened(
        self, binding: ElementBinding, before: "_Before"
    ) -> tuple[list[str], list[str]]:
        def job(b: DesktopBackend) -> tuple[list[str], list[str]]:
            new = [
                w
                for w in b.windows(MAX_WINDOWS)
                if w.hwnd not in before.windows and w.pid == binding.pid
            ]
            names = [clean(w.title, TITLE_CHARS) or w.process for w in new]
            return names, [self._window_id(w) for w in new]

        return await self._worker.call(job, self._act_s)

    async def _after(
        self, binding: ElementBinding, before: "_Before", action: str = "invoke"
    ) -> tuple[Change | None, str | None]:
        try:
            return await self._seen_after(binding, before, action)
        finally:
            if before.view[0] != binding.hwnd:
                await self._quiet(binding, on=False)

    async def _seen_after(
        self, binding: ElementBinding, before: "_Before", action: str
    ) -> tuple[Change | None, str | None]:
        """Read the window once it has settled. The action is done: a problem here only means that
        the model has to observe by itself."""
        if self._snapshot != binding.snapshot:
            return None, None  # Somebody observed meanwhile.

        def read(b: DesktopBackend) -> tuple[RawWindow, RawTree, list[Monitor]] | None:
            window = b.window(binding.hwnd)
            if window is None or window.pid != binding.pid:
                return None
            self._admit(b, window)
            tree = b.tree(window.hwnd, MAX_NODES, MAX_DEPTH)
            return window, tree, b.monitors()[:MAX_MONITORS]

        def quick(b: DesktopBackend) -> tuple[RawWindow, RawTree, list[Monitor]] | None:
            """D202: the app itself says what changed, and only that is read again."""
            window = b.window(binding.hwnd)
            if window is None or window.pid != binding.pid:
                return None
            self._admit(b, window)
            # Only when nothing happens is it waited for. A hidden window works more slowly.
            patience = 0.35 if b.foreground() == binding.hwnd else 1.0
            after: Any = getattr(b, "after")  # noqa: B009  # Only where `hears` is true.
            # What opens a whole new view says so in several goes.
            rest = 0.15 if action in ("double_click", "select", "open_keys") else 0.03
            tree = after(window.hwnd, MAX_NODES, MAX_DEPTH, before.windows, patience, rest)
            window = b.window(binding.hwnd)  # Its title may be another one now.
            return (window, tree, b.monitors()[:MAX_MONITORS]) if window is not None else None

        try:
            last, end = None, asyncio.get_running_loop().time() + 1.2
            hears = await self._worker.call(lambda b: getattr(b, "hears", False), self._observe_s)
            while True:  # Act or wait: until two readings are the same.
                if hears:
                    seen = await self._worker.call(quick, self._observe_s)
                    if seen is None:
                        return await self._closed(binding, before)
                    break
                await asyncio.sleep(0.06)
                seen = await self._worker.call(read, self._observe_s)
                if seen is None:
                    return await self._closed(binding, before)
                if (last is not None and last[1] == seen[1]) or (
                    asyncio.get_running_loop().time() > end
                ):
                    break
                last = seen
            change = self._compare(binding.snapshot, *seen)
            opened, ids = await self._opened(binding, before)
            change.new_windows = opened
            front, workspace, _ = await self._worker.call(
                lambda b: b.watch(binding.hwnd), self._observe_s
            )
            if len(ids) == 1:
                try:
                    change.opened = await self.observe(ids[0])
                    change.changed, change.gone, change.more = [], [], False
                except DesktopError:
                    pass  # It is named; the model can ask for it.
        except DesktopError:
            self._invalidate(binding.snapshot)
            return None, None
        moved = before.view[0] != binding.hwnd and (front, workspace) != before.view[:2]
        came = moved and front in {binding.hwnd, *self._hwnds(ids)}
        if came and before.view[0]:
            # The person was somewhere else: what they type belongs there.
            def back(b: DesktopBackend) -> bool:
                return b.background() and b.focus_window(before.view[0])

            with contextlib.suppress(DesktopError):
                if await self._worker.call(back, self._act_s):
                    return change, "The app came to the front; Zoro put the person's window back"
        return change, "The app came to the front by itself" if came else None

    def _hwnds(self, ids: list[str]) -> set[int]:
        return {self._windows[i].hwnd for i in ids if i in self._windows}

    async def _closed(
        self, binding: ElementBinding, before: "_Before"
    ) -> tuple[Change | None, str | None]:
        """The window is gone, as after OK in a dialog: go on in the one that the app has now."""
        self._invalidate(binding.snapshot)

        def job(b: DesktopBackend) -> list[str]:
            return [self._window_id(w) for w in b.windows(MAX_WINDOWS) if w.pid == binding.pid]

        with contextlib.suppress(DesktopError):
            if ids := await self._worker.call(job, self._observe_s):
                return Change(opened=await self.observe(ids[0])), "The window closed"
        return None, "The window closed"

    def _job(
        self,
        binding: ElementBinding,
        action: str,
        value: Value,
        still: bool = True,
        again: bool = False,
    ) -> Callable[[DesktopBackend], Method]:
        strokes: tuple[Stroke, ...] = ()
        if action == "send_keys":
            from zoro.desktop.keys import parse_keys

            strokes = parse_keys(str(value))
            if sys.platform == "win32" and any(kind == "chord" for kind, _ in strokes):
                raise DesktopError("desktop_no_pattern", "Shortcuts do not work on Windows yet")

        def job(b: DesktopBackend) -> Method:
            self._free(b)
            node = self._recheck(b, binding, still=still, again=again)
            hwnd, rid = binding.hwnd, binding.runtime_id
            if b.foreground() != hwnd and _opens_menu(node, action, value, strokes):
                raise DesktopError(
                    "desktop_not_foreground",
                    "An open menu would take the keyboard from the person, who works in another "
                    "window. Use a shortcut such as {CTRL+S}, a button without a menu, or an entry "
                    "that is already listed. Else focus this window first and say so",
                )
            if action in _MOUSE:
                self._mouse(b, binding, node, action, value, still)
                return "input"
            if action == "invoke":
                if "invoke" in node.actions:
                    b.perform(hwnd, rid, "invoke", None)
                    return "pattern"
                if _FALLBACK_BLOCKERS & set(node.actions):
                    raise DesktopError("desktop_no_pattern", "No invoke pattern")
                x, y = center(node.rect)
                self._reach(b, binding, x, y)
                b.click(x, y)
                return "input"
            if action == "send_keys":
                if node.password:
                    raise DesktopError("desktop_password_field", "Zoro never types passwords")
                if b.foreground() != hwnd and b.background():
                    if node.role != "window":
                        b.focus_element(hwnd, rid)  # Inside the app; the person sees nothing.
                    self._keys_land(b, binding, strokes)
                    self._keys_stay(b, hwnd, strokes)
                    b.keys_to(hwnd, strokes)
                    return "input"
                self._keys_stay(b, hwnd, strokes)
                if node.role == "window":  # An app that takes keys but shows no field.
                    self._keys_land(b, binding, strokes)
                    if b.foreground() == hwnd and hasattr(b, "began"):
                        keys: Any = b.keys
                        keys(strokes, True)
                    else:
                        b.keys_to(hwnd, strokes)
                    return "input"
                if (
                    not b.focus_element(hwnd, rid)
                    or b.focused() != (hwnd, rid)
                    or b.foreground() != hwnd
                ):
                    raise DesktopError(
                        "desktop_focus_refused",
                        "The element did not take the keyboard focus. Press or double-click it "
                        "first, or send the keys to the window element",
                    )
                b.keys(strokes)
                return "input"
            if action == "set_text":
                if node.password:
                    raise DesktopError("desktop_password_field", "Zoro never types passwords")
                b.perform(hwnd, rid, "value", str(value))
                return "pattern"
            pattern = action if action != "expand" else ("expand" if value else "collapse")
            b.perform(hwnd, rid, pattern, None)
            return "pattern"

        return job

    @staticmethod
    def _reach(
        b: DesktopBackend, binding: ElementBinding, x: int, y: int, inside: bool = False
    ) -> None:
        """The point surely belongs to this control, right now."""
        if b.foreground() != binding.hwnd:
            raise DesktopError(
                "desktop_not_foreground",
                "The mouse reaches only the front window. Focus this window first; that moves it "
                "in front of the person, so say so",
            )
        reached = b.hit(binding.hwnd, binding.runtime_id, x, y, inside)
        if reached is None:
            raise DesktopError("desktop_occluded", "Something covers the element")
        if not inside and FINANCIAL.search(reached):
            raise DesktopError("desktop_financial_blocked", "Purchases and payments stay blocked")

    def _mouse(
        self,
        b: DesktopBackend,
        binding: ElementBinding,
        node: RawNode,
        action: str,
        value: Value,
        still: bool,
    ) -> None:
        window = b.window(binding.hwnd)
        assert window is not None  # Checked right before.
        x, y = center(_common(node.rect, window.rect))
        if action == "scroll":
            assert isinstance(value, Scroll)
            self._reach(b, binding, x, y, inside=True)
            across = int(value.direction in ("left", "right"))
            sign = 1 if value.direction in ("down", "right") else -1
            amount = 10 if value.to_end else value.amount
            b.mouse(binding.hwnd, "scroll", x, y, (across, sign * amount))
            return
        self._reach(b, binding, x, y)
        end = (0, 0)
        if action == "drag":
            assert isinstance(value, ElementBinding)
            target = self._recheck(b, value, still=still)
            end = center(_common(target.rect, window.rect))
            self._reach(b, value, *end, inside=True)
        b.mouse(binding.hwnd, _MOUSE[action], x, y, end)

    @staticmethod
    def _keys_land(b: DesktopBackend, binding: ElementBinding, strokes: tuple[Stroke, ...]) -> None:
        """D194: keys for a window go to the control that has the focus there, whatever the card
        names. So that one must be the approved one, or the card must name the window itself."""
        from zoro.desktop.keys import presses

        tree = b.tree(binding.hwnd, MAX_NODES, MAX_DEPTH)
        focused = [n for n in tree.nodes if n.focused and n.role != "window"]
        unseen = not focused and bool(tree.truncated)  # It could be a field that is not listed.
        if unseen or any(n.password for n in focused or tree.nodes):
            raise DesktopError(
                "desktop_password_field",
                "This app does not say where the keys would go. It could be a password field, so "
                "none were sent, and the same step will be refused again. Set the text of a field "
                "by its ID, or focus this window first, which moves it in front of the person"
                if unseen
                else "The keys could go to a password field, so Zoro sends none to this window",
            )
        if presses(strokes) and any(FINANCIAL.search(n.name) for n in focused or tree.nodes):
            raise DesktopError(
                "desktop_financial_blocked",
                "The keys could press a purchase or payment; do this step yourself",
            )
        if binding.role != "window" and any(n.runtime_id != binding.runtime_id for n in focused):
            name = clean(focused[-1].name, NAME_CHARS)
            raise DesktopError(
                "desktop_focus_refused",
                f'The keys would go to {focused[-1].role} "{name}", not to this element',
            )
        if binding.role != "window" and not focused:
            raise DesktopError(
                "desktop_focus_refused",
                "The app does not say which control would get the keys. Press the control instead, "
                "or send them to the window element",
            )

    @staticmethod
    def _keys_stay(b: DesktopBackend, hwnd: int, strokes: tuple[Stroke, ...]) -> None:
        """Tab and most shortcuts can move the focus. What is typed or pressed after them could
        land in a password field or on a payment."""
        from zoro.desktop.keys import moves_on

        if not moves_on(strokes):
            return
        tree = b.tree(hwnd, MAX_NODES, MAX_DEPTH)
        if any(n.password for n in tree.nodes) or {"nodes", "depth"} & set(tree.truncated):
            raise DesktopError(
                "desktop_password_field",
                "After that key the rest could go to a password field. Fill each field by its ID",
            )
        if any(FINANCIAL.search(n.name) for n in tree.nodes):
            raise DesktopError(
                "desktop_financial_blocked",
                "After that key the rest could press a payment. Use the elements' own IDs",
            )

    def _invalidate(self, snapshot: int) -> None:
        if self._snapshot == snapshot:
            self._snapshot, self._elements = None, {}

    async def focus(self, binding: WindowBinding) -> ActionResult:
        def job(b: DesktopBackend) -> None:
            self._free(b)
            window = b.window(binding.hwnd)
            if window is None or window.pid != binding.pid:
                raise DesktopError("desktop_stale_window", "That window is gone")
            self._admit(b, window)
            if not b.focus_window(binding.hwnd) or b.foreground() != binding.hwnd:
                raise DesktopError(
                    "desktop_focus_refused", "The desktop refused to focus the window"
                )

        await self._worker.call(job, self._act_s)
        return ActionResult(action="focus", method="focus", snapshot_stale=False)

    def app(self, name: str) -> App:
        entry = self.allow.entry(name)
        if entry is None:
            raise DesktopError("desktop_app_not_allowed", "That app is not in the allowlist")
        if entry.launch is None:
            raise DesktopError("desktop_no_launch", "The allowlist gives no way to launch it")
        return entry

    async def launch(self, entry: App, hidden: bool = False) -> ActionResult:
        assert entry.launch is not None

        def job(b: DesktopBackend) -> None:
            self._free(b)
            b.launch(entry, hidden)

        await self._worker.call(job, self._act_s)
        return ActionResult(
            action="launch",
            method="uri" if entry.launch[0] == "uri" else "exe",
            snapshot_stale=False,
        )

    # Point before acting (5.2).

    async def show(self, binding: ElementBinding) -> ShowResult:
        """D196: mark a control for the person and wait until the window changes. Zoro does not
        touch it. The mark goes away with the wait, however that ends."""
        if self._highlighter is None:
            raise DesktopError("desktop_unavailable", "Zoro cannot draw on this desktop")

        def ready(b: DesktopBackend) -> tuple[RawNode, RawTree]:
            node = self._recheck(b, binding, enabled=False)
            if b.foreground() != binding.hwnd:
                raise DesktopError("desktop_not_foreground", "Focus the window first")
            return node, b.tree(binding.hwnd, MAX_NODES, MAX_DEPTH)

        def look(b: DesktopBackend) -> tuple[RawTree | None, RawNode | None]:
            window = b.window(binding.hwnd)
            if window is None or window.pid != binding.pid:
                return None, None
            tree = b.tree(binding.hwnd, MAX_NODES, MAX_DEPTH)
            return tree, b.find(binding.hwnd, binding.runtime_id)

        before = await self._start(binding, "show", None)
        node, first = await self._worker.call(ready, self._observe_s)
        highlighter = self._highlighter
        mark = await asyncio.to_thread(highlighter.show, node.rect)
        used, writing = False, node.focused
        try:
            end = asyncio.get_running_loop().time() + self._show_s
            while not used and asyncio.get_running_loop().time() < end:
                await asyncio.sleep(0.25)
                tree, now = await self._worker.call(look, self._observe_s)
                used = tree is None or now is None or _content(tree) != _content(first)
                # What is written in a field is never read, only that the person has left it.
                if now is not None and "value" in node.actions:
                    used, writing = used or (writing and not now.focused), now.focused
        finally:
            await asyncio.to_thread(mark.close)
        change, note = await self._after(binding, before) if used else (None, None)
        return ShowResult(
            person_acted=used,
            snapshot_stale=used and change is None,
            now=change,
            note=note if used else "Nothing changed yet. The mark is gone; show it again if needed",
        )

    def point(self, call: ToolCall) -> Pointer:
        pointer = Pointer()
        element_id = call.arguments.get("element_id")
        if (
            self._highlighter is None
            or not call.name.startswith("desktop.")
            or not isinstance(element_id, str)
            or element_id not in self._elements
        ):
            return pointer
        binding = self._elements[element_id]
        highlighter = self._highlighter
        self._pointers.add(pointer)

        async def show() -> None:
            try:
                node = await self._worker.call(lambda b: self._recheck(b, binding), self._point_s)
            except DesktopError:
                return  # Changed or unreachable: no outline; the action will be refused.
            if not pointer.closed:
                # Creating the outline waits for its thread: never on the loop (D16).
                with contextlib.suppress(DesktopError):  # This compositor cannot show one.
                    await asyncio.to_thread(lambda: pointer.attach(highlighter.show(node.rect)))

        def done(_: Any) -> None:
            self._pointers.discard(pointer)

        pointer._task = asyncio.get_running_loop().create_task(show())
        pointer._task.add_done_callback(done)
        return pointer


@dataclass(frozen=True)
class _Before:
    windows: frozenset[int]
    view: tuple[int, str, tuple[int, int] | None]  # What the person had in front of them.


def _content(tree: RawTree) -> list[tuple[Any, ...]]:
    """Without the focus: moving the mouse to a control is not yet doing the step."""
    return [(n.runtime_id, n.role, n.name, n.enabled, n.states) for n in tree.nodes]


def _facts(view: ElementView) -> tuple[Any, ...]:
    state = tuple(s for s in view.state if s != "focused")
    return view.role, view.name, state, tuple(view.actions), view.text


def _view(element_id: str, node: RawNode, monitors: list[Monitor]) -> ElementView:
    state = ["enabled" if node.enabled else "disabled"]
    state += [flag for flag in ("focused", "offscreen", "password") if getattr(node, flag)]
    state += [s for s in node.states if s in _STATES or s.startswith("value ")]
    if node.popup:
        state.append("menu")
    return ElementView(
        id=element_id,
        role=node.role,
        name=clean(node.name, NAME_CHARS),
        automation_id=clean(node.automation_id, AUTOMATION_ID_CHARS),
        state=state,
        rect=list(node.rect),
        monitor=monitor_for(node.rect, monitors),
        depth=node.depth,
        actions=[a for a in node.actions if a in _ACTIONS],
        text="" if node.password else _clean_block(node.text).strip(),
    )


def _needs_front(step: Step) -> bool:
    binding, action, value = step.binding, step.action, step.value
    if action in _MOUSE or _needs_click(binding, action):
        return True
    if action == "send_keys":
        return bool(_MENU_KEYS.search(str(value)))
    return _opens_menu(binding, action, value)


def _opens_menu(
    node: RawNode | ElementBinding, action: str, value: Value, strokes: tuple[Stroke, ...] = ()
) -> bool:
    """D215: a menu gets the keyboard as soon as it is open, also in a window in the background."""
    if action == "send_keys":
        return any(s in (("vk", 0x79), ("chord", "SHIFT+F10")) for s in strokes)
    if action not in ("invoke", "toggle") and not (action == "expand" and value):
        return False
    return node.popup or node.role in ("menu", "combobox")


def _switched(states: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(s for s in states if s in ("on", "off", "mixed", "expanded", "collapsed"))


def _twins(nodes: tuple[RawNode, ...]) -> frozenset[tuple[str, str]]:
    many = Counter((n.role, n.name) for n in nodes)
    return frozenset(key for key, count in many.items() if count > 1)


def _beside(node: RawNode, nodes: tuple[RawNode, ...]) -> list[RawNode]:
    if node.popup or not node.actions:
        return []
    middle, tall = (node.rect[1] + node.rect[3]) // 2, node.rect[3] - node.rect[1]
    row = [
        n
        for n in nodes
        if n.role in _WORDS
        and n.name
        and n.runtime_id != node.runtime_id
        and not (n.popup or n.offscreen)
        and n.rect[1] <= middle < n.rect[3]
        and n.rect[3] - n.rect[1] <= max(80, 3 * tall)
    ]
    row.sort(key=lambda n: (n.rect[0], n.rect[1], n.name))
    return row[:6]


def _near(node: RawNode, nodes: tuple[RawNode, ...]) -> tuple[str, ...]:
    """The texts in the same row of the window as this control, from left to right."""
    return tuple(clean(n.name, 60) for n in _beside(node, nodes))


def _worth(nodes: tuple[RawNode, ...]) -> list[RawNode]:
    """Without what says nothing and cannot be used: empty boxes, lines, and a text that only
    repeats the control around it."""
    out: list[RawNode] = []
    named: list[tuple[int, str]] = []  # Depth and name of each control around this one.
    for node in nodes:
        while named and named[-1][0] >= node.depth:
            named.pop()
        if not node.name and not node.text and named and node.role in ("image", "group"):
            continue  # The picture in a button is pressed with the button.
        useful = set(node.actions) - {"text"}
        says = bool(clean(node.name, NAME_CHARS)) or bool(clean(node.text, NAME_CHARS))
        around = named[-1][1] if named else None
        if useful and node.name:
            named.append((node.depth, node.name))
        if node.role in _SILENT and not (useful and node.name):
            continue
        if node.role in _BOXES and not says and not useful:
            continue
        if node.role in ("text", "image", "statusbar") and not says and not useful:
            continue
        if around is not None and node.name == around and node.role in ("text", "image"):
            continue
        out.append(node)
    return out


def _cost(view: ElementView) -> int:
    """About as many bytes as its line for the model has."""
    state = sum(len(s) + 1 for s in view.state if s != "enabled")
    names = len(view.name.encode()) + len(view.text.encode()) + len(view.automation_id)
    return 14 + len(view.role) + names + state + 6 * len(view.actions)


def _rank(node: RawNode, tools: bool) -> int:
    """What is kept when not everything fits: first what the work is about, then what is around."""
    if node.focused or node.popup or node.role in ("window", "alert", "dialog"):
        return 0
    if node.text or node.role in _CONTENT:
        return 1
    return 3 if tools else 2


def _chosen(nodes: list[RawNode], costs: list[int], most: int) -> set[int]:
    """The numbers of the controls that fit into the budget."""
    bars: list[int] = []
    order = []
    for number, node in enumerate(nodes):
        while bars and bars[-1] >= node.depth:
            bars.pop()
        order.append((_rank(node, bool(bars)), number))
        if node.role == "toolbar":
            bars.append(node.depth)
    kept, used = set[int](), 0
    for _, number in sorted(order):
        if used + costs[number] > most:
            continue
        used += costs[number]
        kept.add(number)
    return kept


def _bind(
    view: ElementView,
    node: RawNode,
    snapshot: int,
    window: RawWindow,
    shown: str,
    nodes: tuple[RawNode, ...],
    twins: frozenset[tuple[str, str]],
) -> ElementBinding:
    return ElementBinding(
        element_id=view.id,
        snapshot=snapshot,
        hwnd=window.hwnd,
        pid=window.pid,
        window=shown,
        runtime_id=node.runtime_id,
        rect=node.rect,
        role=node.role,
        name=node.name,
        shown_name=view.name,
        password=node.password,
        actions=node.actions,
        popup=node.popup,
        states=node.states,
        text=node.text,
        near=_near(node, nodes),
        near_ids=tuple(n.runtime_id for n in _beside(node, nodes)),
        twin=(node.role, node.name) in twins,
    )


def _begun(b: DesktopBackend) -> int | None:
    """How often the person began to use the mouse or keyboard; None where nobody can tell."""
    began = getattr(b, "began", None)
    return int(began()) if began is not None else None


def _kind(action: str, value: Value) -> str:
    """Keys that press something can open a new view; plain letters cannot."""
    from zoro.desktop.keys import parse_keys, presses

    return "open_keys" if action == "send_keys" and presses(parse_keys(str(value))) else action


def _flat(text: str) -> str:
    return " ".join(text.split()).casefold()


def _typed(step: Step) -> str | None:
    """The plain text that a step writes, when it is long enough to be told apart."""
    if step.action == "set_text":
        text = str(step.value)
    elif step.action == "send_keys":
        text = str(step.value)
        if "{" in text.replace("{{", "").replace("}}", ""):
            return None  # Keys that move or delete: the text may be anywhere by then.
        text = text.replace("{{", "{").replace("}}", "}")
    else:
        return None
    return flat if len(flat := _flat(text)) >= 4 else None


def _nested(binding: ElementBinding, other: RawNode) -> bool:
    a, b = binding.runtime_id[:-1], other.runtime_id[:-1]
    return a != b and (a[: len(b)] == b or b[: len(a)] == a)


def _uses_mouse(step: Step) -> bool:
    return step.action in _MOUSE or _needs_click(step.binding, step.action)


def _needs_click(binding: ElementBinding, action: str) -> bool:
    return action == "invoke" and "invoke" not in binding.actions


def _common(a: Rect, b: Rect) -> Rect:
    return max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])


def _with_edge(part: Rect, full: tuple[int, int]) -> Rect:
    """The changed part with something around it, or nobody can tell where it is."""
    width, height = max(320, part[2] - part[0] + 64), max(200, part[3] - part[1] + 64)
    x, y = (part[0] + part[2]) // 2, (part[1] + part[3]) // 2
    left = max(0, min(x - width // 2, full[0] - width))
    top = max(0, min(y - height // 2, full[1] - height))
    return left, top, min(full[0], left + width), min(full[1], top + height)


def _around(view: View, x: int, y: int) -> bytes:
    """The pixels near a point of a zoomed picture."""
    far, up = 24 * view.scale, 14 * view.scale
    tall = len(view.pixels) // (3 * view.width)
    box = (max(0, x - far), max(0, y - up), min(view.width, x + far), min(tall, y + up))
    return pictures.cut(view.width, view.pixels, box)


def _card(view: View, x: int, y: int) -> tuple[bytes, Rect]:
    """What the card shows of the picture. All of it is compared again before the click."""
    tall = len(view.pixels) // (3 * view.width)
    far, up = 80 * view.scale, 45 * view.scale
    box = (max(0, x - far), max(0, y - up), min(view.width, x + far), min(tall, y + up))
    return pictures.cut(view.width, view.pixels, box), box


def marked(view: View, x: int, y: int) -> bytes:
    """For the card: the surroundings of the point, with a ring and a cross on it."""
    pixels, box = _card(view, x, y)
    width, height = box[2] - box[0], box[3] - box[1]
    return pictures.png(width, height, pictures.mark(width, height, pixels, x - box[0], y - box[1]))


_SILENT = frozenset({"separator", "scrollbar", "ruler", "splitpane", "layeredpane", "viewport"})
_BOXES = frozenset(
    {"panel", "pane", "group", "section", "filler", "toolbar", "menubar", "statusbar", "rootpane"}
    | {"scrollpane", "tab", "list", "tree", "form", "landmark", "custom", "unknown", "combobox"}
)
_CONTENT = frozenset(
    {"edit", "listitem", "dataitem", "treeitem", "table", "document", "tabitem", "checkbox"}
    | {"radiobutton", "combobox", "spinner", "slider", "hyperlink", "heading"}
)
_DRAWN = frozenset({"canvas", "image", "drawingarea", "document", "panel", "custom", "window"})
ZOOM_SIZE = (320, 200)
NEAR = 32  # Points of the screen between two answers that mean the same place (D209).
_MENU_KEYS = re.compile(r"\{(SHIFT\+)?F10\}", re.IGNORECASE)
_MOUSE = {"right_click": "right", "double_click": "double", "drag": "drag", "scroll": "scroll"}
_WORDS = frozenset({"text", "listitem", "dataitem", "treeitem", "hyperlink", "group"})
_UNSURE = frozenset({"desktop_action_failed", "desktop_timeout"})  # It may have happened.
_BY_PATTERN = frozenset({"select", "toggle", "expand"})
_OPENS = frozenset({"invoke", "expand", "send_keys", "right_click", "double_click"})
_OPENERS = frozenset({"menu", "menuitem", "window", "listitem", "dataitem", "document"})
_STATES = frozenset({"on", "off", "mixed", "expanded", "collapsed", "selected"})
_ACTIONS = frozenset({"invoke", "value", "toggle", "select", "expand", "text"})
