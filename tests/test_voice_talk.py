"""Phase 4 M2: the push-to-talk hotkey, the capped capture and the microphone state (D30, D32)."""

import ctypes
import os
import threading
import time

import pytest
from voice_fakes import FakeMic, VoiceHarness

from zoro.shell import app
from zoro.shell.hotkey import WM_HOTKEY, HotkeyTaken, HotkeyThread
from zoro.voice.audio import BYTES_PER_SECOND, Capture

WINDOWS = pytest.mark.skipif(os.name != "nt", reason="Win32 RegisterHotKey")
RARE, TALK = "ctrl+alt+shift+f24", "ctrl+alt+shift+f23"


def test_talk_hotkey_options_defaults_and_flags(monkeypatch):
    monkeypatch.setenv("ZORO_MODEL", "m")
    args = app.parse_args([])
    assert args.talk_hotkey == "ctrl+alt+v"
    assert (args.no_voice, args.no_speech, args.wake) == (False, False, False)
    args = app.parse_args(["--talk-hotkey", "ctrl+shift+f9", "--no-speech", "--wake"])
    assert (args.talk_hotkey, args.no_speech, args.wake) == ("ctrl+shift+f9", True, True)
    assert app.parse_args(["--no-voice"]).no_voice


@pytest.mark.parametrize(
    "argv",
    [
        ["--talk-hotkey", "ctrl+alt+banana"],
        ["--hotkey", "ctrl+alt+z", "--talk-hotkey", "Ctrl+Alt+Z"],
        ["--no-voice", "--wake"],
    ],
)
def test_bad_talk_options_are_rejected_before_anything_starts(monkeypatch, capsys, argv):
    monkeypatch.setenv("ZORO_MODEL", "m")
    with pytest.raises(SystemExit) as exited:
        app.parse_args(argv)
    assert exited.value.code == 2


def test_capture_keeps_at_most_30_seconds_and_marks_the_cut():
    capture = Capture(cap_s=30.0)
    second = b"\x01\x00" * (BYTES_PER_SECOND // 2)
    for _ in range(30):
        assert capture.add(second)
    assert not capture.cut
    assert not capture.add(b"\x02\x00" * 10)
    assert capture.cut and capture.seconds == 30.0
    assert len(capture.pcm()) == 30 * BYTES_PER_SECOND


def test_capture_cuts_a_chunk_that_crosses_the_cap():
    capture = Capture(cap_s=1.0)
    assert not capture.add(b"\x00\x00" * 20_000)
    assert capture.cut and len(capture.pcm()) == BYTES_PER_SECOND


def run_hotkey(key_down, *, holds=0):
    """A talk hotkey whose key reads as held for `holds` polls."""
    events, released = [], threading.Event()
    hotkey = HotkeyThread(
        RARE,
        on_hotkey=lambda: None,
        talk=TALK,
        on_talk_press=lambda: events.append(("press", time.perf_counter())),
        on_talk_release=lambda: (events.append(("release", time.perf_counter())), released.set()),
        key_down=key_down,
    )
    return hotkey, events, released


@WINDOWS
def test_talk_hotkey_reports_press_then_release_polling_every_20_ms_only_while_held():
    polls = []

    def key_down(vk):
        polls.append(time.perf_counter())
        return len(polls) <= 5  # Held for five polls, then released.

    hotkey, events, released = run_hotkey(key_down)
    hotkey.start()
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        assert user32.PostThreadMessageW(hotkey.thread_id, WM_HOTKEY, 2, 0)
        assert released.wait(2)
        assert user32.PostThreadMessageW(hotkey.thread_id, WM_HOTKEY, 2, 0)
        for _ in range(100):
            if len(events) == 4:
                break
            time.sleep(0.01)
        settled = len(polls)
        time.sleep(0.2)
        assert len(polls) == settled  # No polling once released.
    finally:
        hotkey.stop()
    assert [kind for kind, _ in events] == ["press", "release", "press", "release"]
    gaps = [b - a for a, b in zip(polls, polls[1:6], strict=False)]
    assert all(0.010 <= gap <= 0.1 for gap in gaps), gaps
    assert not hotkey.alive


@WINDOWS
def test_a_second_press_while_held_is_ignored():
    held = threading.Event()
    held.set()
    hotkey, events, released = run_hotkey(lambda vk: held.is_set())
    hotkey.start()
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        for _ in range(3):
            assert user32.PostThreadMessageW(hotkey.thread_id, WM_HOTKEY, 2, 0)
        time.sleep(0.1)
        held.clear()
        assert released.wait(2)
    finally:
        hotkey.stop()
    assert [kind for kind, _ in events] == ["press", "release"]


@WINDOWS
def test_a_taken_talk_hotkey_fails_clearly_and_releases_the_main_hotkey():
    first = HotkeyThread(TALK, on_hotkey=lambda: None)
    first.start()
    try:
        hotkey, _, _ = run_hotkey(lambda vk: False)
        with pytest.raises(HotkeyTaken) as taken:
            hotkey.start()
        assert str(taken.value) == (
            "Talk hotkey Ctrl+Alt+Shift+F23 is taken by another program; "
            "choose one with --talk-hotkey or start with --no-voice"
        )
        again = HotkeyThread(RARE, on_hotkey=lambda: None)
        again.start()  # The main hotkey was unregistered when the talk one failed.
        again.stop()
    finally:
        first.stop()


# The controller with a fake microphone (D30 key handling, D32 state).


def test_press_opens_the_microphone_and_release_closes_it_with_state_shown():
    h = VoiceHarness()
    assert h.view()["mic"] == "off"
    h.voice.press()
    assert h.mic.is_open and h.view()["mic"] == "listening"
    assert h.ui.calls[-1] == "show"  # The window shows the microphone state.
    h.mic.speak(seconds=1.0)
    h.voice.release()
    assert not h.mic.is_open and h.view()["mic"] == "off"
    assert "listening" in h.kinds() and h.captured_seconds() == pytest.approx(1.0)


def test_press_while_muted_is_refused_and_never_opens_the_microphone():
    h = VoiceHarness()
    h.voice.set_muted(True)
    h.settle()
    assert h.view()["mic"] == "muted"
    h.voice.press()
    h.voice.release()
    assert h.mic.opened == 0 and h.view()["mic"] == "muted"
    assert "Microphone is muted" in h.texts() and h.ui.calls == ["show"]


def test_press_while_voice_is_unavailable_says_why():
    h = VoiceHarness(available=False)
    h.voice.press()
    assert h.mic.opened == 0
    assert "zoro-voice-setup" in h.texts()


def test_capture_is_cut_at_30_seconds_and_the_microphone_closes_itself():
    h = VoiceHarness()
    h.voice.press()
    h.mic.speak(seconds=31.0)
    h.settle()
    assert not h.mic.is_open and h.view()["mic"] == "off"
    assert "cut at 30 s" in h.texts()
    h.voice.release()  # The late release changes nothing.
    assert h.mic.opened == 1 and h.captured_seconds() == pytest.approx(30.0)


def test_shutdown_closes_an_open_microphone():
    h = VoiceHarness()
    h.voice.press()
    h.voice.close()
    assert not h.mic.is_open and h.view()["mic"] == "off"


def test_fake_mic_is_a_device_double():
    mic = FakeMic()
    chunks = []
    mic.open(lambda chunk: chunks.append(chunk) or True)
    mic.speak(seconds=0.16)
    mic.close()
    assert sum(map(len, chunks)) == int(0.16 * BYTES_PER_SECOND)
