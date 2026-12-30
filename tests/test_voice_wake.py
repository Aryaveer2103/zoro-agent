"""Phase 4 M6: the wake word (D33): off by default, armed only while idle, then capture."""

import struct
import time

import pytest
from test_runtime import ScriptedModel, action
from test_voice_speech import VoiceShell, wait
from voice_fakes import FakeOut, FakeStt, VoiceHarness

from zoro.voice.audio import BYTES_PER_SECOND
from zoro.voice.over import TalkOver
from zoro.voice.wake import HelloZoro, threshold, without_phrase

WAKE_LEVEL = 2000  # FakeWake fires on chunks at this level.


class FakeWake:
    name = "Hello Zoro"
    before = b""

    def __init__(self):
        self.frames = 0
        self.resets = 0

    def detect(self, pcm):
        self.frames += 1
        return pcm[:2] == WAKE_LEVEL.to_bytes(2, "little", signed=True)

    def reset(self):
        self.resets += 1

    def heard(self):
        return self.before


def wake_harness(**options):
    options.setdefault("out", FakeOut(play_s=0.01))
    h = VoiceHarness(**options)
    h.wake = FakeWake()
    h.voice.wake_ready(h.wake)
    return h


def armed(h):
    h.settle()
    return h.view()["mic"] == "wake word armed"


def test_wake_word_is_off_by_default_and_the_toggle_arms_it_while_idle():
    h = wake_harness()
    assert h.view()["wake"] is False and not armed(h) and not h.mic.is_open
    h.voice.set_wake(True)
    assert armed(h) and h.mic.is_open and h.view()["wake"] is True
    h.voice.set_wake(False)
    assert not armed(h) and not h.mic.is_open


@pytest.mark.parametrize("busy", ["running", "card", "muted", "speaking"])
def test_wake_word_is_never_armed_while_busy(busy):
    h = wake_harness(out=FakeOut(play_s=2.0))
    h.voice.set_wake(True)
    assert armed(h)
    if busy == "running":
        h.voice.observe(running=True, card=False)
    elif busy == "card":
        h.voice.observe(running=True, card=True)
    elif busy == "muted":
        h.voice.set_muted(True)
    else:
        h.voice.say("Zoro is talking.")
        wait(lambda: h.view()["speaking"])
    wait(lambda: h.view()["mic"] in ("off", "muted") and not h.mic.is_open)
    h.voice.observe(running=False, card=False)
    h.voice.set_muted(False)
    h.voice.quiet()
    assert armed(h)


def test_a_detection_plays_a_tone_then_captures_until_one_second_of_silence():
    stt = FakeStt(text="open the weather page")
    h = wake_harness(stt=stt)
    h.voice.set_wake(True)
    assert armed(h)
    h.mic.speak(seconds=0.08, level=WAKE_LEVEL)  # "Hello Zoro"
    wait(lambda: h.view()["mic"] == "listening" and h.out.played)  # The tone,
    assert h.ui.calls[-1] == "show"  # and the window.
    stt.silence = lambda pcm: None if len(pcm) < BYTES_PER_SECOND else 1.0
    h.mic.speak(seconds=1.5)
    wait(lambda: h.view()["final"] is not None)
    assert h.view()["final"]["text"] == "open the weather page"
    assert len(stt.finals[-1]) >= BYTES_PER_SECOND
    h.voice.observe(running=False, card=False)
    assert armed(h)  # Idle again: armed again.


def test_a_missing_speaker_does_not_lose_the_command_after_hello_zoro():
    stt = FakeStt(text="open the weather page")
    h = wake_harness(stt=stt)

    def refuse(*_):
        raise RuntimeError("no device")

    h.voice.set_wake(True)
    assert armed(h)
    h.out.play = refuse
    h.mic.speak(seconds=0.08, level=WAKE_LEVEL)
    wait(lambda: h.view()["mic"] == "listening")
    stt.silence = lambda pcm: None if len(pcm) < BYTES_PER_SECOND else 1.0
    h.mic.speak(seconds=1.5)
    wait(lambda: h.view()["final"] is not None)
    assert h.view()["final"]["text"] == "open the weather page"


def test_wake_capture_is_cut_at_a_minute():
    stt = FakeStt()
    h = wake_harness(stt=stt)
    h.voice.set_wake(True)
    assert armed(h)
    h.mic.speak(seconds=0.08, level=WAKE_LEVEL)
    wait(lambda: h.view()["mic"] == "listening")
    stt.silence = 0.0  # Speech never stops.
    h.mic.speak(seconds=61)
    wait(lambda: h.view()["final"] is not None)
    assert h.view()["final"]["cut"] is True
    assert len(stt.finals[-1]) == 60 * BYTES_PER_SECOND


def test_no_speech_after_the_wake_word_sends_nothing():
    stt = FakeStt()
    h = wake_harness(stt=stt)
    h.voice.wake_no_speech_s = 0.3
    h.voice.set_wake(True)
    assert armed(h)
    h.mic.speak(seconds=0.08, level=WAKE_LEVEL)
    wait(lambda: h.view()["mic"] == "listening")
    stt.silence = None
    h.mic.speak(seconds=0.5, level=0)
    deadline = time.perf_counter() + 2
    while h.view()["mic"] == "listening" and time.perf_counter() < deadline:
        h.mic.speak(seconds=0.1, level=0)
        time.sleep(0.05)
    h.settle()
    assert h.view()["final"] is None and "Nothing heard" in h.texts()


def test_push_to_talk_while_armed_takes_the_microphone():
    h = wake_harness()
    h.voice.set_wake(True)
    assert armed(h)
    h.voice.press()
    assert h.view()["mic"] == "listening"
    h.mic.speak(seconds=1.0, level=WAKE_LEVEL)  # Not a wake event while held.
    h.voice.release()
    h.settle()
    assert h.view()["final"]["text"] == "open the weather page"


def test_without_a_wake_model_the_toggle_says_why():
    h = VoiceHarness()
    h.voice.set_wake(True)
    h.settle()
    assert h.view()["wake"] is False and "Wake word is not available" in h.texts()


def test_a_command_in_the_same_breath_is_kept_without_the_phrase():
    stt = FakeStt(text="Hello, Zorro, open the weather page.")
    h = wake_harness(stt=stt)
    h.wake.before = b"\x01\x00" * 16_000
    h.voice.set_wake(True)
    assert armed(h)
    h.mic.speak(seconds=0.08, level=WAKE_LEVEL)
    wait(lambda: h.view()["mic"] == "listening")
    assert not h.out.played  # No tone into the middle of a sentence.
    stt.silence = lambda pcm: None if len(pcm) < BYTES_PER_SECOND else 1.0
    h.mic.speak(seconds=1.5)
    wait(lambda: h.view()["final"] is not None)
    assert h.view()["final"]["text"] == "Open the weather page."
    assert stt.finals[-1].startswith(h.wake.before)


@pytest.mark.parametrize(
    ("said", "command"),
    [
        ("Hello Zoro, what is new?", "What is new?"),
        ("Hello, Zaro. Stop.", "Stop."),
        ("Hello Zoro.", ""),
        (
            "Hello Sarah, how are you?",
            "How are you?",
        ),  # The phrase was heard; this is how it reads.
        ("Say hello to Zoro", "Say hello to Zoro"),
        ("Open the zoo page", "Open the zoo page"),
    ],
)
def test_only_the_phrase_at_the_start_is_removed(said, command):
    assert without_phrase(said) == command


class Ears:
    """Speech is anything at 3000; the phrase is certain only from `sure_from` bytes on."""

    def __init__(self, score=-1.0):
        self.score, self.asked = score, []

    def speech(self, pcm):
        return abs(struct.unpack("<h", pcm[-2:])[0]) == 3000

    def phrase(self, pcm):
        self.asked.append(len(pcm) / BYTES_PER_SECOND)
        return self.score


def feed(wake, *parts):
    """(seconds, level) pairs in 80 ms chunks; the time of each hit."""
    hits, at = [], 0.0
    for seconds, level in parts:
        for _ in range(round(seconds / 0.08)):
            at += 0.08
            if wake.detect(struct.pack("<h", level) * 1280):
                hits.append(round(at, 2))
    return hits


def test_a_quiet_room_and_a_loud_fan_never_reach_the_models():
    ears = Ears()
    wake = HelloZoro(ears)
    assert feed(wake, (5, 20), (30, 2000), (5, 20)) == [] and ears.asked == []


def test_the_phrase_is_checked_at_the_pause_and_gives_no_leftover():
    ears = Ears()
    wake = HelloZoro(ears)
    (hit,) = feed(wake, (1, 20), (0.8, 3000), (1, 20))
    assert 1.8 < hit < 2.2 and wake.heard() == b"" and len(ears.asked) == 1


def test_in_the_middle_of_a_sentence_the_sentence_so_far_is_handed_over():
    wake = HelloZoro(Ears())
    hits = feed(wake, (1, 20), (1.6, 3000))
    assert len(hits) == 1 and 1.2 < len(wake.heard()) / BYTES_PER_SECOND < 1.6


def test_long_talk_that_is_not_the_phrase_costs_a_few_checks_and_a_pause_starts_again():
    ears = Ears(score=-9.0)
    wake = HelloZoro(ears)
    assert feed(wake, (1, 20), (60, 3000)) == [] and len(ears.asked) <= 4
    ears.score = -1.0
    assert len(feed(wake, (0.5, 20), (0.8, 3000), (0.5, 20))) == 1


def test_a_click_is_too_short_to_ask_about():
    ears = Ears()
    assert feed(HelloZoro(ears), (1, 20), (0.08, 3000), (1, 20)) == [] and ears.asked == []


def test_sensitivity_changes_how_sure_it_must_be():
    assert threshold(0.8) < threshold(0.5) < threshold(0.2)
    assert feed(HelloZoro(Ears(threshold(0.5))), (1, 20), (0.8, 3000), (1, 20))
    assert not feed(HelloZoro(Ears(threshold(0.5)), sensitivity=0.2), (1, 20), (0.8, 3000), (1, 20))


def chunk(level):
    return struct.pack("<h", level) * 1280


def test_zoros_own_echo_never_stops_it_and_a_person_does():
    over = TalkOver(lambda pcm: True)
    assert not any(over.heard(chunk(400), 4000.0) for _ in range(60))
    assert [over.heard(chunk(2500), 4000.0) for _ in range(3)] == [False, False, True]
    over.restart()
    assert not any(over.heard(chunk(2500 if i % 3 else 400), 4000.0) for i in range(12))


def test_a_loud_noise_that_is_not_speech_does_not_stop_it():
    over = TalkOver(lambda pcm: False)
    assert not any(over.heard(chunk(400), 4000.0) for _ in range(20))
    assert not any(over.heard(chunk(9000), 4000.0) for _ in range(20))


@pytest.mark.parametrize("on", [True, False])
def test_talking_over_zoro_stops_the_speech_and_nothing_else(on):
    h = VoiceHarness(out=FakeOut(play_s=5.0))
    over = TalkOver(lambda pcm: True)
    over._ratios.extend([0.1] * 20)
    h.voice.wake_ready(FakeWake(), over)
    h.voice.set_wake(on)
    h.settle()
    h.voice.say("This is a long answer.")
    wait(lambda: h.view()["speaking"])
    h.voice._control.idle(2)
    assert h.mic.is_open is on  # The microphone opens only when hands-free is on.
    for _ in range(8):
        h.mic.speak(seconds=0.08, level=6000)
        h.voice._frames.idle(2)
    if on:
        wait(lambda: not h.view()["speaking"])
        assert "You started talking" in h.texts()
    else:
        assert h.view()["speaking"]
    assert h.view()["final"] is None and not h.stt.finals
    h.voice.quiet()


async def test_the_shell_disarms_during_a_task_and_a_card_and_rearms_after(tmp_path):
    h = VoiceShell(tmp_path, ScriptedModel(action("write", text="x"), {"kind": "finish"}))
    voice = h.voice_h
    voice.wake = FakeWake()
    voice.voice.wake_ready(voice.wake)
    await h.start()
    h.core.wake_word(True)
    await h.until(lambda: voice.view()["mic"] == "wake word armed")
    h.core.submit("write")
    card = await h.pending()
    await h.until(lambda: voice.view()["mic"] == "off")
    h.core.deny(card["call_id"])
    await h.finished()
    await h.until(lambda: voice.view()["mic"] == "wake word armed", limit=4)
    assert h.view()["voice"]["wake"] is True
    await h.stop()
