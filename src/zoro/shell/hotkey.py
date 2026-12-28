"""Global hotkey through Win32 RegisterHotKey (D17). No low-level keyboard hook.

One dedicated thread registers the hotkey, waits in GetMessageW and unregisters it. The same
thread also runs window commands posted to it, so no call on the asyncio loop ever waits for
the GUI.

The optional push-to-talk hotkey (D30) is registered on the same thread. RegisterHotKey reports
its press; while it is held, a 20 ms thread timer polls GetAsyncKeyState for its key and reports
the release. No timer runs while it is not held.

Phase 7 (D102) adds a pause key for observation mode: it is registered only while watching is
on (`set_pause`), on this same thread, and it can only pause. It is never registered otherwise.
"""

import ctypes
import logging
import threading
from collections.abc import Callable
from ctypes import wintypes
from typing import Any

from zoro import platform
from zoro.platform import Feature

MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_WIN, MOD_NOREPEAT = 0x1, 0x2, 0x4, 0x8, 0x4000
WM_QUIT, WM_TIMER, WM_HOTKEY, WM_APP = 0x0012, 0x0113, 0x0312, 0x8000
_PM_NOREMOVE = 0
_HOTKEY_ID, _TALK_ID, _PAUSE_ID = 1, 2, 3
_PAUSE_SET = 0x7001  # A private WM_APP code; never passed to on_command.
POLL_MS = 20
_START_TIMEOUT_S = 5.0

_MODIFIERS = {"ctrl": MOD_CONTROL, "alt": MOD_ALT, "shift": MOD_SHIFT, "win": MOD_WIN}
_KEYS = {
    "space": 0x20,
    "tab": 0x09,
    "enter": 0x0D,
    "backspace": 0x08,
    "insert": 0x2D,
    "delete": 0x2E,
    "home": 0x24,
    "end": 0x23,
    "pageup": 0x21,
    "pagedown": 0x22,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
    "pause": 0x13,
    **{chr(c): ord(chr(c).upper()) for c in range(ord("a"), ord("z") + 1)},
    **{str(d): 0x30 + d for d in range(10)},
    **{f"f{n}": 0x6F + n for n in range(1, 25)},
}
_logger = logging.getLogger("zoro.shell")


def parse(combo: str) -> tuple[int, int]:
    """("ctrl+alt+space" form) -> (modifiers, virtual key). At least one modifier, one key."""
    parts = combo.strip().casefold().split("+")
    modifiers, keys = 0, []
    for part in parts:
        if part in _MODIFIERS:
            if modifiers & _MODIFIERS[part]:
                raise ValueError(f"Hotkey repeats {part!r}")
            modifiers |= _MODIFIERS[part]
        elif part in _KEYS:
            keys.append(_KEYS[part])
        else:
            raise ValueError(f"Unknown hotkey key {part!r}")
    if not modifiers or len(keys) != 1:
        raise ValueError("A hotkey needs at least one of ctrl, alt, shift, win and one key")
    return modifiers, keys[0]


def label(combo: str) -> str:
    return "+".join(part.capitalize() for part in combo.strip().split("+"))


class HotkeyTaken(RuntimeError):
    pass


def _user32() -> Any:
    platform.require(Feature.HOTKEY)  # D127: before user32 loads.
    api = ctypes.WinDLL("user32", use_last_error=True)
    api.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
    api.RegisterHotKey.restype = wintypes.BOOL
    api.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
    api.UnregisterHotKey.restype = wintypes.BOOL
    api.GetMessageW.argtypes = [
        ctypes.POINTER(wintypes.MSG),
        wintypes.HWND,
        wintypes.UINT,
        wintypes.UINT,
    ]
    api.GetMessageW.restype = wintypes.BOOL
    api.PeekMessageW.argtypes = [
        ctypes.POINTER(wintypes.MSG),
        wintypes.HWND,
        wintypes.UINT,
        wintypes.UINT,
        wintypes.UINT,
    ]
    api.PeekMessageW.restype = wintypes.BOOL
    api.PostThreadMessageW.argtypes = [
        wintypes.DWORD,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
    ]
    api.PostThreadMessageW.restype = wintypes.BOOL
    api.SetTimer.argtypes = [wintypes.HWND, ctypes.c_size_t, wintypes.UINT, wintypes.LPVOID]
    api.SetTimer.restype = ctypes.c_size_t
    api.KillTimer.argtypes = [wintypes.HWND, ctypes.c_size_t]
    api.KillTimer.restype = wintypes.BOOL
    api.GetAsyncKeyState.argtypes = [ctypes.c_int]
    api.GetAsyncKeyState.restype = ctypes.c_short
    return api


def available(combo: str) -> bool:
    """U.2: True if no other program holds this combination right now (register, release).

    RegisterHotKey with no window belongs to the calling thread, so this runs on a worker
    thread and never touches the shell's own hotkey thread. A combination Zoro itself holds
    reports False."""
    modifiers, key = parse(combo)
    api = _user32()
    probe = 0x7FFE  # A private ID; never one of the shell's own.
    if not api.RegisterHotKey(None, probe, modifiers | MOD_NOREPEAT, key):
        return False
    api.UnregisterHotKey(None, probe)
    return True


def key_down(vk: int) -> bool:
    return bool(_user32().GetAsyncKeyState(vk) & 0x8000)


class HotkeyThread:
    def __init__(
        self,
        combo: str,
        *,
        on_hotkey: Callable[[], None],
        on_command: Callable[[int], None] | None = None,
        talk: str | None = None,
        on_talk_press: Callable[[], None] | None = None,
        on_talk_release: Callable[[], None] | None = None,
        key_down: Callable[[int], bool] = key_down,
    ):
        self.combo = combo
        self._modifiers, self._key = parse(combo)
        self._on_hotkey = on_hotkey
        self._on_command = on_command
        self.talk = talk
        self._talk = parse(talk) if talk is not None else None
        if self._talk == (self._modifiers, self._key):
            raise ValueError("The talk hotkey must differ from the hotkey")
        self._on_talk_press = on_talk_press
        self._on_talk_release = on_talk_release
        self._key_down = key_down
        self._timer = 0  # Non-zero only while the talk key is held.
        self._pause_request: tuple[str | None, Callable[[], None] | None] = (None, None)
        self._pause_on: Callable[[], None] | None = None
        self._pause_ok = False
        self._pause_done = threading.Event()
        self._pause_lock = threading.Lock()
        self._ready = threading.Event()
        self._error: int | None = None
        self._failed = ""
        self.thread_id = 0
        self._thread = threading.Thread(target=self._run, name="zoro-hotkey", daemon=True)

    @property
    def alive(self) -> bool:
        return self._thread.is_alive()

    def start(self) -> None:
        """Start the thread; raise HotkeyTaken if the combination cannot be registered."""
        self._thread.start()
        if not self._ready.wait(_START_TIMEOUT_S):
            raise HotkeyTaken(f"Hotkey {label(self.combo)} did not register in time")
        if self._error is not None:
            self._thread.join(_START_TIMEOUT_S)
            if self._failed == "talk" and self.talk is not None:
                raise HotkeyTaken(
                    f"Talk hotkey {label(self.talk)} is taken by another program; "
                    "choose one with --talk-hotkey or start with --no-voice"
                )
            raise HotkeyTaken(
                f"Hotkey {label(self.combo)} is taken by another program; choose one with --hotkey"
            )

    def post(self, command: int) -> bool:
        """Run on_command(command) on the hotkey thread. Returns at once."""
        if not self.thread_id or not self.alive:
            return False
        return bool(_user32().PostThreadMessageW(self.thread_id, WM_APP, command, 0))

    def set_pause(
        self, combo: str | None, on_pause: Callable[[], None] | None = None, timeout: float = 2.0
    ) -> bool:
        """Register (or, with None, release) the observation pause key on the hotkey thread.
        Blocks up to `timeout` for the thread's answer, so call it from a worker thread. False if
        the combination is taken by another program, or the thread is gone."""
        if combo is not None:
            parse(combo)
        with self._pause_lock:
            if not self.thread_id or not self.alive:
                return False
            self._pause_request = (combo, on_pause)
            self._pause_done.clear()
            if not _user32().PostThreadMessageW(self.thread_id, WM_APP, _PAUSE_SET, 0):
                return False
            return self._pause_done.wait(timeout) and self._pause_ok

    def stop(self, timeout: float = _START_TIMEOUT_S) -> None:
        if self.thread_id and self.alive:
            _user32().PostThreadMessageW(self.thread_id, WM_QUIT, 0, 0)
        if self._thread.ident is not None:
            self._thread.join(timeout)

    def _run(self) -> None:
        api = _user32()
        message = wintypes.MSG()
        # Create this thread's message queue before anyone may post to it.
        api.PeekMessageW(ctypes.byref(message), None, WM_APP, WM_APP, _PM_NOREMOVE)
        self.thread_id = threading.get_native_id()
        registered = api.RegisterHotKey(None, _HOTKEY_ID, self._modifiers | MOD_NOREPEAT, self._key)
        if not registered:
            self._error, self._failed = ctypes.get_last_error(), "main"
            self._ready.set()
            return
        if self._talk is not None:
            modifiers, key = self._talk
            if not api.RegisterHotKey(None, _TALK_ID, modifiers | MOD_NOREPEAT, key):
                self._error, self._failed = ctypes.get_last_error(), "talk"
                api.UnregisterHotKey(None, _HOTKEY_ID)
                self._ready.set()
                return
        self._ready.set()
        try:
            while api.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
                try:
                    self._dispatch(api, message)
                except Exception:
                    _logger.exception("Hotkey thread handler failed")
        finally:
            if self._timer:
                api.KillTimer(None, self._timer)
                self._timer = 0
            if self._talk is not None:
                api.UnregisterHotKey(None, _TALK_ID)
            if self._pause_on is not None:
                api.UnregisterHotKey(None, _PAUSE_ID)
            api.UnregisterHotKey(None, _HOTKEY_ID)

    def _dispatch(self, api: Any, message: wintypes.MSG) -> None:
        kind = message.message
        if kind == WM_HOTKEY and message.wParam == _HOTKEY_ID:
            self._on_hotkey()
        elif kind == WM_HOTKEY and message.wParam == _TALK_ID and self._talk is not None:
            if self._timer:
                return  # Already held: MOD_NOREPEAT, but a posted duplicate changes nothing.
            self._timer = api.SetTimer(None, 0, POLL_MS, None)
            if self._on_talk_press is not None:
                self._on_talk_press()
        elif kind == WM_TIMER and self._timer and message.wParam == self._timer:
            assert self._talk is not None
            if self._key_down(self._talk[1]):
                return
            api.KillTimer(None, self._timer)
            self._timer = 0
            if self._on_talk_release is not None:
                self._on_talk_release()
        elif kind == WM_HOTKEY and message.wParam == _PAUSE_ID and self._pause_on is not None:
            self._pause_on()
        elif kind == WM_APP and message.wParam == _PAUSE_SET:
            self._apply_pause(api)
        elif kind == WM_APP and self._on_command is not None:
            self._on_command(message.wParam)

    def _apply_pause(self, api: Any) -> None:
        combo, callback = self._pause_request
        if self._pause_on is not None:
            api.UnregisterHotKey(None, _PAUSE_ID)
            self._pause_on = None
        self._pause_ok = True
        if combo is not None and callback is not None:
            modifiers, key = parse(combo)
            if api.RegisterHotKey(None, _PAUSE_ID, modifiers | MOD_NOREPEAT, key):
                self._pause_on = callback
            else:
                self._pause_ok = False
        self._pause_done.set()
