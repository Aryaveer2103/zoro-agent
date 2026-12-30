"""Device and engine doubles for the voice tests: no microphone, speaker or model needed."""

import struct
import threading
import time

from zoro.shell.events import EventLog
from zoro.voice.audio import BYTES_PER_SECOND, CHUNK_SAMPLES
from zoro.voice.controller import VoiceController
from zoro.voice.engines import Transcript
from zoro.voice.settings import VoiceSettings


class FakeUi:
    def __init__(self):
        self.calls = []

    def show(self):
        self.calls.append("show")


class FakeMic:
    """Delivers chunks synchronously when the test calls speak(); honours a stop request."""

    def __init__(self):
        self.on_chunk = None
        self.opened = 0
        self.stopped = False
        self.lock = threading.Lock()

    @property
    def is_open(self):
        return self.on_chunk is not None

    def open(self, on_chunk):
        with self.lock:
            self.on_chunk, self.stopped = on_chunk, False
            self.opened += 1

    def close(self):
        with self.lock:
            self.on_chunk = None

    def speak(self, seconds=1.0, level=1000):
        total = int(seconds * BYTES_PER_SECOND)
        chunk = struct.pack("<h", level) * CHUNK_SAMPLES
        sent = 0
        while sent < total:
            on_chunk = self.on_chunk
            if on_chunk is None or self.stopped:
                return
            piece = chunk[: total - sent]
            sent += len(piece)
            if not on_chunk(piece):
                self.stopped = True  # sounddevice.CallbackStop: no more chunks.


class FakeOut:
    """A speaker that 'plays' for `play_s` seconds unless stopped."""

    def __init__(self, play_s=0.05):
        self.play_s = play_s
        self.played = []
        self.stops = 0
        self._timer = None
        self.lock = threading.Lock()

    def play(self, pcm, rate, on_done):
        with self.lock:
            self._cancel()
            self.played.append(pcm)
            self._timer = threading.Timer(self.play_s, on_done)
            self._timer.start()
        self.on_done = on_done

    def stop(self):
        with self.lock:
            self.stops += 1
            if self._timer is not None and self._timer.is_alive():
                self._timer.cancel()
                self._timer = None
                threading.Thread(target=self.on_done).start()

    def warm(self):
        self.warmed = True

    def _cancel(self):
        if self._timer is not None:
            self._timer.cancel()

    @property
    def playing(self):
        timer = self._timer
        return timer is not None and timer.is_alive()


class FakeStt:
    """Scripted transcripts. `results` maps 'final'/'partial' to a Transcript or a callable."""

    device, problem = "cuda", None

    def __init__(self, text="open the weather page", logprob=-0.2, partial_text=None, delay=0.0):
        self.text, self.logprob, self.delay = text, logprob, delay
        self.partial_text = partial_text
        self.finals, self.partials = [], []
        self.silence = None  # trailing_silence() result
        self.speech = 1.0

    def transcribe(self, pcm, *, partial):
        (self.partials if partial else self.finals).append(pcm)
        if self.delay:
            time.sleep(self.delay)
        text = self.text if not partial else (self.partial_text or self.text)
        return Transcript(text, self.logprob, "en", self.delay * 1000)

    def speech_s(self, pcm):
        return self.speech

    def trailing_silence(self, pcm):
        return self.silence(pcm) if callable(self.silence) else self.silence


class FakeTts:
    rate = 24_000

    def __init__(self, delay=0.0):
        self.spoken = []
        self.delay = delay

    def synthesize(self, text):
        self.spoken.append(text)
        if self.delay:
            time.sleep(self.delay)
        return b"\x00\x00" * 240


class VoiceHarness:
    def __init__(
        self,
        *,
        available=True,
        stt=None,
        tts=None,
        out=None,
        speech=True,
        settings=None,
        partial_s=0.05,
        card=False,
        log=None,
        card_pending=None,
    ):
        self.ui = FakeUi()
        self.log = log if log is not None else EventLog()
        self.mic = FakeMic()
        self.out = out or FakeOut()
        self.stt = stt or FakeStt()
        self.tts = tts or FakeTts()
        self.card = card
        self.changes = 0
        self.voice = VoiceController(
            mic=self.mic,
            out=self.out,
            log=self.log,
            changed=self._changed,
            show=self.ui.show,
            card_pending=card_pending or (lambda: self.card),
            settings=settings or VoiceSettings(),
            speech=speech,
            partial_s=partial_s,
        )
        if available:
            self.voice.ready(self.stt, self.tts)
        else:
            self.voice.unavailable("Voice is off: model files are missing. Run zoro-voice-setup.")

    def _changed(self):
        self.changes += 1

    def view(self):
        return self.voice.view()

    def kinds(self):
        return [e["kind"] for e in self.log.read(0)["events"]]

    def texts(self):
        return " | ".join(e["kind"] + ": " + e["text"] for e in self.log.read(0)["events"])

    def settle(self, limit=3.0):
        assert self.voice.idle(limit), "voice workers did not settle"

    def captured_seconds(self):
        self.settle()
        return len(self.stt.finals[-1]) / BYTES_PER_SECOND if self.stt.finals else 0.0

    def close(self):
        self.voice.close()
