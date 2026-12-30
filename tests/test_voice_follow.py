"""D229: the words appear while the person speaks, thinking pauses do not end a request, a real end
does, and sounds without words become nothing."""

import pytest
from test_voice_speech import wait
from voice_fakes import FakeStt, VoiceHarness

from zoro.voice import controller
from zoro.voice.audio import BYTES_PER_SECOND


class Quick(FakeStt):
    """An engine that keeps up on every computer. `silence` is what the detector would say."""

    follows, device, doubt = True, "cpu", -0.08

    def __init__(self, text="Open the weather page.", logprob=-0.01, **more):
        super().__init__(text, logprob, **more)


def begin(stt, *, key=False, **options):
    h = VoiceHarness(stt=stt, **options)
    h.voice.press() if key else h.voice.talk()
    return h


def listening(h):
    return h.view()["mic"] == "listening"


def test_the_words_appear_while_the_person_speaks():
    stt = Quick("Open the, um, weather")
    stt.silence = 0.0
    h = begin(stt)
    h.mic.speak(2)
    wait(lambda: h.view()["partial"] == "Open the weather")
    assert not stt.finals and listening(h)
    h.close()


@pytest.mark.parametrize(
    "text, silence, over",
    [
        ("Open the budget file.", 2.0, False),  # The person may still think of the next part.
        ("Open the budget file.", 2.4, True),
        ("Send a mail to Anna that the", 3.0, False),
        ("Send an email to", 3.0, False),
        ("Rename the folder", 3.0, False),  # No full stop was heard in the voice.
        ("Rename the folder", 3.6, True),
    ],
)
def test_a_pause_ends_it_only_when_it_is_longer_than_thinking(text, silence, over):
    stt = Quick(text)
    stt.silence = silence
    h = begin(stt)
    h.mic.speak(silence + 2)
    if over:
        wait(lambda: h.view()["final"] is not None)
        assert h.view()["final"]["text"] == text and not listening(h)
        assert len(stt.finals) == 1  # What was decoded in the pause is the answer.
    else:
        wait(lambda: len(stt.finals) == 1)
        h.voice._decoder.idle(0.3)
        assert listening(h) and h.view()["final"] is None
    h.close()


def test_a_held_key_ends_only_when_it_is_released():
    stt = Quick()
    stt.silence = 6.0
    h = begin(stt, key=True)
    h.mic.speak(8)
    wait(lambda: len(stt.finals) == 1)
    h.voice._decoder.idle(0.3)
    assert listening(h)
    h.voice.release()
    wait(lambda: h.view()["final"] is not None)
    assert len(stt.finals) == 1
    h.close()


def test_speech_after_a_pause_belongs_to_the_same_request():
    stt = Quick("Open the budget file.")
    stt.silence = 1.5
    h = begin(stt)
    h.mic.speak(4)
    wait(lambda: len(stt.finals) == 1)
    stt.text, stt.silence = "Open the budget file and add a row.", 2.5
    h.mic.speak(6)
    wait(lambda: h.view()["final"] is not None)
    assert h.view()["final"]["text"] == "Open the budget file and add a row."
    h.close()


def test_long_talk_is_decoded_in_parts_and_loses_nothing():
    stt = Quick("First do the long thing.")
    stt.silence = 0.0
    h = begin(stt)
    h.mic.speak(20)
    stt.silence = 0.5  # The pause comes when all of it was said, also on a busy computer.
    wait(lambda: len(stt.finals) == 1 and h.voice._kept is not None)
    stt.text, stt.silence = "Then mail it.", 0.0
    h.mic.speak(3)
    stt.silence = 0.4
    wait(lambda: len(stt.finals) == 2)
    assert len(stt.finals[1]) <= 3 * BYTES_PER_SECOND  # Not the twenty seconds again.
    h.voice.release()
    wait(lambda: h.view()["final"] is not None)
    assert h.view()["final"]["text"] == "First do the long thing. Then mail it."
    h.close()


@pytest.mark.parametrize("text, speech", [("Oh.", 0.0), ("Thank you.", 1.0), ("Uh, um.", 0.6)])
def test_a_sound_is_not_a_request(monkeypatch, text, speech):
    monkeypatch.setattr(controller, "NO_SPEECH_S", 0.2)
    stt = Quick(text)
    stt.speech, stt.silence = speech, 1.0
    h = begin(stt)
    h.mic.speak(3)
    wait(lambda: not listening(h))
    h.settle()
    assert h.view()["final"] is None and "Nothing heard" in h.texts()
    h.close()


def test_silence_gives_the_microphone_back(monkeypatch):
    monkeypatch.setattr(controller, "NO_SPEECH_S", 0.2)
    h = begin(Quick())
    h.mic.speak(1)
    wait(lambda: not listening(h))
    h.settle()
    assert h.view()["final"] is None and not h.stt.finals
    h.close()


def test_words_it_is_not_sure_of_are_shown_first():
    for certain, sent in ((-0.05, True), (-0.12, False)):
        stt = Quick("Post the ETA in Slack.", certain)
        stt.silence = 0.5
        h = begin(stt)
        h.mic.speak(3)
        wait(lambda s=stt: len(s.finals) == 1)
        h.voice.release()
        wait(lambda h=h: h.view()["final"] is not None)
        assert h.view()["final"]["confident"] is sent
        h.close()


def test_closing_the_widget_forgets_what_was_said():
    stt = Quick()
    stt.silence = 0.5
    h = begin(stt)
    h.mic.speak(3)
    wait(lambda: len(stt.finals) == 1)
    h.voice.discard()
    h.settle()
    assert not listening(h) and h.view()["final"] is None and h.view()["partial"] == ""
    h.close()
