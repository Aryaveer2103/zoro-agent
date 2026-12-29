"""Zoro's own small functions for exact commands (D176): timers, sound, media keys, clock, battery.

Only a person's exact command reaches them. They are not tools: a model, page or file cannot."""

import asyncio
import shutil
import sys
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from zoro.background import state
from zoro.quick import Quick

MAX_TIMERS = 20
STEP = 5  # Percent for "louder" and "quieter".


class QuickError(Exception):
    """Fixed words for the person."""


def spoken(seconds: float) -> str:
    left = max(0, round(seconds))
    parts = [(left // 3600, "hour"), (left % 3600 // 60, "minute"), (left % 60, "second")]
    said = [f"{n} {word}{'' if n == 1 else 's'}" for n, word in parts if n]
    return " ".join(said[:2]) or "0 seconds"


@dataclass(eq=False)
class Timer:
    ends: float
    note: str | None
    saved: str | None = None  # Its place in the background service's list (D182).
    task: "asyncio.Task[None] | None" = field(default=None, repr=False)


class Timers:
    """They run while Zoro runs. `rang` is told when one ends. With the background service on
    (`where`), each is also in its list, and goes on when the window is closed (D182)."""

    def __init__(
        self,
        rang: Callable[[Timer], Awaitable[None]],
        where: Callable[[], Path | None] = lambda: None,
    ):
        self._rang, self.running, self.where = rang, list[Timer](), where

    async def keep(self, timer: Timer, seconds: int) -> bool:
        where = self.where()
        if where is None:
            return False
        at = time.time() + seconds
        try:
            wait = await asyncio.to_thread(state.add, where, "timer", at=at, note=timer.note or "")
        except (OSError, ValueError, TimeoutError):
            return False
        timer.saved = wait.id
        return True

    async def forget(self, timers: list[Timer]) -> int:
        """How many were still in the service's list. One that cannot be asked counts as there."""
        where, there = self.where(), 0
        for timer in timers:
            if where is None:
                there += timer.saved is not None
            elif timer.saved is not None:
                try:
                    there += await asyncio.to_thread(state.remove, where, timer.saved)
                except (OSError, TimeoutError):
                    there += 1
        return there

    async def restore(self) -> None:
        """Timers that were set before this window opened."""
        where = self.where()
        if where is None:
            return
        have = {t.saved for t in self.running}
        for wait in (await asyncio.to_thread(state.load, where)).waits:
            left = wait.at - time.time()
            if wait.kind == "timer" and left > 0 and wait.id not in have:
                self.start(left, wait.note or None).saved = wait.id

    def start(self, seconds: float, note: str | None) -> Timer:
        if len(self.running) >= MAX_TIMERS:
            raise QuickError(f"There are already {MAX_TIMERS} timers. Cancel some first.")
        timer = Timer(time.monotonic() + seconds, note)
        timer.task = asyncio.get_running_loop().create_task(self._wait(timer, seconds))
        self.running.append(timer)
        return timer

    async def _wait(self, timer: Timer, seconds: float) -> None:
        await asyncio.sleep(seconds)
        self.running.remove(timer)
        await self._rang(timer)

    def cancel(self, newest: bool = False) -> int:
        """Only here: a timer that the background service keeps goes on there."""
        return len(self.stop(newest))

    def stop(self, newest: bool = False) -> list[Timer]:
        stopped = self.running[-1:] if newest else self.running
        self.running = self.running[:-1] if newest else []
        for timer in stopped:
            if timer.task is not None:
                timer.task.cancel()
        return stopped

    def told(self) -> str:
        if not self.running:
            return "No timer is running."
        now = time.monotonic()
        rows = sorted(self.running, key=lambda t: t.ends)
        return "\n".join(
            f"{spoken(t.ends - now)} left" + (f": {t.note}" if t.note else "") for t in rows
        )


async def _program(*command: str) -> str:
    """A fixed command of the sound system; nothing of the person's text is in it."""
    process = await asyncio.create_subprocess_exec(
        *command,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        out, _ = await asyncio.wait_for(process.communicate(), 3)
    except TimeoutError:
        process.kill()
        await process.wait()
        raise QuickError("The sound system did not answer.") from None
    if process.returncode:
        raise QuickError("The sound system refused that.")
    return out.decode(errors="replace")


async def volume(wanted: Any) -> str:
    tool = shutil.which("wpctl")
    if tool is None:
        raise QuickError("I can only change the volume through PipeWire (wpctl) on this computer.")
    sink = "@DEFAULT_AUDIO_SINK@"
    if wanted in ("mute", "unmute"):
        await _program(tool, "set-mute", sink, "1" if wanted == "mute" else "0")
    else:
        change = {"up": f"{STEP}%+", "down": f"{STEP}%-"}.get(wanted, f"{wanted}%")
        await _program(tool, "set-volume", "--limit", "1.0", sink, change)
    words = (await _program(tool, "get-volume", sink)).split()  # "Volume: 0.40 [MUTED]"
    try:
        level = round(float(words[1]) * 100)
    except (IndexError, ValueError):
        raise QuickError("The sound system did not say the volume.") from None
    return f"The volume is {level}%" + (", muted." if "[MUTED]" in words else ".")


_KEYS = {"pause": "Pause", "play": "Play", "next": "Next", "previous": "Previous"}
_DONE = {
    "pause": "Paused.",
    "play": "Playing.",
    "next": "Next track.",
    "previous": "Previous track.",
}


def _media(wanted: str) -> str:
    from jeepney import DBusAddress, Properties, new_method_call
    from jeepney.bus_messages import message_bus
    from jeepney.io.blocking import open_dbus_connection
    from jeepney.wrappers import unwrap_msg

    prefix = "org.mpris.MediaPlayer2."
    with open_dbus_connection(bus="SESSION") as bus:

        def ask(message: Any) -> Any:
            return unwrap_msg(bus.send_and_get_reply(message, timeout=2.0))

        states: dict[str, str] = {}
        for name in ask(message_bus.ListNames())[0]:
            if name.startswith(prefix):
                player = DBusAddress("/org/mpris/MediaPlayer2", name, prefix + "Player")
                try:
                    states[name] = ask(Properties(player).get("PlaybackStatus"))[0][1]
                except Exception:  # One player that does not answer must not hide the others.
                    continue
        playing = [n for n, s in states.items() if s == "Playing"]
        paused = [n for n, s in states.items() if s == "Paused"]
        chosen = playing if wanted == "pause" else (playing or paused or list(states))[:1]
        if not chosen:
            raise QuickError(
                "Nothing is playing." if wanted == "pause" else "No media player is open."
            )
        for name in chosen:
            player = DBusAddress("/org/mpris/MediaPlayer2", name, prefix + "Player")
            ask(new_method_call(player, _KEYS[wanted]))
    return _DONE[wanted]


async def media(wanted: str) -> str:
    if sys.platform == "win32":
        raise QuickError("Media keys work on Linux only.")
    try:
        return await asyncio.to_thread(_media, wanted)
    except QuickError:
        raise
    except Exception:
        raise QuickError("The media player did not answer.") from None


def clock(wanted: str) -> str:
    now = time.localtime()
    if wanted == "time":
        return f"It is {time.strftime('%H:%M', now)}."
    return f"It is {time.strftime('%A', now)}, {now.tm_mday} {time.strftime('%B %Y', now)}."


def battery(folder: Path = Path("/sys/class/power_supply")) -> str:
    try:
        for entry in sorted(folder.iterdir()):
            if (entry / "type").read_text().strip() == "Battery" and (entry / "capacity").exists():
                state = (entry / "status").read_text().strip().casefold()
                return f"The battery is at {int((entry / 'capacity').read_text())}%, {state}."
    except (OSError, ValueError):
        pass
    return "This computer does not report a battery."


async def do(
    asked: Quick,
    timers: Timers,
    status: Callable[[], str],
    download: Callable[[], Awaitable[str]] | None = None,
) -> str:
    match asked.kind:
        case "timer":
            timer = timers.start(asked.value, asked.note)
            about = f" I will remind you: {asked.note}." if asked.note else ""
            kept = await timers.keep(timer, asked.value)
            runs = "It also runs with my window closed." if kept else "It runs while I am open."
            return f"Timer set for {spoken(asked.value)}.{about} {runs}"
        case "download":
            if download is None:
                raise QuickError("I can watch a download on Linux only.")
            return await download()
        case "timers":
            return timers.told()
        case "timer_cancel":
            stopped = timers.stop(newest=asked.value == "last")
            await timers.forget(stopped)
            count = len(stopped)
            return f"Stopped {count} timer{'' if count == 1 else 's'}." if count else timers.told()
        case "volume":
            return await volume(asked.value)
        case "media":
            return await media(asked.value)
        case "clock":
            return clock(asked.value)
        case "battery":
            return battery()
        case _:
            return status()
