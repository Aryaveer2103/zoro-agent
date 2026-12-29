"""The real backend: UI Automation through comtypes, on the zoro-uia STA thread only (D53-D55).

Created by the worker thread, which first enters a single-threaded apartment and per-monitor
v2 DPI awareness, so every rect is in physical pixels. Never imported at module level elsewhere.
"""

import array
import atexit
import os
import sys
from typing import TYPE_CHECKING, Any

from zoro.desktop import win32
from zoro.desktop.backend import DesktopError, RawNode, RawTree, RawWindow, RuntimeId
from zoro.desktop.geometry import Monitor, Rect
from zoro.desktop.keys import Stroke

if TYPE_CHECKING:
    from zoro.desktop.apps import App

_ROLES = {
    50000: "button", 50001: "calendar", 50002: "checkbox", 50003: "combobox", 50004: "edit",
    50005: "hyperlink", 50006: "image", 50007: "listitem", 50008: "list", 50009: "menu",
    50010: "menubar", 50011: "menuitem", 50012: "progressbar", 50013: "radiobutton",
    50014: "scrollbar", 50015: "slider", 50016: "spinner", 50017: "statusbar", 50018: "tab",
    50019: "tabitem", 50020: "text", 50021: "toolbar", 50022: "tooltip", 50023: "tree",
    50024: "treeitem", 50025: "custom", 50026: "group", 50027: "thumb", 50028: "datagrid",
    50029: "dataitem", 50030: "document", 50031: "splitbutton", 50032: "window", 50033: "pane",
    50034: "header", 50035: "headeritem", 50036: "table", 50037: "titlebar", 50038: "separator",
    50039: "semanticzoom", 50040: "appbar",
}  # fmt: skip
_TOGGLE = {0: "off", 1: "on", 2: "mixed"}
_EXPAND = {0: "collapsed", 1: "expanded", 2: "expanded"}  # partially expanded counts as expanded


class UiaBackend:
    def __init__(self) -> None:
        if "comtypes" not in sys.modules:
            sys.coinit_flags = 2  # type: ignore[attr-defined]  # COINIT_APARTMENTTHREADED
        import comtypes
        import comtypes.client

        # comtypes initialises COM for the importing thread and registers a CoUninitialize at
        # exit that would run on the main thread; this thread balances its own call in close().
        atexit.unregister(comtypes._shutdown)
        comtypes.CoInitializeEx(comtypes.COINIT_APARTMENTTHREADED)
        self._comtypes = comtypes
        win32.set_thread_per_monitor_v2()
        uia: Any = comtypes.client.GetModule("UIAutomationCore.dll")
        self._u = uia
        self._auto: Any = comtypes.client.CreateObject(
            uia.CUIAutomation, interface=uia.IUIAutomation
        )
        self._props = [
            uia.UIA_RuntimeIdPropertyId,
            uia.UIA_ControlTypePropertyId,
            uia.UIA_NamePropertyId,
            uia.UIA_AutomationIdPropertyId,
            uia.UIA_IsEnabledPropertyId,
            uia.UIA_HasKeyboardFocusPropertyId,
            uia.UIA_IsOffscreenPropertyId,
            uia.UIA_IsPasswordPropertyId,
            uia.UIA_BoundingRectanglePropertyId,
            uia.UIA_IsInvokePatternAvailablePropertyId,
            uia.UIA_IsValuePatternAvailablePropertyId,
            uia.UIA_IsTogglePatternAvailablePropertyId,
            uia.UIA_IsSelectionItemPatternAvailablePropertyId,
            uia.UIA_IsExpandCollapsePatternAvailablePropertyId,
            uia.UIA_IsTextPatternAvailablePropertyId,
            uia.UIA_ToggleToggleStatePropertyId,
            uia.UIA_ExpandCollapseExpandCollapseStatePropertyId,
            uia.UIA_SelectionItemIsSelectedPropertyId,
        ]  # No Value property is ever requested (edit contents stay private).
        self._tree_request = self._request(uia.TreeScope_Subtree, full=False)
        self._one_request = self._request(uia.TreeScope_Element, full=True)
        self._own_integrity = win32.integrity(None)
        self._last: tuple[tuple[int, RuntimeId], Any] | None = None

    def _request(self, scope: int, *, full: bool) -> Any:
        request = self._auto.CreateCacheRequest()
        for prop in self._props:
            request.AddProperty(prop)
        request.TreeScope = scope
        request.TreeFilter = self._auto.ControlViewCondition
        if not full:
            request.AutomationElementMode = self._u.AutomationElementMode_None
        return request

    def _call(self, function: Any, *args: Any) -> Any:
        try:
            return function(*args)
        except (self._comtypes.COMError, OSError, ValueError):
            raise DesktopError("desktop_action_failed", "UI Automation call failed") from None

    # Windows and monitors (Win32).

    def owned(self, pid: int) -> bool:
        return win32.descends_from(pid, os.getpid())

    def own_integrity(self) -> int | None:
        return self._own_integrity

    def monitors(self) -> list[Monitor]:
        return win32.monitors()

    def window(self, hwnd: int) -> RawWindow | None:
        if not hwnd or not win32.is_window(hwnd):
            return None
        pid = win32.window_pid(hwnd)
        return RawWindow(
            hwnd=hwnd,
            title=win32.window_title(hwnd),
            pid=pid,
            process=win32.process_name(pid),
            integrity=win32.integrity(pid),
            rect=win32.window_rect(hwnd),
        )

    def windows(self, limit: int) -> list[RawWindow]:
        rows = (self.window(hwnd) for hwnd in win32.window_handles(limit))
        return [row for row in rows if row is not None]

    def foreground(self) -> int:
        return win32.foreground()

    # The tree: one cached cross-process call for the whole control-view subtree.

    def _node(self, element: Any, depth: int) -> RawNode:
        u = self._u

        def cached(prop: int) -> Any:
            return element.GetCachedPropertyValue(prop)

        box = element.CachedBoundingRectangle
        actions = tuple(
            name
            for name, prop in (
                ("invoke", u.UIA_IsInvokePatternAvailablePropertyId),
                ("value", u.UIA_IsValuePatternAvailablePropertyId),
                ("toggle", u.UIA_IsTogglePatternAvailablePropertyId),
                ("select", u.UIA_IsSelectionItemPatternAvailablePropertyId),
                ("expand", u.UIA_IsExpandCollapsePatternAvailablePropertyId),
                ("text", u.UIA_IsTextPatternAvailablePropertyId),
            )
            if cached(prop) is True
        )
        states: list[str] = []
        toggle = cached(u.UIA_ToggleToggleStatePropertyId)
        if "toggle" in actions and isinstance(toggle, int) and toggle in _TOGGLE:
            states.append(_TOGGLE[toggle])
        expand = cached(u.UIA_ExpandCollapseExpandCollapseStatePropertyId)
        if "expand" in actions and isinstance(expand, int) and expand in _EXPAND:
            states.append(_EXPAND[expand])
        if "select" in actions and cached(u.UIA_SelectionItemIsSelectedPropertyId) is True:
            states.append("selected")
        runtime_id = cached(u.UIA_RuntimeIdPropertyId)
        return RawNode(
            runtime_id=tuple(int(i) for i in runtime_id) if runtime_id else (),
            role=_ROLES.get(int(element.CachedControlType), "custom"),
            name=str(element.CachedName or ""),
            automation_id=str(element.CachedAutomationId or ""),
            enabled=bool(element.CachedIsEnabled),
            focused=bool(element.CachedHasKeyboardFocus),
            offscreen=bool(element.CachedIsOffscreen),
            password=bool(element.CachedIsPassword),
            rect=(int(box.left), int(box.top), int(box.right), int(box.bottom)),
            depth=depth,
            actions=actions,
            states=tuple(states),
        )

    def tree(self, hwnd: int, max_nodes: int, max_depth: int) -> RawTree:
        root = self._call(self._auto.ElementFromHandleBuildCache, hwnd, self._tree_request)
        nodes: list[RawNode] = []
        truncated: list[str] = []
        stack: list[tuple[Any, int]] = [(root, 0)]
        while stack:
            element, depth = stack.pop()
            if len(nodes) >= max_nodes:
                truncated.append("nodes")
                break
            nodes.append(self._node(element, depth))
            children = element.GetCachedChildren()
            count = children.Length if children else 0
            if count and depth + 1 > max_depth:
                if "depth" not in truncated:
                    truncated.append("depth")
                continue
            for index in reversed(range(count)):
                stack.append((children.GetElement(index), depth + 1))
        return RawTree(nodes=tuple(nodes), seen=len(nodes), truncated=tuple(truncated))

    # Re-resolution and actions.

    def _variant(self, runtime_id: RuntimeId) -> Any:
        from comtypes.automation import VARIANT

        return VARIANT(array.array("i", runtime_id))  # VT_ARRAY | VT_I4, as UIA stores it

    def find(self, hwnd: int, runtime_id: RuntimeId) -> RawNode | None:
        self._last = None
        if not runtime_id or not win32.is_window(hwnd):
            return None
        root = self._call(self._auto.ElementFromHandle, hwnd)
        condition = self._auto.CreatePropertyCondition(
            self._u.UIA_RuntimeIdPropertyId, self._variant(runtime_id)
        )
        element = self._call(
            root.FindFirstBuildCache, self._u.TreeScope_Subtree, condition, self._one_request
        )
        if not element:
            return None
        self._last = ((hwnd, runtime_id), element)
        return self._node(element, 0)

    def _element(self, hwnd: int, runtime_id: RuntimeId) -> Any:
        if self._last is None or self._last[0] != (hwnd, runtime_id):
            if self.find(hwnd, runtime_id) is None or self._last is None:
                raise DesktopError("desktop_element_gone", "The element is gone")
        return self._last[1]

    def _pattern(self, element: Any, pattern_id: int, interface: Any) -> Any:
        pattern = self._call(element.GetCurrentPattern, pattern_id)
        if not pattern:
            raise DesktopError("desktop_no_pattern", "The element lacks that pattern")
        return pattern.QueryInterface(interface)

    def perform(self, hwnd: int, runtime_id: RuntimeId, action: str, value: str | None) -> None:
        u, element = self._u, self._element(hwnd, runtime_id)
        if action == "invoke":
            pattern = self._pattern(element, u.UIA_InvokePatternId, u.IUIAutomationInvokePattern)
            self._call(pattern.Invoke)
        elif action == "value":
            pattern = self._pattern(element, u.UIA_ValuePatternId, u.IUIAutomationValuePattern)
            self._call(pattern.SetValue, value or "")
        elif action == "toggle":
            pattern = self._pattern(element, u.UIA_TogglePatternId, u.IUIAutomationTogglePattern)
            self._call(pattern.Toggle)
        elif action == "select":
            pattern = self._pattern(
                element, u.UIA_SelectionItemPatternId, u.IUIAutomationSelectionItemPattern
            )
            self._call(pattern.Select)
        elif action in ("expand", "collapse"):
            pattern = self._pattern(
                element, u.UIA_ExpandCollapsePatternId, u.IUIAutomationExpandCollapsePattern
            )
            self._call(pattern.Expand if action == "expand" else pattern.Collapse)
        else:
            raise DesktopError("desktop_no_pattern", "Unknown action")

    def focus_window(self, hwnd: int) -> bool:
        try:
            self._auto.ElementFromHandle(hwnd).SetFocus()
        except self._comtypes.COMError:
            pass  # Windows may refuse; the foreground check below decides.
        return win32.bring_to_front(hwnd)

    def focus_element(self, hwnd: int, runtime_id: RuntimeId) -> bool:
        element = self._element(hwnd, runtime_id)
        try:
            element.SetFocus()
        except self._comtypes.COMError:
            return False
        return True

    def focused(self) -> tuple[int, RuntimeId] | None:
        try:
            element = self._auto.GetFocusedElementBuildCache(self._one_request)
        except self._comtypes.COMError:
            return None
        if not element:
            return None
        runtime_id = element.GetCachedPropertyValue(self._u.UIA_RuntimeIdPropertyId)
        hwnd = win32.foreground()  # Keyboard focus lives in the foreground window.
        return (hwnd, tuple(int(i) for i in runtime_id)) if hwnd and runtime_id else None

    def element_at(self, x: int, y: int) -> RuntimeId | None:
        try:
            element = self._auto.ElementFromPointBuildCache(
                self._u.tagPOINT(x, y), self._one_request
            )
        except self._comtypes.COMError:
            return None
        if not element:
            return None
        runtime_id = element.GetCachedPropertyValue(self._u.UIA_RuntimeIdPropertyId)
        return tuple(int(i) for i in runtime_id) if runtime_id else None

    def hit(
        self, hwnd: int, runtime_id: RuntimeId, x: int, y: int, inside: bool = False
    ) -> str | None:
        if self.element_at(x, y) != runtime_id:
            return None
        node = self.find(hwnd, runtime_id)
        return node.name if node is not None else None

    def click(self, x: int, y: int) -> None:
        win32.click(x, y)

    def keys(self, strokes: tuple[Stroke, ...]) -> None:
        win32.type_strokes(strokes)

    # Not built for Windows yet (D192-D195). The tools for these do not exist there.

    def mouse(self, hwnd: int, kind: str, x: int, y: int, end: tuple[int, int]) -> None:
        raise DesktopError("desktop_unavailable", "Only a plain click works on Windows")

    def keys_to(self, hwnd: int, strokes: tuple[Stroke, ...]) -> None:
        raise DesktopError("desktop_not_foreground", "Focus the window first")

    def part(self, hwnd: int, rect: Rect) -> tuple[bytes, int, int, bytes]:
        raise DesktopError("desktop_unavailable", "Window pictures are not available on Windows")

    def background(self) -> bool:
        return False

    def blocked(self) -> str | None:
        return None  # The lock screen and UAC live on a desktop that Zoro cannot reach.

    def quiet(self, seconds: float) -> bool:
        return True

    def watch(self, hwnd: int) -> tuple[int, str, tuple[int, int] | None]:
        return win32.foreground() or 0, "", None

    def selected_text(self, hwnd: int, runtime_id: RuntimeId, limit: int) -> str | None:
        u = self._u
        try:
            element = self._element(hwnd, runtime_id)
            pattern = self._pattern(element, u.UIA_TextPatternId, u.IUIAutomationTextPattern)
        except DesktopError:
            return None
        ranges = self._call(pattern.GetSelection)
        parts: list[str] = []
        remaining = limit
        for index in range(ranges.Length if ranges else 0):
            if remaining <= 0:
                break
            text = str(self._call(ranges.GetElement(index).GetText, remaining) or "")
            parts.append(text)
            remaining -= len(text)
        return "".join(parts)

    def capture(self, hwnd: int) -> tuple[bytes, str, int, int]:
        raise DesktopError("desktop_unavailable", "Window pictures are not available on Windows")

    def launch(self, entry: "App", hidden: bool = False) -> None:
        assert entry.launch is not None
        if hidden:
            raise DesktopError("desktop_unavailable", "Opening apps hidden needs Hyprland")
        try:
            os.startfile(entry.launch[1])  # ShellExecute, no shell
        except OSError:
            raise DesktopError("desktop_launch_failed", "Windows could not start the app") from None

    def close(self) -> None:
        self._last = None
        self._tree_request = self._one_request = self._auto = None
        import gc

        gc.collect()  # Release every COM pointer on this thread before leaving the apartment.
        self._comtypes.CoUninitialize()
