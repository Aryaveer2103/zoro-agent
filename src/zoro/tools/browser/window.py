"""D224: the window of Zoro's browser does not take the keyboard away from the person.

A new window gets the focus on Hyprland and Sway. What the person was just typing in another program
would land in it. So the window that they work in gets the focus back at once. Nothing else is
touched: not when Zoro's own window is in front, not when they went somewhere else meanwhile."""

import asyncio
import contextlib
import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from zoro.desktop.compositor import Compositor, Window

_WAIT_S, _STEP_S, _STAY_S = 12.0, 0.01, 1.0


def _ours(pid: int) -> bool:
    """Started by this process, however far down."""
    for _ in range(12):
        if pid == os.getpid():
            return True
        if pid <= 1:
            return False
        try:
            stat = Path(f"/proc/{pid}/stat").read_text()
        except OSError:
            return False
        pid = int(stat.rsplit(")", 1)[1].split()[1])
    return False


def _front(windows: "list[Window]") -> "Window | None":
    return next((w for w in windows if w.focused), None)


async def _guard(screen: "Compositor", person: int, known: set[int]) -> None:
    """Until the browser's window is there, and a moment longer: some take the focus twice."""
    end = loop_end = asyncio.get_running_loop().time() + _WAIT_S
    while (now := asyncio.get_running_loop().time()) < min(end, loop_end):
        windows = await asyncio.to_thread(screen.windows)
        fresh = [w for w in windows if w.id not in known and _ours(w.pid)]
        if fresh:
            end = min(end, now + _STAY_S)
        front = _front(windows)
        if front is not None and any(w.id == front.id for w in fresh):
            await asyncio.to_thread(screen.focus, person)
        await asyncio.sleep(_STEP_S)


def keep_the_keyboard(screen: "Compositor | None" = None) -> asyncio.Task[None] | None:
    """Call right before a visible browser starts. The task ends by itself."""
    if screen is None:
        if sys.platform != "linux":
            return None
        from zoro.desktop.backend import DesktopError
        from zoro.desktop.compositor import detect

        try:
            screen = detect()
        except DesktopError:
            return None
    found = screen

    async def run() -> None:
        with contextlib.suppress(Exception):  # A comfort: it never stops the browser.
            windows = await asyncio.to_thread(found.windows)
            person = _front(windows)
            if person is not None and not _ours(person.pid):
                await _guard(found, person.id, {w.id for w in windows})

    return asyncio.get_running_loop().create_task(run())
