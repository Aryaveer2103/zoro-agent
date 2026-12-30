"""The one pywebview window (D18) and the driver that controls it without blocking the loop.

pywebview's show, hide and evaluate_js wait for the GUI thread. The loop therefore never
calls them: show/hide/wake post a command to the hotkey thread, which runs it (D16, D17).
Python only ever runs the constant WAKE expression; the page then pulls events over the bridge.
"""

import sys
import threading
import time
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

WAKE = "window.zoroWake()"
SHOW, HIDE, WAKE_COMMAND, QUICK, FULL = 1, 2, 3, 4, 5
QUICK_SIZE = (720, 132)  # D165: the bar; the page draws only the message box when it is this low.
START_OPTIONS: dict[str, Any] = {
    # D127 L2: Edge WebView2 on Windows (unchanged); GTK + WebKitGTK 4.1 on Linux.
    "gui": "gtk" if sys.platform.startswith("linux") else "edgechromium",
    "debug": False,
    "private_mode": True,
    "http_server": False,
}
WINDOW_OPTIONS: dict[str, Any] = {
    "width": 1120,  # D165: the conversation and what Zoro is doing, side by side.
    "height": 740,
    "min_size": (420, 120),
    "background_color": "#14110F",  # The dark theme's background: no white flash at show.
    "hidden": True,
}
_LOAD_WAIT_S = 10.0


def index_url() -> str:
    """The bundled page as a file:// URL: no local HTTP server is started."""
    return Path(__file__).with_name("ui").joinpath("index.html").resolve().as_uri()


def create_window(title: str, bridge: dict[str, Callable[..., Any]]) -> Any:
    """The one place a shell window is created (D24): js_api=None, the bridge exposed by name."""
    import webview  # Imported here: the driver and its tests never need pywebview.

    if START_OPTIONS["gui"] == "gtk":  # D127 L2: WebKitGTK enforces the page CSP on eval.
        from zoro.shell import gtk_compat

        gtk_compat.install()
    window = webview.create_window(title, index_url(), js_api=None, **WINDOW_OPTIONS)
    if window is None:
        raise RuntimeError("pywebview did not create the window")
    if START_OPTIONS["gui"] == "gtk":
        gtk_compat.attach(window, WAKE)
    window.expose(*bridge.values())
    return window


class Poster(Protocol):
    def post(self, command: int) -> bool: ...


class WindowDriver:
    """UiDriver for the real window. show/hide/wake return at once from any thread."""

    def __init__(self) -> None:
        self._window: Any = None
        self._poster: Poster | None = None
        self._lock = threading.Lock()
        self._visible = False
        self._small = False
        self._wake_queued = False
        self._closing = False
        self.changed: Callable[[], Any] = lambda: None  # Shown or hidden; must not block.
        self.show_ms: deque[float] = deque(maxlen=100)  # Hotkey dispatch to window shown.

    def attach(self, window: Any, poster: Poster) -> None:
        self._window, self._poster = window, poster

    # Any thread, never blocks.

    def show(self) -> None:
        self._post(SHOW)

    def hide(self) -> None:
        self._post(HIDE)

    def wake(self) -> None:
        with self._lock:
            if self._closing or not self._visible or self._wake_queued:
                return  # Hidden: nothing to draw, so no work until the next show.
            self._wake_queued = True
        if not self._post(WAKE_COMMAND):
            with self._lock:
                self._wake_queued = False

    # Hotkey thread only (these wait for the GUI thread).

    def toggle(self) -> None:
        start = time.perf_counter()
        with self._lock:
            visible = self._visible
        if visible and not self._small:
            self.run(HIDE)
        else:
            self.run(FULL if self._small else SHOW)
            self.show_ms.append((time.perf_counter() - start) * 1000)

    def bring(self) -> None:
        """A second start: the window appears here, also from behind or another workspace."""
        with self._lock:
            visible = self._visible
        if visible:
            self.run(HIDE)
        self.run(FULL if self._small else SHOW)

    @property
    def hidden(self) -> bool:
        with self._lock:
            return not self._visible

    @property
    def loaded(self) -> bool:
        return self._window is not None and self._window.events.loaded.is_set()

    def quick(self) -> None:
        """The hotkey's small bar: shown over what the person is doing, gone on the next press."""
        with self._lock:
            hide = self._visible and self._small
        self.run(HIDE if hide else QUICK)

    def layout(self, small: bool) -> None:
        self._post(QUICK if small else FULL)

    def run(self, command: int) -> None:
        window = self._window
        if window is None or self._closing:
            return
        if command in (QUICK, FULL):
            self._small = command == QUICK
            size = (
                QUICK_SIZE if self._small else (WINDOW_OPTIONS["width"], WINDOW_OPTIONS["height"])
            )
            window.resize(*size)
            command = SHOW
        if command == SHOW:
            # pywebview's GTK `show` hides a window again while it still counts as created hidden.
            window.hidden = False
            window.show()
            with self._lock:
                self._visible = True
            self._wake_now()
            self.changed()
        elif command == HIDE:
            with self._lock:
                self._visible = False
            window.hide()
            self.changed()
        elif command == WAKE_COMMAND:
            with self._lock:
                self._wake_queued = False
                visible = self._visible
            if visible:
                self._wake_now()

    def _wake_now(self) -> None:
        if self._closing:
            return
        try:
            if self._window.events.loaded.is_set():
                self._window.evaluate_js(WAKE)
        except Exception:
            if not self._closing:
                raise

    def pick_folder(self, done: Callable[[str | None], None]) -> bool:
        """U.1 (D77): the system folder dialog on its own short-lived thread (it waits for the
        GUI thread). The person's choice there is the read grant's confirmation."""
        window = self._window
        if window is None or self._closing:
            return False

        def run() -> None:
            path: str | None = None
            try:
                import webview

                chosen = window.create_file_dialog(webview.FileDialog.FOLDER)
                if chosen:
                    path = str(chosen[0])
            except Exception:
                path = None
            done(path)

        threading.Thread(target=run, name="zoro-folder-dialog", daemon=True).start()
        return True

    def save_file(self, done: Callable[[str | None], None], name: str = "zoro-memory.json") -> bool:
        """Phase 6 (D91): the system save dialog, on its own short-lived thread. The person's
        choice there is the confirmation; nothing is written before it."""
        return self._dialog("SAVE", done, save_filename=name, file_types=("JSON file (*.json)",))

    def open_file(self, done: Callable[[str | None], None], kinds: tuple[str, ...]) -> bool:
        """One file for the look of the window (D230); it grants nothing to any task."""
        return self._dialog("OPEN", done, file_types=kinds)

    def _dialog(self, kind: str, done: Callable[[str | None], None], **how: Any) -> bool:
        window = self._window
        if window is None or self._closing:
            return False

        def run() -> None:
            path: str | None = None
            try:
                import webview

                chosen = window.create_file_dialog(getattr(webview.FileDialog, kind), **how)
                if isinstance(chosen, str | Path):
                    path = str(chosen)
                elif chosen:
                    path = str(chosen[0])
            except Exception:
                path = None
            done(path)

        threading.Thread(target=run, name="zoro-file-dialog", daemon=True).start()
        return True

    def begin_shutdown(self) -> None:
        with self._lock:
            self._closing = True
            self._wake_queued = False

    # GUI thread: the close button hides the window; only shutdown destroys it.

    def on_closing(self) -> bool:
        if self._closing:
            return True
        self._post(HIDE)
        return False

    # Worker thread, after the loop has closed.

    def close(self) -> None:
        self.begin_shutdown()
        window = self._window
        if window is not None:
            window.events.loaded.wait(_LOAD_WAIT_S)  # Destroying mid-load can hang.
            window.destroy()

    def _post(self, command: int) -> bool:
        poster = self._poster
        return poster is not None and not self._closing and poster.post(command)
