"""Opening Zoro while it already runs (D228). The close button only hides the window, so
most second starts come from a person who sees no window. They used to end with a line in a terminal
that nobody saw.

The start now asks the running Zoro for its version. The same version shows its window. After an
update, an idle old one makes room, and one with a task shows its window and keeps working. A Zoro
that does not know these words (before alpha.9) or does not answer is closed only after a yes in a
dialog."""

import os
import signal
import sys
import time
from collections.abc import Callable
from typing import Protocol

from zoro.product import NAME, VERSION
from zoro.shell.unix_instance import InstanceRefused, Occupied, UnixSingleInstance, holder, send

OLDER = (
    f"An older version of {NAME} is still running. Close it and open the new one?\n\n"
    "A task that is running in it would stop."
)
SILENT = (
    f"{NAME} is running but does not answer. Close it and open it again?\n\n"
    "A task that is running in it would stop."
)
_START_S = 12.0  # A Zoro that is just starting answers within this time.
_QUIT_S = 15.0
_KILL_S = 5.0


class Ask(Protocol):
    def __call__(self, question: str) -> bool: ...


def ask(question: str) -> bool:
    """A plain system dialog: the window with Zoro's own cards does not exist yet."""
    import gi

    gi.require_version("Gtk", "3.0")
    from gi.repository import Gtk

    ready, _ = Gtk.init_check()
    if not ready:
        return False
    dialog = Gtk.MessageDialog(message_type=Gtk.MessageType.QUESTION, text=question)
    dialog.set_title(NAME)
    dialog.add_button("Cancel", Gtk.ResponseType.CANCEL)
    dialog.add_button("Close it and open", Gtk.ResponseType.YES)
    dialog.set_default_response(Gtk.ResponseType.CANCEL)
    answer = dialog.run()
    dialog.destroy()
    while Gtk.events_pending():
        Gtk.main_iteration()
    return bool(answer == Gtk.ResponseType.YES)


def _acquired(instance: UnixSingleInstance, seconds: float) -> bool:
    end = time.monotonic() + seconds
    while not instance.acquire():
        if time.monotonic() > end:
            return False
        time.sleep(0.1)
    return True


def _process(instance: UnixSingleInstance) -> int | None:
    """A handle on the process that holds the socket. It stays that process, also when its number
    is used again while the question is open."""
    if sys.platform != "linux":
        return None
    try:
        pid = holder(instance.path)
        return None if pid is None else os.pidfd_open(pid)
    except (Occupied, ProcessLookupError):
        return None


def _close(instance: UnixSingleInstance, process: int | None) -> bool:
    """The same shutdown as Quit, then by force."""
    if sys.platform != "linux" or process is None:
        return instance.acquire()
    for number, seconds in ((signal.SIGTERM, _QUIT_S), (signal.SIGKILL, _KILL_S)):
        try:
            signal.pidfd_send_signal(process, number)
        except ProcessLookupError:
            pass
        if _acquired(instance, seconds):
            return True
    return False


def open_again(
    instance: UnixSingleInstance,
    *,
    tell: Callable[[str], None],
    busy: Callable[[], None],
    ask: Ask = ask,
    start_s: float = _START_S,
) -> bool:
    """True when the other Zoro has gone and `instance` is held; False when it stays."""
    process = _process(instance)
    try:
        return _open_again(instance, process, tell, busy, ask, start_s)
    finally:
        if process is not None:
            os.close(process)


def _open_again(
    instance: UnixSingleInstance,
    process: int | None,
    tell: Callable[[str], None],
    busy: Callable[[], None],
    ask: Ask,
    start_s: float,
) -> bool:
    end = time.monotonic() + start_s
    while (version := send("version", instance.path)) is None and time.monotonic() < end:
        if instance.acquire():
            return True  # It was just closing.
        time.sleep(0.3)
    if version == VERSION:
        if send("show", instance.path) == "ok":
            tell(f"{NAME} is already running; its window is open now")
            return False
        question = SILENT
    elif version is None:
        question = SILENT
    elif version == "refused":
        question = OLDER
    else:
        reply = send("replace", instance.path)
        if reply == "ok" and _acquired(instance, _QUIT_S):
            return True
        if reply == "busy":
            send("show", instance.path)
            tell(f"{NAME} {version} is working on a task. Quit it afterwards to open {VERSION}")
            busy()
            return False
        question = SILENT
    if not ask(question):
        tell(f"{NAME} is already running and was left as it is")
        return False
    if _close(instance, process):
        return True
    raise InstanceRefused(f"{NAME} is running, does not answer and cannot be closed")
