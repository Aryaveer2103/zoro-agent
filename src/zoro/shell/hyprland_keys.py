"""Zoro's keys on Hyprland (D226). Wayland lets no program take a global key, but Hyprland takes new
ones while it runs. So the shell adds its keys when it starts and takes them away when it quits.

No file of the person is read or changed. A key that already does something is never taken: then the
next choice is tried, or that key stays unset and the window says how to bind one. Each key runs
one of the four fixed words of the control socket (unix_instance), which can approve nothing."""

import contextlib
import logging
import shlex
import socket
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from zoro.desktop.backend import DesktopError
from zoro.desktop.compositor import Hyprland, detect
from zoro.shell import unix_instance
from zoro.shell.hotkey import label, parse

NOTE = "Zoro: "  # Starts the description of each key, by which Zoro knows its own.
TOGGLE, QUICK, TALK, STOP = "ctrl+alt+z", "ctrl+alt+space", "ctrl+alt+v", "ctrl+alt+backspace"
_WORDS = {"voice": "talk", "toggle": "window", "quick": "small bar", "stop": "stop everything"}
_MODIFIERS = {"ctrl": ("CTRL", 4), "alt": ("ALT", 8), "shift": ("SHIFT", 1), "win": ("SUPER", 64)}
_NAMES = {"space": "space", "backspace": "BackSpace", "enter": "Return", "pageup": "Prior"}
_NAMES |= {"pagedown": "Next", "pause": "Pause", "tab": "Tab"}
# The same keys by number, as some people bind them.
_CODES = {"space": 65, "backspace": 22, "v": 55, "z": 52}
_logger = logging.getLogger("zoro.shell")


def choices(word: str, wanted: str) -> tuple[str, ...]:
    """What the person chose or the default, then the same key with other modifiers."""
    key = wanted.split("+")[-1]
    return tuple(dict.fromkeys((wanted, f"win+alt+{key}", f"ctrl+alt+shift+{key}")))


def _split(combo: str) -> tuple[list[str], int, str]:
    parse(combo)  # Refuses anything but known modifiers and one known key.
    parts = combo.strip().casefold().split("+")
    held = [p for p in parts if p in _MODIFIERS]
    key = next(p for p in parts if p not in _MODIFIERS)
    return [_MODIFIERS[p][0] for p in held], sum(_MODIFIERS[p][1] for p in held), key


def taken_by(binds: Any, combo: str) -> str | None:
    """The description of what this key does already, "" when it has none, None when it is free."""
    _, mask, key = _split(combo)
    names = {key, _NAMES.get(key, key).casefold()}
    found = None
    for bind in binds:
        if not isinstance(bind, dict) or int(bind.get("modmask", 0)) != mask or bind.get("submap"):
            continue
        same = str(bind.get("key", "")).casefold() in names
        if same or bind.get("keycode") == _CODES.get(key, -1):
            said = str(bind.get("description") or "")
            if not said.startswith(NOTE):
                return said
            found = said
    return found


class HyprlandKeys:
    def __init__(self, hyprland: Hyprland, wanted: dict[str, str]):
        self._hyprland, self._wanted = hyprland, wanted
        self.labels: dict[str, str] = {}  # word -> the key, for the window.
        self._set: dict[str, str] = {}
        self._events: socket.socket | None = None
        self._lock = threading.Lock()
        self._closed = False

    def claim(self) -> dict[str, str]:
        with self._lock:
            if self._closed:
                return {}
            binds = self._hyprland.binds()
            for word, wanted in self._wanted.items():
                self._set.pop(word, None)
                for combo in choices(word, wanted):
                    there = taken_by(binds, combo)
                    if combo in self._set.values() or (there is not None and NOTE not in there):
                        continue
                    if there is not None:
                        self._unbind(combo)  # Left by a Zoro that was killed.
                    if self._bind(word, combo):
                        self._set[word] = combo
                        break
            self.labels = {w: label(c.replace("win+", "super+")) for w, c in self._set.items()}
            return self.labels

    def _bind(self, word: str, combo: str) -> bool:
        held, _, key = _split(combo)
        file = Path(unix_instance.__file__)
        command = shlex.join([sys.executable, "-I", "-S", str(file), word])
        return self._hyprland.bind(held, _NAMES.get(key, key), command, NOTE + _WORDS[word])

    def _unbind(self, combo: str) -> None:
        held, _, key = _split(combo)
        self._hyprland.unbind(held, _NAMES.get(key, key))

    def watch(self) -> None:
        """A reload of Hyprland's settings forgets the keys: set them again."""
        self._events = self._hyprland.events()
        threading.Thread(target=self._listen, name="zoro-keys", daemon=True).start()

    def _listen(self) -> None:
        kept = b""
        while self._events is not None:
            try:
                data = self._events.recv(65536)
            except OSError:
                return
            if not data:
                return
            *lines, kept = (kept + data).split(b"\n")
            kept = kept[-4096:]
            if any(line.startswith(b"configreloaded>>") for line in lines):
                with contextlib.suppress(DesktopError):
                    self.claim()

    def close(self) -> None:
        with self._lock:
            self._closed = True
            events, self._events = self._events, None
            if events is not None:
                with contextlib.suppress(OSError):
                    events.shutdown(socket.SHUT_RDWR)
                events.close()
            with contextlib.suppress(DesktopError):
                binds = self._hyprland.binds()
                for combo in self._set.values():
                    if (taken_by(binds, combo) or "").startswith(NOTE):
                        self._unbind(combo)
            self._set = {}


def start(
    wanted: dict[str, str], find: Callable[[], Any] = detect
) -> tuple[HyprlandKeys | None, dict[str, str]]:
    """The keys that Zoro could set here; nothing on another desktop."""
    keys = None
    try:
        here = find()
        if not isinstance(here, Hyprland):
            return None, {}
        keys = HyprlandKeys(here, wanted)
        labels = keys.claim()
        keys.watch()
        return keys, labels
    except (DesktopError, ValueError, OSError, TypeError) as exc:
        _logger.info("no keys on this desktop: %s", type(exc).__name__)
        if keys is not None:
            keys.close()
        return None, {}
