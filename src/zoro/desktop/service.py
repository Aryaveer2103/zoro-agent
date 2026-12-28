"""Desktop control on the asyncio loop: snapshots, element bindings, checks and actions.

The loop thread owns all controller state. Backend calls run as jobs on the zoro-uia
worker; a job that acts re-resolves and re-checks its element inside the same job, so no
other UIA call runs between the check and the action (D56).
"""

import asyncio
import contextlib
import json
import re
import threading
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import Field

from zoro.contracts import Model, Picture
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
from zoro.desktop.geometry import Monitor, Rect, center, monitor_for
from zoro.desktop.keys import Stroke
from zoro.desktop.worker import UiaWorker
from zoro.policy.approvals import _DIRECTION
from zoro.tools.base import ToolCall

MAX_NODES = 150
MAX_DEPTH = 12
MAX_ELEMENT_BYTES = 8000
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


class ActionResult(Model):
    done: bool = True
    action: str
    method: Method
    snapshot_stale: bool = Field(default=True)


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
    import sys

    if sys.platform != "win32":
        from zoro.desktop.atspi import AtspiBackend

        return AtspiBackend()
    from zoro.desktop.uia import UiaBackend  # Lazy: comtypes loads on the worker thread only.

    return UiaBackend()


class DesktopController:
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
    ):
        self.allow = allow
        self._real_backend = backend_factory is _default_backend
        self._worker = UiaWorker(backend_factory, queue_size=queue_size)
        self._highlighter = highlighter
        self._observe_s = observe_timeout_s
        self._act_s = act_timeout_s
        self._point_s = point_timeout_s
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
            import sys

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
        if not self.allow.allows(window.process):
            raise DesktopError(
                "desktop_app_not_allowed", "That app is not in the desktop allowlist"
            )

    @staticmethod
    def _elevated(b: DesktopBackend, window: RawWindow) -> bool:
        own = b.own_integrity()
        return window.integrity is None or own is None or window.integrity > own

    def _recheck(self, b: DesktopBackend, binding: ElementBinding) -> RawNode:
        window = b.window(binding.hwnd)
        if window is None or window.pid != binding.pid:
            raise DesktopError("desktop_element_gone", "The window is gone; observe again")
        self._admit(b, window)
        node = b.find(binding.hwnd, binding.runtime_id)
        if node is None:
            raise DesktopError("desktop_element_gone", "The element is gone; observe again")
        if (node.rect, node.role, node.name) != (binding.rect, binding.role, binding.name):
            raise DesktopError(
                "desktop_element_moved", "The element changed since the snapshot; observe again"
            )
        if not node.enabled:
            raise DesktopError("desktop_element_disabled", "The element is disabled")
        if node.offscreen:
            raise DesktopError("desktop_element_offscreen", "The element is off screen")
        return node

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

    def window_binding(self, window_id: str) -> WindowBinding:
        binding = self._windows.get(window_id)
        if binding is None:
            raise DesktopError("desktop_stale_window", "Unknown window ID; list windows again")
        return binding

    async def observe(self, window_id: str | None = None) -> Snapshot:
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
        return self._snapshot_from(window, tree, monitors, elevated)

    def _snapshot_from(
        self, window: RawWindow, tree: RawTree, monitors: list[Monitor], elevated: bool
    ) -> Snapshot:
        self._snapshot_seq += 1
        number = self._snapshot_seq
        window_id = self._window_id(window)
        shown_window = self._windows[window_id].shown
        elements: list[ElementView] = []
        bindings: dict[str, ElementBinding] = {}
        truncation = list(tree.truncated)
        used = 2  # "[]"
        for index, node in enumerate(tree.nodes, start=1):
            state = ["enabled" if node.enabled else "disabled"]
            state += [flag for flag in ("focused", "offscreen", "password") if getattr(node, flag)]
            state += [s for s in node.states if s in _STATES]
            view = ElementView(
                id=f"d{number}e{index}",
                role=node.role,
                name=clean(node.name, NAME_CHARS),
                automation_id=clean(node.automation_id, AUTOMATION_ID_CHARS),
                state=state,
                rect=list(node.rect),
                monitor=monitor_for(node.rect, monitors),
                depth=node.depth,
                actions=[a for a in node.actions if a in _ACTIONS],
            )
            size = len(json.dumps(view.model_dump(mode="json")).encode()) + (2 if elements else 0)
            if used + size > MAX_ELEMENT_BYTES:
                truncation.append("bytes")
                break
            used += size
            elements.append(view)
            bindings[view.id] = ElementBinding(
                element_id=view.id,
                snapshot=number,
                hwnd=window.hwnd,
                pid=window.pid,
                window=shown_window,
                runtime_id=node.runtime_id,
                rect=node.rect,
                role=node.role,
                name=node.name,
                shown_name=view.name,
                password=node.password,
                actions=node.actions,
            )
        self._snapshot, self._elements = number, bindings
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

    async def look(self) -> tuple[Picture, int, int, str]:
        """D142: a picture of the front window, under the same rules as reading it."""

        def job(b: DesktopBackend) -> tuple[bytes, str, int, int, str]:
            window = b.window(b.foreground())
            if window is None:
                raise DesktopError("desktop_no_window", "No window to look at")
            self._admit(b, window)
            return *b.capture(window.hwnd), clean(window.title, TITLE_CHARS)

        data, kind, width, height, title = await self._worker.call(job, self._act_s)
        return Picture(data=data, media_type=kind), width, height, title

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
        if action in ("set_text", "send_keys") and binding.password:
            raise DesktopError(
                "desktop_password_field", "Zoro never types into password fields; do it yourself"
            )
        needed = {"set_text": "value", "toggle": "toggle", "select": "select", "expand": "expand"}
        if action in needed and needed[action] not in binding.actions:
            raise DesktopError("desktop_no_pattern", f"The element does not support {action}")
        if action == "invoke" and "invoke" not in binding.actions:
            if _FALLBACK_BLOCKERS & set(binding.actions):
                raise DesktopError(
                    "desktop_no_pattern", "No invoke pattern; use the tool for its other pattern"
                )

    async def act(
        self, binding: ElementBinding, action: str, value: str | bool | None = None
    ) -> ActionResult:
        strokes: tuple[Stroke, ...] = ()
        if action == "send_keys":
            from zoro.desktop.keys import parse_keys

            strokes = parse_keys(str(value))

        def job(b: DesktopBackend) -> Method:
            node = self._recheck(b, binding)
            hwnd, rid = binding.hwnd, binding.runtime_id
            if action == "invoke":
                if "invoke" in node.actions:
                    b.perform(hwnd, rid, "invoke", None)
                    return "pattern"
                if _FALLBACK_BLOCKERS & set(node.actions):
                    raise DesktopError("desktop_no_pattern", "No invoke pattern")
                x, y = center(node.rect)
                if b.foreground() != hwnd:
                    raise DesktopError("desktop_not_foreground", "Focus the window first")
                reached = b.hit(hwnd, rid, x, y)
                if reached is None:
                    raise DesktopError("desktop_occluded", "Something covers the element")
                if FINANCIAL.search(reached):
                    raise DesktopError(
                        "desktop_financial_blocked", "Purchases and payments stay blocked"
                    )
                b.click(x, y)
                return "input"
            if action == "send_keys":
                if node.password:
                    raise DesktopError("desktop_password_field", "Zoro never types passwords")
                if (
                    not b.focus_element(hwnd, rid)
                    or b.focused() != (hwnd, rid)
                    or b.foreground() != hwnd
                ):
                    raise DesktopError(
                        "desktop_focus_refused", "The element did not take the keyboard focus"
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

        try:
            method = await self._worker.call(job, self._act_s)
        finally:
            self._invalidate(binding.snapshot)
        label = action if action != "expand" else ("expand" if value else "collapse")
        return ActionResult(action=label, method=method)

    def _invalidate(self, snapshot: int) -> None:
        if self._snapshot == snapshot:
            self._snapshot, self._elements = None, {}

    async def focus(self, binding: WindowBinding) -> ActionResult:
        def job(b: DesktopBackend) -> None:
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

    async def launch(self, entry: App) -> ActionResult:
        assert entry.launch is not None
        await self._worker.call(lambda b: b.launch(entry), self._act_s)
        return ActionResult(
            action="launch",
            method="uri" if entry.launch[0] == "uri" else "exe",
            snapshot_stale=False,
        )

    # Point before acting (5.2).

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


_STATES = frozenset({"on", "off", "mixed", "expanded", "collapsed", "selected"})
_ACTIONS = frozenset({"invoke", "value", "toggle", "select", "expand", "text"})
