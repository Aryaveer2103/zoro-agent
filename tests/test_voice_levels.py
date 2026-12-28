"""U.1 voice mode: the real microphone level while listening, the real speech envelope while
speaking (D76). Levels are display-only; nothing here can submit, approve or speak."""

import struct

import pytest
from voice_fakes import FakeOut, FakeTts, VoiceHarness

from zoro.voice.audio import CHUNK_SAMPLES, envelope, level


def test_level_of_silence_and_loud_audio():
    assert level(b"") == 0.0
    assert level(b"\x00\x00" * 1600) == 0.0
    loud = struct.pack("<h", 30000) * 1600
    assert 0.9 <= level(loud) <= 1.0
    quiet = struct.pack("<h", 300) * 1600
    assert 0.0 < level(quiet) < level(loud)
    assert level(quiet) == round(level(quiet) * 20) / 20  # quantised to 0.05 steps


def test_envelope_frames_are_bounded():
    pcm = struct.pack("<h", 8000) * 24_000  # one second at 24 kHz
    frames = envelope(pcm, 24_000)
    assert len(frames) == 20 and all(0 < f <= 1 for f in frames)
    long = struct.pack("<h", 8000) * (24_000 * 60)
    assert len(envelope(long, 24_000)) == 600  # capped


def test_listening_view_follows_the_real_mic_level_and_resets():
    h = VoiceHarness()
    assert h.view()["level"] == 0.0
    h.voice.press()
    h.mic.speak(seconds=0.2, level=20000)
    assert h.view()["level"] > 0.5
    h.voice.release()
    h.settle()
    assert h.view()["level"] == 0.0
    h.close()


def test_level_updates_are_throttled():
    h = VoiceHarness()
    h.voice.press()
    before = h.changes
    for amplitude in (1000, 20000, 1000, 20000, 1000, 20000):
        h.mic.speak(seconds=CHUNK_SAMPLES / 16000, level=amplitude)
    assert h.changes - before <= 3  # at most one notify per ~66 ms here
    h.voice.release()
    h.close()


class LoudTts(FakeTts):
    def synthesize(self, text):
        self.spoken.append(text)
        return struct.pack("<h", 12000) * 2400


def test_speaking_view_carries_the_envelope_of_the_audio_being_played():
    import time

    h = VoiceHarness(tts=LoudTts(), out=FakeOut(play_s=1.0))
    h.voice.on_result("completed", "The answer is four.")
    deadline = time.perf_counter() + 3
    while not h.view()["speaking"] and time.perf_counter() < deadline:
        time.sleep(0.01)
    speech = h.view()["speech"]
    assert speech is not None and speech["frame_ms"] == 50
    assert speech["levels"] and max(speech["levels"]) > 0.3
    assert isinstance(speech["id"], int)
    h.voice.quiet()
    h.settle()
    assert h.view()["speech"] is None
    h.close()


@pytest.mark.parametrize("muted", [True])
def test_muted_mic_reports_no_level(muted):
    h = VoiceHarness()
    h.voice.set_muted(muted)
    h.settle()
    h.voice.press()
    assert h.view()["level"] == 0.0
    h.close()
