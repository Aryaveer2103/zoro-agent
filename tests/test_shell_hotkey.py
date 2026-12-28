"""Phase 3 M4: the global hotkey (D17) and the shutdown order that releases it."""

import ctypes
import json
import os
import threading
from contextlib import asynccontextmanager

import pytest
from test_shell_core import Blocking, FakeBrowser, FakeUi

from zoro.agent.runtime import RuntimeConfig
from zoro.session import Session
from zoro.shell import app
from zoro.shell.core import ShellCore
from zoro.shell.events import EventLog
from zoro.shell.hotkey import (
    MOD_ALT,
    MOD_CONTROL,
    MOD_SHIFT,
    HotkeyTaken,
    HotkeyThread,
    parse,
)
from zoro.tools.registry import ToolRegistry

WINDOWS = pytest.mark.skipif(os.name != "nt", reason="Win32 RegisterHotKey")
RARE = "ctrl+alt+shift+f24"


def test_parse_accepts_the_default_and_rejects_unknown_keys():
    assert parse("ctrl+alt+space") == (MOD_CONTROL | MOD_ALT, 0x20)
    assert parse("Ctrl+Alt+Shift+F24") == (MOD_CONTROL | MOD_ALT | MOD_SHIFT, 0x87)
    assert parse("win+z") == (0x8, ord("Z"))
    for bad in ("ctrl+alt+spacebar", "ctrl+", "space", "ctrl+alt", "ctrl+ctrl+a", "ctrl+a+b", ""):
        with pytest.raises(ValueError):
            parse(bad)


def test_shell_rejects_an_unknown_hotkey_before_anything_starts(monkeypatch, capsys):
    monkeypatch.setenv("ZORO_MODEL", "m")
    with pytest.raises(SystemExit) as exited:
        app.parse_args(["--hotkey", "ctrl+alt+banana"])
    assert exited.value.code == 2
    assert "banana" in capsys.readouterr().err


@WINDOWS
def test_register_receive_posted_hotkey_and_command_then_unregister_and_exit():
    pressed, commands = threading.Event(), []

    def command(value):
        if value == 0:
            raise RuntimeError("handler failure")
        commands.append(value)

    hotkey = HotkeyThread(RARE, on_hotkey=pressed.set, on_command=command)
    hotkey.start()
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        assert user32.PostThreadMessageW(hotkey.thread_id, 0x0312, 1, 0)  # WM_HOTKEY
        assert pressed.wait(2)
        assert hotkey.post(7)
        assert hotkey.post(0)  # A handler that raises must not stop the thread.
        assert hotkey.post(8)
    finally:
        hotkey.stop()
    assert not hotkey.alive and commands == [7, 8]
    again = HotkeyThread(RARE, on_hotkey=lambda: None)
    again.start()  # The combination was released by the stopped thread.
    again.stop()


@WINDOWS
def test_the_pause_key_exists_only_while_asked_for_and_can_only_pause():
    """Phase 7 (D102): observation's pause key is registered on request and released on request."""
    paused, other = threading.Event(), threading.Event()
    pause_combo, busy_combo = "ctrl+alt+shift+f23", "ctrl+alt+shift+f22"
    hotkey = HotkeyThread(RARE, on_hotkey=other.set, on_command=lambda value: other.set())
    hotkey.start()
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        wm_hotkey = 0x0312
        # Not asked for: a pause message does nothing.
        user32.PostThreadMessageW(hotkey.thread_id, wm_hotkey, 3, 0)
        assert not paused.wait(0.2)
        assert hotkey.set_pause(pause_combo, paused.set) is True
        user32.PostThreadMessageW(hotkey.thread_id, wm_hotkey, 3, 0)
        assert paused.wait(2)
        assert not other.is_set()  # it reached only the pause handler
        assert hotkey.set_pause(None) is True  # released
        paused.clear()
        user32.PostThreadMessageW(hotkey.thread_id, wm_hotkey, 3, 0)
        assert not paused.wait(0.2)
        # A combination another program holds is reported, not hidden.
        modifiers, key = parse(busy_combo)
        assert user32.RegisterHotKey(None, 0x7F01, modifiers, key)
        try:
            assert hotkey.set_pause(busy_combo, paused.set) is False
        finally:
            user32.UnregisterHotKey(None, 0x7F01)
        with pytest.raises(ValueError):
            hotkey.set_pause("not a hotkey", paused.set)
    finally:
        hotkey.stop()
    assert hotkey.set_pause(pause_combo, paused.set) is False  # the thread is gone


@WINDOWS
def test_a_taken_combination_fails_clearly():
    first = HotkeyThread(RARE, on_hotkey=lambda: None)
    first.start()
    try:
        with pytest.raises(HotkeyTaken) as taken:
            HotkeyThread(RARE, on_hotkey=lambda: None).start()
        assert str(taken.value) == (
            "Hotkey Ctrl+Alt+Shift+F24 is taken by another program; choose one with --hotkey"
        )
    finally:
        first.stop()


@WINDOWS
def test_shell_exits_1_naming_the_taken_hotkey_before_the_browser_opens(monkeypatch, capsys):
    opened = []
    first = HotkeyThread(RARE, on_hotkey=lambda: None)
    first.start()
    try:
        with pytest.raises(SystemExit) as exited:
            app.start_hotkey(RARE, on_hotkey=lambda: None, on_command=opened.append)
        assert exited.value.code == 1
        assert "Ctrl+Alt+Shift+F24 is taken" in capsys.readouterr().err
        assert opened == []
    finally:
        first.stop()


@WINDOWS
def test_quit_during_a_run_releases_all_handles_and_the_hotkey(tmp_path):
    model = Blocking()
    browser = FakeBrowser()
    exited = []
    session = Session(RuntimeConfig(), tmp_path, model, ToolRegistry(), browser)

    @asynccontextmanager
    async def opener():
        try:
            yield session
        finally:
            browser.open = False
            exited.append(True)

    class Ui(FakeUi):
        def close(self):
            self.calls.append("close")

    ui = Ui()
    log = EventLog(on_append=ui.wake)
    core = ShellCore(log, ui)
    hotkey = HotkeyThread(RARE, on_hotkey=lambda: None)
    hotkey.start()
    shell = app.Shell(core, opener, ui, hotkey)
    shell.start_worker()
    for _ in range(500):
        if log.read(0)["view"].get("ready"):
            break
        threading.Event().wait(0.01)
    assert shell.call(core.submit, "wait")
    for _ in range(200):
        if model.calls:
            break
        threading.Event().wait(0.01)
    assert model.calls == 1
    shell.call(core.quit)
    shell.close()
    assert exited == [True] and not browser.open and ui.calls[-1] == "close"
    assert not hotkey.alive and not shell.worker_alive
    saved = json.loads(next(tmp_path.glob("*/state.json")).read_text("utf-8"))
    assert saved["status"] == "cancelled"
    again = HotkeyThread(RARE, on_hotkey=lambda: None)
    again.start()
    again.stop()
