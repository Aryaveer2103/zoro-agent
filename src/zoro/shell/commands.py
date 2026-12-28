"""D127 L2: the window-command thread on Linux.

On Windows the hotkey thread both owns the global hotkey and runs window commands (pywebview's
show/hide/evaluate_js wait for the GUI thread, so the loop never calls them; D16, D17). Wayland
gives an application no global key grab, so on Linux this thread does only the second job, with
the same `post`/`stop` interface the window driver and the shell already use. Toggle and
push-to-talk arrive from the control socket (unix_instance.py) and run here too.
"""

import logging
import queue
import threading
from collections.abc import Callable

_QUEUE = 64
_log = logging.getLogger("zoro.shell")


class CommandThread:
    def __init__(self, on_command: Callable[[int], None]):
        self._on_command = on_command
        self._jobs: queue.Queue[Callable[[], None] | None] = queue.Queue(maxsize=_QUEUE)
        self._thread = threading.Thread(target=self._run, name="zoro-commands", daemon=True)
        self._stopped = False

    @property
    def alive(self) -> bool:
        return self._thread.is_alive()

    def start(self) -> None:
        self._thread.start()

    def post(self, command: int) -> bool:
        """Queue a window command (SHOW, HIDE, WAKE); False when stopped or full."""
        return self.call(lambda: self._on_command(command))

    def call(self, function: Callable[[], None]) -> bool:
        if self._stopped:
            return False
        try:
            self._jobs.put_nowait(function)
        except queue.Full:
            return False
        return True

    def set_pause(self, combo: str | None, pressed: Callable[[], None] | None = None) -> bool:
        """No global keys on Wayland: clearing succeeds, registering a pause key does not."""
        return combo is None

    def stop(self, timeout: float = 5.0) -> None:
        if self._stopped:
            return
        self._stopped = True
        try:
            self._jobs.put(None, timeout=timeout)
        except queue.Full:
            pass
        if self._thread.ident is not None:
            self._thread.join(timeout)

    def _run(self) -> None:
        while True:
            job = self._jobs.get()
            if job is None:
                return
            try:
                job()
            except Exception:
                _log.exception("window command failed")
