"""D36, D37: the voice loader thread and the engines have a lifecycle that ends at close()."""

import threading
import time
import types
from pathlib import Path

from voice_fakes import FakeMic, FakeOut, FakeStt, FakeTts, VoiceHarness

from zoro.shell import app
from zoro.shell.events import EventLog
from zoro.voice import controller as controller_module
from zoro.voice import loader
from zoro.voice.controller import VoiceController
from zoro.voice.settings import VoiceSettings


def bare(**options):
    """A controller that has not been given its engines yet, as at shell start."""
    log = EventLog()
    out = FakeOut()
    voice = VoiceController(
        mic=FakeMic(),
        out=out,
        log=log,
        changed=lambda: None,
        show=lambda: None,
        card_pending=lambda: False,
        settings=VoiceSettings(),
        **options,
    )
    return voice, out, log


def fast_joins(monkeypatch, seconds=0.2):
    monkeypatch.setattr(controller_module, "WORKER_JOIN_S", seconds)
    monkeypatch.setattr(controller_module, "LOADER_JOIN_S", seconds)


# D36: the loader thread.


def test_close_joins_the_tracked_loader_thread():
    voice, _, _ = bare()
    seen = []

    def load():  # Cancellation is the controller's closed flag.
        while not voice.closed:
            time.sleep(0.01)
        seen.append("stopped")

    thread = threading.Thread(target=load, daemon=True)
    thread.start()
    voice.track_loader(thread)
    voice.close()
    assert not thread.is_alive()
    assert seen == ["stopped"]


def test_close_is_bounded_when_the_loader_is_stuck_and_says_so(monkeypatch):
    fast_joins(monkeypatch)
    voice, _, log = bare()
    gate = threading.Event()
    thread = threading.Thread(target=gate.wait, name="zoro-voice-load", daemon=True)
    thread.start()
    voice.track_loader(thread)
    began = time.perf_counter()
    voice.close()
    assert time.perf_counter() - began < 2.0
    assert thread.is_alive()
    assert "zoro-voice-load" in " ".join(e["text"] for e in log.read(0)["events"])
    gate.set()
    thread.join(2.0)


def test_close_with_no_loader_is_unchanged():
    voice, _, _ = bare()
    voice.close()
    assert voice.closed


def test_shell_start_tracks_the_loader_thread(monkeypatch):
    voice, _, _ = bare()
    started = threading.Thread(target=lambda: None)
    monkeypatch.setattr(app, "model_root", lambda: "root")
    monkeypatch.setattr(app.voice_settings, "settings_path", lambda root: "path")
    monkeypatch.setattr(app.voice_settings, "load", lambda path: VoiceSettings())
    monkeypatch.setattr(app.loader, "start", lambda *args, **kwargs: started)
    app._load_voice(voice)
    assert voice._loader is started


def test_ready_after_close_does_not_warm_the_speaker_or_report_voice():
    voice, out, log = bare()
    voice.close()
    voice.ready(FakeStt(), FakeTts())
    assert not hasattr(out, "warmed")
    assert voice.view()["available"] is False
    assert voice._stt is None and voice._tts is None
    assert "Voice ready" not in " ".join(e["text"] for e in log.read(0)["events"])


def test_close_during_the_warm_up_installs_nothing():
    voice, out, _ = bare()
    entered, release = threading.Event(), threading.Event()

    def slow_warm():
        entered.set()
        release.wait(2.0)

    out.warm = slow_warm
    loader_thread = threading.Thread(target=voice.ready, args=(FakeStt(), FakeTts()), daemon=True)
    loader_thread.start()
    assert entered.wait(2.0)
    voice.close()
    release.set()
    loader_thread.join(2.0)
    assert voice.view()["available"] is False
    assert voice._stt is None and voice._tts is None


def test_wake_ready_after_close_installs_no_engine():
    voice, _, _ = bare()
    voice.close()
    voice.wake_ready(types.SimpleNamespace(name="hey", development=False, reset=lambda: None))
    assert voice._wake is None
    assert voice.view()["wake_available"] is False


def test_loader_does_nothing_for_a_closed_controller(monkeypatch):
    voice, out, _ = bare()
    voice.close()
    touched = []
    monkeypatch.setattr(loader.models, "problems", lambda *args: touched.append("hash") or [])
    loader.load(voice, Path("root"), VoiceSettings(), speech=True)
    loader.load_wake(voice, Path("root"), VoiceSettings())
    assert touched == []
    assert not hasattr(out, "warmed")


# D37: release on close.


def test_close_releases_the_engines_after_the_workers_stop():
    h = VoiceHarness(available=True)
    h.voice.wake_ready(types.SimpleNamespace(name="w", development=False, reset=lambda: None))
    assert h.voice._stt is not None and h.voice._tts is not None and h.voice._wake is not None
    h.close()
    assert h.voice._stt is None and h.voice._tts is None and h.voice._wake is None


def test_a_decoder_that_will_not_stop_keeps_its_engine_and_it_is_logged(monkeypatch):
    fast_joins(monkeypatch)
    h = VoiceHarness(available=True)
    stt, tts = h.voice._stt, h.voice._tts
    gate = threading.Event()
    h.voice._decoder.submit(lambda: gate.wait(5.0))
    time.sleep(0.05)
    h.close()
    assert h.voice._stt is stt  # The decode in flight still uses it.
    assert h.voice._tts is None and tts is not None
    assert "zoro-stt" in h.texts()
    gate.set()


def test_a_speaker_that_will_not_stop_keeps_its_engine(monkeypatch):
    fast_joins(monkeypatch)
    h = VoiceHarness(available=True)
    tts = h.voice._tts
    gate = threading.Event()
    h.voice._speaker.submit(lambda: gate.wait(5.0))
    time.sleep(0.05)
    h.close()
    assert h.voice._tts is tts
    assert h.voice._stt is None
    assert "zoro-tts" in h.texts()
    gate.set()


def test_a_wake_worker_that_will_not_stop_keeps_the_wake_engine(monkeypatch):
    fast_joins(monkeypatch)
    h = VoiceHarness(available=True)
    wake = types.SimpleNamespace(name="w", development=False, reset=lambda: None)
    h.voice.wake_ready(wake)
    h.settle()
    gate = threading.Event()
    h.voice._frames.submit(lambda: gate.wait(5.0))
    time.sleep(0.05)
    h.close()
    assert h.voice._wake is wake
    assert "zoro-wake" in h.texts()
    gate.set()


def test_mute_and_wake_off_keep_the_engines_warm():
    h = VoiceHarness(available=True)
    wake = types.SimpleNamespace(name="w", development=False, reset=lambda: None)
    h.voice.wake_ready(wake)
    stt, tts = h.voice._stt, h.voice._tts
    h.voice.set_wake(True)
    h.voice.set_muted(True)
    h.settle()
    h.voice.set_wake(False)
    h.voice.set_muted(False)
    h.settle()
    assert (h.voice._stt, h.voice._tts, h.voice._wake) == (stt, tts, wake)
    h.close()


def test_close_twice_is_harmless():
    h = VoiceHarness(available=True)
    h.close()
    h.close()
    assert h.voice._stt is None
