"""What a desktop backend (Windows UI Automation, Linux AT-SPI) provides. Every method runs on
the zoro-uia thread only."""

from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

from zoro.desktop.geometry import Monitor, Rect
from zoro.desktop.keys import Stroke

if TYPE_CHECKING:
    from zoro.desktop.apps import App

RuntimeId = tuple[int, ...]
ACTIONS = ("invoke", "value", "toggle", "select", "expand", "text")


class DesktopError(Exception):
    """A typed refusal or failure; the code becomes the tool error code."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class RawWindow:
    hwnd: int
    title: str
    pid: int
    process: str  # lowercase executable basename, "" if unknown
    integrity: int | None  # mandatory integrity level RID; None when it cannot be read
    rect: Rect
    app: str = ""  # The class or app ID that the program chose for itself.
    visible: bool = True  # On a workspace that somebody can see.


@dataclass(frozen=True)
class RawNode:
    runtime_id: RuntimeId
    role: str
    name: str
    automation_id: str
    enabled: bool
    focused: bool
    offscreen: bool
    password: bool
    rect: Rect
    depth: int
    actions: tuple[str, ...]  # subset of ACTIONS, from the Is*PatternAvailable properties
    states: tuple[str, ...]  # "on", "off", "mixed", "expanded", "collapsed", "selected", "value 3"
    popup: bool = False  # In an open menu: it can be pressed, but nobody knows where it is.
    text: str = ""  # The start of what a paragraph, a field or a sheet holds. Never a password.


@dataclass(frozen=True)
class RawTree:
    nodes: tuple[RawNode, ...]  # pre-order, the window first (depth 0)
    seen: int
    truncated: tuple[str, ...]  # "nodes" and/or "depth"


class DesktopBackend(Protocol):
    def owned(self, pid: int) -> bool: ...  # Zoro's process or one of its descendants
    def own_integrity(self) -> int | None: ...
    def monitors(self) -> list[Monitor]: ...
    def windows(self, limit: int) -> list[RawWindow]: ...  # top-level, front to back
    def window(self, hwnd: int) -> RawWindow | None: ...
    def foreground(self) -> int: ...
    def tree(self, hwnd: int, max_nodes: int, max_depth: int) -> RawTree: ...
    def find(self, hwnd: int, runtime_id: RuntimeId) -> RawNode | None: ...
    def perform(self, hwnd: int, runtime_id: RuntimeId, action: str, value: str | None) -> None: ...
    def focus_window(self, hwnd: int) -> bool: ...
    def focus_element(self, hwnd: int, runtime_id: RuntimeId) -> bool: ...
    def focused(self) -> tuple[int, RuntimeId] | None: ...
    # The name of what a click at the point reaches inside this element; None: not surely this one.
    # `inside`: any control within it will do.
    def hit(
        self, hwnd: int, runtime_id: RuntimeId, x: int, y: int, inside: bool = False
    ) -> str | None: ...
    def click(self, x: int, y: int) -> None: ...
    # D192: "right", "double", "drag" (to `end`), "scroll" (`end` is sideways or not, and notches).
    def mouse(self, hwnd: int, kind: str, x: int, y: int, end: tuple[int, int]) -> None: ...
    def keys(self, strokes: tuple[Stroke, ...]) -> None: ...
    def keys_to(self, hwnd: int, strokes: tuple[Stroke, ...]) -> None: ...  # D194: hidden window.
    def background(self) -> bool: ...  # Whether this desktop can do that (D194).
    def blocked(self) -> str | None: ...  # "locked", "prompt" or None: nothing may be done now.
    def quiet(self, seconds: float) -> bool: ...  # Nobody touches the mouse or the keyboard.
    def watch(self, hwnd: int) -> tuple[int, str, tuple[int, int] | None]: ...  # The person's view.
    def selected_text(self, hwnd: int, runtime_id: RuntimeId, limit: int) -> str | None: ...
    # D142: the window as a small picture, only while nothing else is in front of it.
    def capture(self, hwnd: int) -> tuple[bytes, str, int, int]: ...  # data, type, width, height
    # D195: one part of the window, sharp, as a PNG, and its bare pixels to compare later.
    def part(self, hwnd: int, rect: Rect) -> tuple[bytes, int, int, bytes]: ...
    def launch(self, entry: "App", hidden: bool = False) -> None: ...
    def close(self) -> None: ...


class HighlightHandle(Protocol):
    def close(self) -> None: ...


class Highlighter(Protocol):
    def show(self, rect: Rect) -> HighlightHandle: ...
    def close_all(self) -> None: ...
