"""The same waiting, inside the open window (D182): for "when the download is finished, tell me".

It runs next to the background service without a clash: whoever takes a wait off the list tells
the person, and nobody else does."""

import asyncio
import contextlib
import os
import re
import sys
from collections.abc import Callable
from pathlib import Path

from zoro.background import state

WORDS = {
    "timer": "Your timer has ended.",
    "done": "Your download is finished.",
    "stopped": "Your download stopped without leaving a file.",
}


def downloads() -> Path | None:
    """The person's download folder, as their desktop names it."""
    config = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    found = Path.home() / "Downloads"
    try:
        told = Path(config, "user-dirs.dirs").read_text(encoding="utf-8")[:65536]
        line = re.search(r'^XDG_DOWNLOAD_DIR="([^"\n]+)"', told, re.MULTILINE)
        if line is not None:
            found = Path(line[1].replace("$HOME", str(Path.home())))
    except (OSError, ValueError):
        pass
    return found if found.is_absolute() and found.is_dir() and found != Path.home() else None


async def remember(where: Path, folder: Path) -> str | None:
    """Put a download on the list. Returns fixed words when that did not work."""
    try:
        await asyncio.to_thread(state.add, where, "download", watch=str(folder))
    except ValueError as exc:
        return str(exc)
    except (OSError, TimeoutError):
        return "I could not write that down."
    return None


async def _waits(where: Path) -> bool:
    now = await asyncio.to_thread(state.load, where)
    return any(w.kind == "download" for w in now.waits)


async def wait(where: Path, tell: Callable[[str], None]) -> None:
    """Until no download is waited for any more. The kernel wakes it; it does not poll."""
    if sys.platform != "win32":
        from zoro.background.waiting import Service

        loop, changed = asyncio.get_running_loop(), asyncio.Event()

        def told(what: str) -> None:  # Called on the working thread.
            loop.call_soon_threadsafe(tell, what)

        service = Service(where, tell=told, start_job=lambda: None, busy=lambda: True)
        loop.add_reader(service.fd, changed.set)
        try:
            while await _waits(where):
                changed.clear()
                longest = await asyncio.to_thread(service.step)
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(changed.wait(), longest)
        finally:
            loop.remove_reader(service.fd)
            service.close()
