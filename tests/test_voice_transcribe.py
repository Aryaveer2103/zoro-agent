"""Phase 4 M3: live partials, the final transcript and the countdown path (D30, D32)."""

import threading
import time
import wave
from pathlib import Path

import pytest
from test_runtime import ScriptedModel
from test_shell_core import Harness
from voice_fakes import FakeStt, VoiceHarness

from zoro.voice.audio import BYTES_PER_SECOND
from zoro.voice.settings import VoiceSettings

FIXTURES = Path(__file__).with_name("fixtures") / "voice"


def test_partials_are_shown_while_held_and_never_more_often_than_the_interval():
    stt = FakeStt(text="open the weather page", partial_text="open the")
    h = VoiceHarness(stt=stt, partial_s=0.1)
    h.voice.press()
    started = time.perf_counter()
    for _ in range(10):
        h.mic.speak(seconds=0.1)
        time.sleep(0.05)
    elapsed = time.perf_counter() - started
    assert h.view()["partial"] == "open the"
    assert 1 <= len(stt.partials) <= elapsed / 0.1 + 1
    sizes = [len(pcm) for pcm in stt.partials]
    assert sizes == sorted(sizes)  # Each partial re-decodes the growing buffer.
    h.voice.release()
    h.settle()
    assert h.view()["partial"] == "" and h.view()["final"]["text"] == "open the weather page"


def test_one_decode_at_a_time_and_a_stale_partial_is_dropped():
    gate = threading.Event()
    running, peak = [0], [0]

    class Slow(FakeStt):
        def transcribe(self, pcm, *, partial):
            running[0] += 1
            peak[0] = max(peak[0], running[0])
            if partial:
                gate.wait(2)
            try:
                return super().transcribe(pcm, partial=partial)
            finally:
                running[0] -= 1

    stt = Slow(partial_text="stale words")
    h = VoiceHarness(stt=stt, partial_s=0.01)
    h.voice.press()
    h.mic.speak(seconds=0.5)
    for _ in range(100):
        if stt.partials:
            break
        time.sleep(0.01)
    h.voice.release()  # A partial decode is in flight.
    gate.set()
    h.settle()
    assert peak[0] == 1
    assert h.view()["partial"] == "" and h.view()["final"]["text"] == stt.text
    assert "stale words" not in h.texts()


def test_final_transcript_is_command_text_in_the_view_with_an_id():
    h = VoiceHarness()
    h.voice.press()
    h.mic.speak(seconds=1.5)
    h.voice.release()
    h.settle()
    final = h.view()["final"]
    assert final == {"id": 1, "text": "open the weather page", "confident": True, "cut": False}
    assert "heard: open the weather page" in h.texts()
    h.voice.press()
    h.mic.speak(seconds=1.0)
    h.voice.release()
    h.settle()
    assert h.view()["final"]["id"] == 2


@pytest.mark.parametrize(
    ("text", "logprob", "confident"),
    [
        ("open the weather page", -0.2, True),
        ("open the weather page", -0.9, False),  # Below the read-back threshold.
        ("weather", -0.1, False),  # Fewer than 2 words.
    ],
)
def test_low_score_or_short_transcripts_are_never_auto_submitted(text, logprob, confident):
    h = VoiceHarness(stt=FakeStt(text=text, logprob=logprob), settings=VoiceSettings())
    h.voice.press()
    h.mic.speak(seconds=1.0)
    h.voice.release()
    h.settle()
    assert h.view()["final"]["confident"] is confident


def test_threshold_comes_from_the_settings():
    stt = FakeStt(logprob=-0.9)
    h = VoiceHarness(stt=stt, settings=VoiceSettings(readback_logprob=-1.0))
    h.voice.press()
    h.mic.speak(seconds=1.0)
    h.voice.release()
    h.settle()
    assert h.view()["final"]["confident"] is True


def test_too_short_or_silent_capture_sends_nothing():
    h = VoiceHarness()
    h.voice.press()
    h.mic.speak(seconds=0.1)
    h.voice.release()
    h.settle()
    assert h.view()["final"] is None and "Too short" in h.texts()
    h = VoiceHarness(stt=FakeStt(text=""))
    h.voice.press()
    h.mic.speak(seconds=1.0)
    h.voice.release()
    h.settle()
    assert h.view()["final"] is None and "Nothing heard" in h.texts()


def test_a_cut_capture_is_marked_in_the_final_transcript():
    h = VoiceHarness()
    h.voice.press()
    h.mic.speak(seconds=31)
    h.settle()
    assert h.view()["final"]["cut"] is True


def test_release_to_final_time_is_recorded():
    h = VoiceHarness(stt=FakeStt(delay=0.05))
    h.voice.press()
    h.mic.speak(seconds=1.0)
    h.voice.release()
    h.settle()
    assert len(h.voice.final_ms) == 1 and h.voice.final_ms[0] >= 50


async def test_a_transcript_enters_only_through_core_submit_like_typed_text(tmp_path):
    """The window submits the final text with the same bridge call as typed text."""
    shell = Harness(tmp_path, ScriptedModel({"kind": "finish", "result": "done"}))
    await shell.start()
    h = VoiceHarness()
    h.voice.press()
    h.mic.speak(seconds=1.0)
    h.voice.release()
    h.settle()
    shell.core.submit(h.view()["final"]["text"])  # What the page does after the countdown.
    await shell.finished()
    assert "submitted: open the weather page" in shell.texts()
    await shell.stop()


def test_wav_fixtures_are_16_khz_mono_pcm16_and_listed_with_their_source():
    listed = (FIXTURES / "SOURCE.txt").read_text(encoding="utf-8")
    waves = sorted(FIXTURES.glob("*.wav"))
    assert waves
    for path in waves:
        assert path.name in listed
        with wave.open(str(path), "rb") as reader:
            assert (reader.getframerate(), reader.getnchannels(), reader.getsampwidth()) == (
                16000,
                1,
                2,
            )
            assert 0.5 <= reader.getnframes() / 16000 <= 8
    assert sum(p.stat().st_size for p in waves) < 1_000_000


def test_a_fixture_through_the_controller_reaches_the_engine_unchanged():
    path = sorted(FIXTURES.glob("*.wav"))[0]
    with wave.open(str(path), "rb") as reader:
        pcm = reader.readframes(reader.getnframes())
    h = VoiceHarness()
    h.voice.press()
    on_chunk = h.mic.on_chunk
    for start in range(0, len(pcm), 2560):
        on_chunk(pcm[start : start + 2560])
    h.voice.release()
    h.settle()
    assert h.stt.finals[-1] == pcm
    assert len(pcm) / BYTES_PER_SECOND > 0.5


def test_no_live_partials_in_slow_cpu_mode():
    stt = FakeStt(partial_text="never shown")
    stt.device = "cpu"
    h = VoiceHarness(stt=stt, partial_s=0.02)
    h.voice.press()
    for _ in range(5):
        h.mic.speak(seconds=0.2)
        time.sleep(0.03)
    h.voice.release()
    h.settle()
    assert stt.partials == [] and h.view()["final"]["text"] == stt.text
