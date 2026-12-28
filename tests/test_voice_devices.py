"""Phase 4: the real microphone and speaker (marker windows_audio; a Windows desktop session).

uv run --locked pytest -q -m windows_audio -s
"""

import os
import statistics
import sys
import threading
import time

import pytest
from voice_fakes import FakeTts, VoiceHarness

from zoro.voice.audio import BYTES_PER_SECOND, Microphone, Speaker, tone

pytestmark = [
    pytest.mark.windows_audio,
    # D127 L3: PortAudio's default devices on Linux too (through PipeWire); the owner selects it.
    pytest.mark.skipif(
        os.name != "nt" and not sys.platform.startswith("linux"), reason="real audio devices"
    ),
]


def test_the_microphone_delivers_16_khz_chunks_and_closes():
    mic, chunks = Microphone(), []
    mic.open(lambda chunk: chunks.append(chunk) or True)
    time.sleep(0.5)
    mic.close()
    received = sum(map(len, chunks))
    time.sleep(0.2)
    assert sum(map(len, chunks)) == received  # Nothing after close.
    assert 0.3 * BYTES_PER_SECOND <= received <= 0.7 * BYTES_PER_SECOND
    assert all(len(chunk) == 2560 for chunk in chunks)


def test_the_microphone_stops_itself_when_the_capture_is_full():
    mic, chunks = Microphone(), []
    mic.open(lambda chunk: chunks.append(chunk) or len(chunks) < 3)
    time.sleep(0.6)
    assert len(chunks) == 3
    mic.close()


def test_the_speaker_plays_and_stops_at_once():
    speaker, done = Speaker(), threading.Event()
    speaker.play(tone(440.0, seconds=3.0), 16000, done.set)
    time.sleep(0.3)
    started = time.perf_counter()
    speaker.stop()
    stop_ms = (time.perf_counter() - started) * 1000
    assert done.wait(1.0)
    print(f"\nspeaker stop {stop_ms:.1f} ms")
    assert stop_ms <= 100


def test_a_finished_sound_reports_done():
    speaker, done = Speaker(), threading.Event()
    speaker.play(tone(), 16000, done.set)
    assert done.wait(2.0)
    speaker.stop()


class Long(FakeTts):
    rate = 24_000

    def synthesize(self, text):
        self.spoken.append(text)
        return tone(330.0, seconds=4.0, rate=24_000)


def test_push_to_talk_press_stops_speech_within_100_ms():
    times = []
    for _ in range(5):
        h = VoiceHarness(tts=Long(), out=Speaker())  # A fake microphone, the real speaker.
        h.voice.say("A long reply.")
        deadline = time.perf_counter() + 3
        while not h.view()["speaking"] and time.perf_counter() < deadline:
            time.sleep(0.01)
        time.sleep(0.2)
        started = time.perf_counter()
        h.voice.press()
        times.append((time.perf_counter() - started) * 1000)
        assert not h.view()["speaking"]
        h.voice.release()
        h.close()
    print(
        f"\npress to speech stopped: median {statistics.median(times):.1f} ms, max {max(times):.1f}"
    )
    assert statistics.median(times) <= 100
