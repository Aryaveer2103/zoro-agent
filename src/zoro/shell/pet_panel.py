"""The widget as the core sees it (D231). It shows the task that runs and passes on what the person
did there: a request, the window it is about, "while I'm away", stop. It never answers a card; when
one is open it says so and opens the window. Its process is a child without any of Zoro's keys."""

import asyncio
import json
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from zoro import platform
from zoro.shell.events import clean, plain
from zoro.shell.palette import SCHEMES, own, scheme
from zoro.task.permission import Mode

if TYPE_CHECKING:
    from zoro.desktop.hand import Hand

COMMAND_LIMIT = 2000
LINE_LIMIT = 16 * 1024
OPENING_S = 2.0
_SHOWN = "surface surface-2 surface-3 line text accent accent-text".split()
# What the child needs to reach this desktop, and nothing else: no key, no token.
_PASSED = (
    "HOME PATH LANG LC_ALL XDG_RUNTIME_DIR WAYLAND_DISPLAY DISPLAY XAUTHORITY XDG_CURRENT_DESKTOP "
    "XDG_SESSION_TYPE XDG_DATA_DIRS XDG_CONFIG_HOME XDG_CACHE_HOME DBUS_SESSION_BUS_ADDRESS "
    "HYPRLAND_INSTANCE_SIGNATURE SWAYSOCK GTK_THEME GDK_SCALE GSETTINGS_SCHEMA_DIR "
    "GI_TYPELIB_PATH LD_LIBRARY_PATH FONTCONFIG_FILE FONTCONFIG_PATH GSK_RENDERER"
).split()


class Child(Protocol):
    def send(self, line: str) -> None: ...
    def close(self) -> None: ...


class PetPanel:
    """Lives on the loop thread, except `takes_talk`, which any thread may ask."""

    def __init__(self, core: Any) -> None:
        self._core = core
        self.start: Callable[[Callable[[dict[str, Any]], None]], Child] | None = None
        self.place_file: Path | None = None
        self.window_hidden: Callable[[], bool] = lambda: True
        self._child: Child | None = None
        self._sent = ""
        self._hand: Hand | None = None
        self._listening = False  # What is heard next was said to the widget.
        self._asked_at = 0.0  # The microphone opens a moment after the click.
        self._mine = 0  # The last sentence that was said to the widget.
        self._final: dict[str, Any] | None = None
        self._finals = -1
        self._seen_result: Any = None
        self._moment = 0  # Counts the short happy or sad moments after a task.
        self._after = ""
        self._refused = ""  # Why a request from here did not start.
        self._broken = False

    # The window's settings.

    def view(self) -> dict[str, Any]:
        return {
            "available": self.start is not None and not self._broken,
            "on": self._child is not None,
            "talking": self._listening,
        }

    def settle(self) -> None:
        """Starts or ends the widget as the setting says. On the loop."""
        want = self._core.companion.widget == "on" and self.start is not None and not self._broken
        if want and self._child is None:
            loop = asyncio.get_running_loop()

            def heard(message: dict[str, Any]) -> None:
                if not loop.is_closed():
                    loop.call_soon_threadsafe(self.said, message)

            assert self.start is not None
            try:
                self._child = self.start(heard)
            except OSError:
                self._broken = True
            self._sent = ""
        elif not want and self._child is not None:
            child, self._child = self._child, None
            self._listening = False
            child.close()

    def close(self) -> None:
        child, self._child = self._child, None
        if child is not None:
            child.close()

    def takes_talk(self) -> bool:
        """The talk key belongs to the widget while Zoro's window is hidden."""
        if self._child is None:
            return False
        if not self._listening and self.window_hidden():
            self._listen()
        return self._listening

    def _listen(self) -> None:
        self._asked_at, self._listening = time.monotonic(), True

    # From the widget. Everything is checked: it is another process.

    def said(self, message: dict[str, Any]) -> None:
        what, core = message.get("do"), self._core
        if what == "ended":
            self._ended()
        elif self._child is None:
            return
        elif what == "ready" and message.get("layer") is not True:
            child, self._child = self._child, None  # GNOME: nothing may stay above the windows.
            child.close()
            self._broken = True
            core._refuse("This desktop lets no program stay above its windows")
            core._publish()
        elif what in ("ready", "here"):
            self._sent = ""
            core._spawn(self._look_around())
        elif what == "talk":
            self._listen()
            core.talk()
        elif what == "hush":
            self._listening = False
            core.hush()
        elif what == "go":
            text, away = message.get("text"), message.get("away")
            if isinstance(text, str) and 1 <= len(text) <= COMMAND_LIMIT and type(away) is bool:
                self._go(text, away)
        elif what == "stop":
            core.cancel()
        elif what == "open":
            core.open_window()
        elif what == "off":
            core.settings({"widget": "off"})
        elif what == "moved":
            self._moved(message.get("right"), message.get("bottom"))

    def _ended(self) -> None:
        if self._child is not None:
            self._child, self._listening = None, False
            self._broken = True  # Once: a widget that cannot live here does not flicker.
            self._core._log.add("widget", "The widget ended; switch it on again in Settings")
            self._core._publish()

    def revive(self) -> None:
        self._broken = False

    def _go(self, text: str, away: bool) -> None:
        hand = self._hand
        mode = Mode.AWAY if away and hand is not None and hand.alone else Mode.ASK
        self._final = None
        core = self._core
        core._toast = None
        core.submit(text, mode, hand=hand)
        if core._task is None and core._toast:  # Refused: say why here, the window may be hidden.
            self._after, self._refused = "error", str(core._toast["text"])
            self._later()
        self.push()

    async def _look_around(self) -> None:
        session = self._core._session
        desktop = session.desktop if session is not None else None
        if self._core._task is None:  # While a task runs the window it works in stays named.
            self._hand = None
            if desktop is not None:
                try:
                    self._hand = await desktop.front()
                except Exception:  # Another desktop, or none: it works without a window.
                    self._hand = None
        self.push()

    # Where it stands.

    def _place(self) -> list[int]:
        try:
            assert self.place_file is not None
            right, bottom = json.loads(self.place_file.read_text(encoding="utf-8"))
            return [int(right), int(bottom)]
        except (AssertionError, OSError, ValueError, TypeError):
            return [28, 28]

    def _moved(self, right: Any, bottom: Any) -> None:
        good = all(type(n) is int and 0 <= n <= 6000 for n in (right, bottom))
        if good and self.place_file is not None:
            try:
                self.place_file.write_text(json.dumps([right, bottom]), encoding="utf-8")
            except OSError:
                return

    # To the widget.

    def push(self) -> None:
        """After every change of the core's view; only a difference is sent."""
        if self._child is None:
            return
        line = json.dumps(self._state())
        if line != self._sent:
            self._sent = line
            self._child.send(line)

    def _state(self) -> dict[str, Any]:
        core = self._core
        voice = core._voice.view() if core._voice is not None else None
        state, line = self._doing(voice)
        info = core._run_info
        left = info.permission.left_s() if info is not None else None
        toast = core._toast["text"] if core._toast else ""
        return {
            "state": state,
            "line": line,
            "quiet": not self.window_hidden(),  # The window says it all; nothing may cover it.
            "level": round(voice["level"], 2) if voice else 0,
            "words": voice["partial"] if voice and self._listening else "",
            "final": self._final,
            "voice": bool(voice and voice["available"] and not voice["muted"]),
            "key": core.hotkeys.get("voice_key", ""),
            "window": None
            if self._hand is None
            else {"title": self._hand.title, "app": self._hand.process, "alone": self._hand.alone},
            "note": f"Up to {max(1, round(left / 60))} more minutes on my own" if left else toast,
            "look": self._look(),
            "at": self._place(),
        }

    def _doing(self, voice: dict[str, Any] | None) -> tuple[str, str]:
        core = self._core
        if core._pending is not None:
            return "waiting", "I need your answer."
        if voice is not None and voice["mic"] == "listening":
            return "listening", "I'm listening"
        if voice is not None and voice["decoding"]:
            return "thinking", "Getting that down"
        if core._take_over != "none":
            return "idle", "You have control"
        if core._task is not None:
            steps = list(core._steps)
            words = clean(steps[-1]["text"])[:120] if steps else "Working on it"
            return ("thinking" if core._phase == "thinking" else "working"), words
        if core._result is not None and core._result is not self._seen_result:
            self._seen_result = core._result
            good = core._result.get("status") == "completed"
            self._after, self._refused = "done" if good else "error", ""
            self._later()
        if self._after:
            if self._refused:
                return self._after, clean(self._refused)[:200]
            result = core._result or {}
            text = plain(str(result.get("text") or result.get("line") or ""))
            text = text.removeprefix("failed: ")
            return self._after, text[:160] + ("…" if len(text) > 160 else "")
        return "idle", ""

    def _later(self) -> None:
        self._moment += 1
        asyncio.get_running_loop().call_later(9, self._calm, self._moment)

    def _calm(self, moment: int) -> None:
        if moment == self._moment:
            self._after = self._refused = ""
            self.push()

    def hear(self) -> None:
        """Called with every voice change: a final transcript goes to where it was asked for."""
        if self._child is None:
            self._finals = -1
            return
        voice = self._core._voice.view() if self._core._voice is not None else None
        final = voice["final"] if voice else None
        number = final["id"] if final else 0
        if number != self._finals:
            if self._finals >= 0 and final is not None and self._listening:
                self._final = {k: final[k] for k in ("id", "text", "confident")}
                self._mine = number
            self._finals = number
            self._listening = False
        elif voice is not None and voice["mic"] != "listening" and not voice["decoding"]:
            if time.monotonic() - self._asked_at > OPENING_S:
                self._listening = False

    def owns(self, number: int) -> bool:
        return number == self._mine

    def _look(self) -> dict[str, str]:
        core = self._core
        companion = core.companion
        dark = companion.theme != "light"
        computed = core.looks.view(companion)["colours"]
        if computed is not None:
            colours = computed["dark" if dark else "light"]
        elif companion.palette in SCHEMES:
            colours = scheme(companion.palette, dark)
        else:
            colours = own(companion.own_base, companion.own_accent, dark)
        named = {key: colours[key] for key in _SHOWN}
        return {
            **{key.replace("surface-", "surface"): value for key, value in named.items()},
            "text2": colours["text-2"],
            "ink": colours["accent-ink"],
            "soft": colours["accent-soft"],
        }


class PetProcess:
    """The child and its two pipes. Reading happens on its own thread; writing never blocks long,
    because the child reads all the time and lines are short."""

    def __init__(self, heard: Callable[[dict[str, Any]], None]) -> None:
        env = {name: os.environ[name] for name in _PASSED if name in os.environ}
        env["LD_PRELOAD"] = "libgtk4-layer-shell.so.0"  # It has to load before libwayland.
        if not _loads(env["LD_PRELOAD"]):
            del env["LD_PRELOAD"]
        if os.environ.get("SWAYSOCK"):
            env["ZORO_KEYBOARD"] = "firm"
        self._process = subprocess.Popen(
            [sys.executable, "-I", "-m", "zoro.shell.pet"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=env,
            encoding="utf-8",
        )
        self._heard = heard
        threading.Thread(target=self._read, name="zoro-pet", daemon=True).start()

    def _read(self) -> None:
        assert self._process.stdout is not None
        while line := self._process.stdout.readline(LINE_LIMIT):
            try:
                message = json.loads(line)
            except ValueError:
                break
            if isinstance(message, dict) and message.get("do") != "ended":
                self._heard(message)
        self._heard({"do": "ended"})

    def send(self, line: str) -> None:
        try:
            assert self._process.stdin is not None
            self._process.stdin.write(line + "\n")
            self._process.stdin.flush()
        except (OSError, ValueError):
            pass  # `_read` sees the end and tells the core.

    def close(self) -> None:
        try:
            assert self._process.stdin is not None
            self._process.stdin.close()
        except OSError:
            pass
        try:
            self._process.wait(1.0)
        except subprocess.TimeoutExpired:
            self._process.kill()
            self._process.wait(2.0)


def _loads(library: str) -> bool:
    import ctypes

    try:
        ctypes.CDLL(library)
    except OSError:
        return False
    return True


def possible() -> bool:
    """GTK 4 and its layer shell are here. Windows has no widget yet."""
    if platform.current() is not platform.System.LINUX:
        return False
    try:
        import gi

        # Only looked at, never required: this process has GTK 3 for the window, and one process
        # can have only one of them. The widget is its own process.
        found = gi.Repository.get_default().enumerate_versions
        return "4.0" in found("Gtk") and "1.0" in found("Gtk4LayerShell")
    except (ImportError, AttributeError):
        return False
