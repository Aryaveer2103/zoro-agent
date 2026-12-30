"""Push-to-talk, transcription, spoken replies, the wake word and the microphone (D30-D33).

Threads: press and release arrive on the hotkey thread, audio on PortAudio's thread, every
decode runs on one worker thread, one at a time, speech on another, wake-word frames on a third,
and opening or closing the microphone for the wake word on a fourth. Shared state is behind one
lock; nothing here waits for the GUI. Every method the shell core calls on the asyncio loop
(quiet, on_card, on_take_over, on_result, set_muted, set_wake, observe) only queues the work
on the control worker and returns at once (D16).

Lock order: `_mic_lock` (who owns the microphone) before `_lock`, never the reverse. Audio
callbacks take only `_lock`, and the microphone is never closed while `_lock` is held, because
closing a stream waits for its callback.

The controller has no reference to the shell core. A transcript only ever becomes the text of
the voice view (`view()["final"]`); the window puts it in the command bar and submits it through
the same bridge call as typed text. Nothing here can approve, deny, resume, take over or quit.
"""

import re
import threading
import time
from collections import deque
from collections.abc import Callable, Iterator
from dataclasses import replace
from typing import Any, Protocol

from zoro import platform
from zoro.platform import Feature
from zoro.shell.events import clean, plain
from zoro.voice.audio import (
    BYTES_PER_SECOND,
    CAPTURE_CAP_S,
    ENVELOPE_FRAME_MS,
    SAMPLE_RATE,
    AudioInput,
    AudioOutput,
    Capture,
    envelope,
    level,
    tone,
)
from zoro.voice.engines import SpeechToText, TextToSpeech, Transcript, WakeDetector
from zoro.voice.over import TalkOver
from zoro.voice.settings import READBACK_LOGPROB, VoiceSettings
from zoro.voice.tidy import goes_on, only_noise, tidy
from zoro.voice.wake import without_phrase

PARTIAL_S = 0.7  # At most one live re-decode per 700 ms (D30).
MIN_SPEECH_S = 0.3
MIN_WORDS = 2  # Fewer words are read back and never auto-submitted (D32).
_JOB_LIMIT = 32  # Jobs come from human-paced events; a full queue drops and logs the new job.
_FRAME_LIMIT = 8  # Wake-word frames: a backlog drops the oldest frame.
_TIMES = 100
WAKE_CAP_S = 60.0  # Wake-word capture (D33).
WAKE_SILENCE_S = 1.0
TALK_CAP_S = 180.0  # After a click: long instructions are welcome.
NO_SPEECH_S = 8.0
# D229: how long a pause may last before Zoro takes over. After a whole sentence, and after words
# that cannot be the end. In 35 recorded thinking pauses these two cut nobody off; the key or a
# click ends it at once.
END_S, THINK_S = 2.3, 3.5
PART_S = 15.0  # Speech is kept in parts of about this length, so long talk stays fast.
WAKE_NO_SPEECH_S = 5.0
_VAD_STEP_S = 0.25
PAUSE_S = 0.3  # D120.1: trailing silence that counts as a pause worth decoding at.
_REUSE_SLACK_S = 0.05  # Speech ending this little after a pause decode is the same speech.
# The only things Zoro says (D31). Page, file and model text is spoken only as the final answer.
NO_SOUND = "The sound output does not work, so Zoro answers in writing"
APPROVAL_PHRASE = "Approval needed, use the keyboard"
CONTROL_PHRASE = "You have control"
FAILED_PHRASE = "The task stopped without an answer; the window shows why."
AGAIN_PHRASE = "Wait, I need to check that again."
PHRASES = (APPROVAL_PHRASE, CONTROL_PHRASE, FAILED_PHRASE, AGAIN_PHRASE)
FIRST_CHUNK_WORDS = 6  # A long first sentence is split at a comma: speech starts sooner.
ANSWER_LIMIT = 300
_SENTENCE_END = re.compile(r"[.!?](?=\s|$)")
_SENTENCE_GOES_ON = re.compile(r"[.!?](?=\s)")  # Not the end of the text: "3." may go on.
_PLAY_MARGIN_S = 2.0
WORKER_JOIN_S = 5.0  # close() waits this long for each worker (D37).
LOADER_JOIN_S = 5.0  # ... and for the engine loader thread (D36).
LEVEL_NOTIFY_S = 0.066  # U.1 (D76): at most ~15 level updates a second reach the window.


def _speak_hint(key: str = "") -> str:
    """How to talk, per platform (F-L3-1): Wayland has no global key to hold, so Linux binds
    `zoro-shell --voice` in the compositor. Windows keeps its original words."""
    if platform.available(Feature.HOTKEY):
        return "hold the talk hotkey to speak"
    if key:
        return f"press {key} to speak"
    return "use the `zoro-shell --voice` bind to speak (docs/USER_GUIDE.md)"


def _finish_hint(key: str = "") -> str:
    if platform.available(Feature.HOTKEY):
        return "Release the talk hotkey when you have finished"
    if key:
        return f"Press {key} again when you have finished"
    return "Run `zoro-shell --voice` again when you have finished"


def answer_text(text: str) -> str:
    """The first 300 characters of the answer, cut at the last sentence end inside them."""
    text = clean(text)
    if len(text) <= ANSWER_LIMIT:
        return text
    head = text[:ANSWER_LIMIT]
    ends = [match.end() for match in _SENTENCE_END.finditer(head)]
    return head[: ends[-1]] if ends else head


def sentences(text: str, first_words: int = 0) -> list[str]:
    """Sentences to synthesize one by one. With `first_words` (D120.3, off at 0) the first chunk
    is capped at that many words, at a comma inside the cap when there is one."""
    parts, start = [], 0
    for match in _SENTENCE_END.finditer(text):
        parts.append(text[start : match.end()].strip())
        start = match.end()
    parts.append(text[start:].strip())
    parts = [part for part in parts if part]
    if parts and first_words > 0:
        words = parts[0].split(" ")
        if len(words) > first_words:
            cut = next(
                (i for i in range(1, first_words + 1) if words[i - 1].endswith(",")), first_words
            )
            parts[:1] = [" ".join(words[:cut]), " ".join(words[cut:])]
        return parts
    if parts:
        words = parts[0].split(" ")
        for index in range(3, len(words) - 2):
            if len(words) > FIRST_CHUNK_WORDS and words[index - 1].endswith(","):
                parts[:1] = [" ".join(words[:index]), " ".join(words[index:])]
                break
    return parts


def _joined(before: Transcript | None, part: Transcript) -> Transcript:
    """Two parts of one request; the less certain one counts."""
    if before is None:
        return part
    text = f"{before.text} {part.text}".strip()
    return replace(part, text=text, avg_logprob=min(before.avg_logprob, part.avg_logprob))


class _Answer:
    """An answer that is spoken while it is still being written (D161). Under the controller's
    lock. Only whole sentences leave it, and a first clause, so that speech starts sooner."""

    def __init__(self) -> None:
        self.parts: deque[str] = deque()
        self.ended = False
        self.taken = ""  # What was handed over, exactly as it stands in the cleaned text.

    def write(self, text: str) -> None:
        text = clean(text)
        if self.ended or not text.startswith(self.taken):
            return
        while len(self.taken) < ANSWER_LIMIT:
            rest = text[len(self.taken) :]
            found = _SENTENCE_GOES_ON.search(rest)
            cut = found.end() if found else 0
            if not cut and not self.taken:
                cut = _first_clause(rest)
            if not cut or len(self.taken) + cut > ANSWER_LIMIT:
                return
            self._take(rest[:cut])

    def end(self, text: str) -> bool:
        """The checked answer. False when it is not the one that was being spoken."""
        whole = answer_text(text)
        if not clean(text).startswith(self.taken):
            return False
        for part in sentences(whole[len(self.taken) :]):
            self.parts.append(part)
        self.ended = True
        return True

    def _take(self, part: str) -> None:
        self.taken += part
        if part.strip():
            self.parts.append(part.strip())


def _first_clause(text: str) -> int:
    words = text.split(" ")
    if len(words) <= FIRST_CHUNK_WORDS:
        return 0
    for index in range(3, min(FIRST_CHUNK_WORDS + 1, len(words) - 1)):
        if words[index - 1].endswith(","):
            return len(" ".join(words[:index]))
    # Stream only a complete prefix, keeping the word still being written for the next chunk.
    return len(" ".join(words[:FIRST_CHUNK_WORDS]))


class Log(Protocol):
    def add(self, kind: str, text: str = "") -> int: ...


class _Worker:
    """One daemon thread that runs jobs in order: one decode at a time."""

    def __init__(self, name: str, log: Log, *, frames: bool = False):
        self._name, self._log, self._frames = name, log, frames
        self._jobs: deque[Callable[[], None]] = deque(maxlen=_FRAME_LIMIT if frames else None)
        self._condition = threading.Condition()
        self._busy = False
        self._closed = False
        self._thread: threading.Thread | None = None

    def submit(self, job: Callable[[], None]) -> None:
        with self._condition:
            if self._closed:
                return
            if not self._frames and len(self._jobs) >= _JOB_LIMIT:
                self._log.add("voice failed", f"{self._name} is busy; one request was dropped")
                return
            self._jobs.append(job)
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, name=self._name, daemon=True)
                self._thread.start()
            self._condition.notify_all()

    def idle(self, timeout: float) -> bool:
        with self._condition:
            return self._condition.wait_for(lambda: not self._jobs and not self._busy, timeout)

    def close(self, timeout: float) -> bool:
        """Stop the worker. False when its thread is still running afterwards (a job in flight)."""
        with self._condition:
            self._closed = True
            self._jobs.clear()
            self._condition.notify_all()
            thread = self._thread
        if thread is None:
            return True
        if thread is not threading.current_thread():
            thread.join(timeout)
        return not thread.is_alive()

    @property
    def name(self) -> str:
        return self._name

    def _run(self) -> None:
        while True:
            with self._condition:
                self._condition.wait_for(lambda: self._jobs or self._closed)
                if self._closed:
                    return
                job = self._jobs.popleft()
                self._busy = True
            try:
                job()
            except Exception as exc:  # A failed decode must not stop later ones.
                self._log.add("voice failed", f"{type(exc).__name__}: {exc}"[:200])
            finally:
                with self._condition:
                    self._busy = False
                    self._condition.notify_all()


class VoiceController:
    def __init__(
        self,
        *,
        mic: AudioInput,
        out: AudioOutput | None,
        log: Log,
        changed: Callable[[], None],
        show: Callable[[], None],
        card_pending: Callable[[], bool],
        settings: VoiceSettings,
        speech: bool = True,
        partial_s: float = PARTIAL_S,
        cap_s: float = CAPTURE_CAP_S,
    ):
        self._mic, self._out, self._log = mic, out, log
        self._changed, self._show, self._card_pending = changed, show, card_pending
        self.settings = settings
        self.speech = speech
        self._partial_s, self._cap_s = partial_s, cap_s
        self.talk_key = ""  # The key that Zoro set on this desktop (D226).
        # D231: true when the widget shows this conversation, so the window stays where it is.
        self.elsewhere: Callable[[], bool] = lambda: False
        self._lock = threading.RLock()
        self._stt: SpeechToText | None = None
        self._tts: TextToSpeech | None = None
        self._available = False
        self._notice: str | None = "Loading voice models"
        self._muted = False
        self._capture: Capture | None = None
        self._generation = 0
        self._decoding = False
        self._partial = ""
        # D120.1: the newest pause decode (generation, speech end in seconds, transcript).
        self._pause: tuple[int, float, Transcript] | None = None
        self._kept: tuple[int, int, Transcript] | None = None  # D229: the parts before a pause.
        self._heard: dict[str, Any] | None = None
        self._finals = 0
        self._released_at = 0.0
        self._closed = False
        self._decoder = _Worker("zoro-stt", log)
        self._held = threading.Condition(self._lock)
        self.final_ms: deque[float] = deque(maxlen=_TIMES)  # Release to final transcript.
        self._speech_generation = 0
        self._reply: _Answer | None = None  # D161: being written and spoken now.
        self._reply_grew = threading.Condition(self._lock)
        self.first_word_ms: deque[float] = deque(maxlen=_TIMES)  # Release to the first sound.
        self._waiting_since: float | None = None
        self._speaking = False
        self._output = threading.Lock()  # Orders play() against stop() on the device.
        self._speaker = _Worker("zoro-tts", log)
        self._mic_lock = threading.Lock()
        self._mic_owner: str | None = None  # None, "capture" or "wake".
        self._wake: WakeDetector | None = None
        self._wake_on = False
        self._armed = False
        self._arm_generation = 0
        self._running = False
        self._card = False
        self._control = _Worker("zoro-voice", log)
        self._frames = _Worker("zoro-wake", log, frames=True)
        self._rearm_queued = False
        self.wake_no_speech_s = WAKE_NO_SPEECH_S
        self._loader: threading.Thread | None = None
        self._level = 0.0  # Display only (D76): the real microphone level while listening.
        self._level_at = 0.0
        self._speech: dict[str, Any] | None = None  # Envelope of the sentence being played.
        self._speech_id = 0
        self._speech_at = 0.0
        self._over: TalkOver | None = None
        self._over_for = -1  # The answer the microphone was opened for.

    # Loader thread.

    @property
    def closed(self) -> bool:
        """The loader's cancellation signal (D36): once True, nothing more is installed."""
        with self._lock:
            return self._closed

    def track_loader(self, thread: threading.Thread) -> None:
        """The engine loader thread: close() waits for it, boundedly (D36)."""
        with self._lock:
            self._loader = thread

    def ready(
        self, stt: SpeechToText, tts: TextToSpeech | None, *, notice: str | None = None
    ) -> None:
        if self.closed:
            return  # Before any device work (D36).
        if tts is not None and self._out is not None:
            try:
                self._out.warm()  # The first stop would otherwise take ~600 ms (measured).
            except Exception:  # No speaker, or one that refuses: listening needs none.
                notice = "; ".join(n for n in (notice, NO_SOUND) if n)
        with self._lock:
            if self._closed:
                return  # Closed during the warm-up: install nothing.
            self._stt, self._tts = stt, tts
            self._available, self._notice = True, notice
        self._log.add("voice", f"Voice ready ({stt.device}); {_speak_hint(self.talk_key)}")
        self._changed()

    def wake_ready(self, wake: WakeDetector, over: TalkOver | None = None) -> None:
        with self._lock:
            if self._closed:
                return
            self._wake, self._over = wake, over
        self._log.add("voice", f"Wake word ready: {wake.name}; turn it on in the window")
        self._rearm()

    def wake_unavailable(self, notice: str) -> None:
        with self._lock:
            self._wake_on = False
        self._log.add("wake word", f"Not available: {notice}")
        self._changed()

    def unavailable(self, notice: str) -> None:
        with self._lock:
            self._available, self._notice = False, notice
        self._log.add("voice off", notice)
        self._changed()

    # Any thread.

    def view(self) -> dict[str, Any]:
        with self._lock:
            if self._muted:
                mic = "muted"
            elif self._capture is not None:
                mic = "listening"
            elif self._armed:
                mic = "wake word armed"
            else:
                mic = "off"
            return {
                "available": self._available,
                "mic": mic,
                "notice": self._notice,
                "decoding": self._decoding,
                "muted": self._muted,
                "speaking": self._speaking,
                "partial": self._partial,
                "final": dict(self._heard) if self._heard is not None else None,
                "wake": self._wake_on,
                "wake_available": self._wake is not None,
                "level": self._level if self._capture is not None else 0.0,
                "speech": dict(self._speech) if self._speaking and self._speech else None,
            }

    def set_muted(self, on: bool) -> None:
        self._control.submit(lambda: self._set_muted(on))

    def _set_muted(self, on: bool) -> None:
        with self._lock:
            if self._muted == on:
                return
            self._muted = on
            capture = self._capture
        if on and capture is not None:
            self._end_capture(self._generation, discard=True)
        self._log.add("microphone", "Muted" if on else "Unmuted")
        self._rearm()
        self._changed()

    def set_wake(self, on: bool) -> None:
        """The window toggle or --wake (D33). Off by default."""
        self._control.submit(lambda: self._set_wake(on))

    def _set_wake(self, on: bool) -> None:
        with self._lock:
            if on and self._available and self._wake is None:
                refusal: str | None = "Wake word is not available; see the activity log"
            else:
                refusal, self._wake_on = None, on
        if refusal is not None:
            self._log.add("refused", refusal)
        else:
            self._log.add("wake word", "On; armed while Zoro is idle" if on else "Off")
            self._rearm()
        self._changed()

    def observe(self, *, running: bool, card: bool) -> None:
        """The shell's state, on every publish: the wake word is armed only while idle."""
        with self._lock:  # Only flags change here; the microphone moves on the worker.
            if (self._running, self._card) == (running, card):
                return
            self._running, self._card = running, card
        self._rearm()

    def idle(self, timeout: float) -> bool:
        workers = (self._control, self._frames, self._decoder, self._speaker, self._control)
        return all(worker.idle(timeout) for worker in workers)

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._generation += 1
            self._arm_generation += 1
            self._capture, self._armed = None, False
        self._quiet()
        with self._mic_lock:
            self._mic.close()
            self._mic_owner = None
        with self._lock:
            loader = self._loader
        if loader is not None and loader is not threading.current_thread():
            loader.join(LOADER_JOIN_S)  # It sees `closed` between its steps and stops.
            if loader.is_alive():
                self._log.add("voice", f"{loader.name} is still loading; its engines are dropped")
        stopped = {
            worker.name: worker.close(WORKER_JOIN_S)
            for worker in (self._control, self._frames, self._decoder, self._speaker)
        }
        # Release an engine only when every worker that uses it has stopped (D37). The decoder
        # uses the speech-to-text engine, the speaker the voice, the wake worker and the
        # control worker the wake detector. Muting and turning the wake word off never get here.
        with self._lock:
            if stopped["zoro-stt"]:
                self._stt = None
            if stopped["zoro-tts"]:
                self._tts = None
            if stopped["zoro-wake"] and stopped["zoro-voice"]:
                self._wake = None
        for name, done in stopped.items():
            if not done:
                self._log.add("voice", f"{name} did not stop in time; its engine stays loaded")
        self._changed()

    # Spoken replies (D31).

    def say(self, text: str) -> None:
        """Speak text, replacing anything being spoken. Returns at once."""
        parts = sentences(text, self.settings.first_phrase_words)
        with self._lock:
            tts = self._tts
            if not self.speech or self._out is None or tts is None or self._closed or not parts:
                return
        self._quiet()
        with self._lock:
            generation = self._speech_generation
        self._speaker.submit(lambda: self._speak(generation, tts, iter(parts)))

    def on_writing(self, text: str) -> None:
        """The answer so far (D161). It is not checked yet: `on_withdrawn` may follow."""
        self._control.submit(lambda: self._on_writing(text))

    def _on_writing(self, text: str) -> None:
        with self._lock:
            tts, answer = self._tts, self._reply
            if not self.speech or self._out is None or tts is None or self._closed or self._card:
                return
            if answer is not None:
                answer.write(text)
                self._reply_grew.notify_all()
                return
            answer = _Answer()
            answer.write(text)
            if not answer.parts:
                return
        self._quiet()
        with self._lock:
            self._reply, generation = answer, self._speech_generation
        parts = self._written(generation, answer)
        self._speaker.submit(lambda: self._speak(generation, tts, parts))

    def _written(self, generation: int, answer: _Answer) -> Iterator[str]:
        while True:
            with self._lock:
                while not answer.parts and not answer.ended:
                    if generation != self._speech_generation or self._closed:
                        return
                    self._reply_grew.wait(1.0)
                if not answer.parts or generation != self._speech_generation:
                    return
                part = answer.parts.popleft()
            yield part

    def on_withdrawn(self) -> None:
        """Zoro's checks refused the answer that was being written: stop, and say so."""
        self._control.submit(self._on_withdrawn)

    def _on_withdrawn(self) -> None:
        with self._lock:
            begun = self._reply is not None
        if begun:
            self.say(AGAIN_PHRASE)

    def quiet(self) -> None:
        """Esc or a hidden window (from the loop): stop speaking on the worker (D31)."""
        self._control.submit(self._quiet)

    def _quiet(self) -> None:
        """Stop speaking now: push-to-talk calls this on the hotkey thread (D30, D31)."""
        with self._lock:
            self._speech_generation += 1
            self._reply = None
            self._reply_grew.notify_all()
            was = self._speaking
            self._speaking = False
        if self._out is not None:
            with self._output:
                self._out.stop()
        if was:
            self._rearm()
            self._changed()

    def on_card(self) -> None:
        """An approval card appeared: stop speech, drop any capture, say so (D31, D32)."""
        self._control.submit(self._on_card)

    def _on_card(self) -> None:
        self._quiet()
        with self._lock:
            generation, capturing = self._generation, self._capture is not None
        if capturing:
            self._end_capture(generation, discard=True)
            self._log.add("listening", "Stopped: approval needed, use the keyboard")
        self.say(APPROVAL_PHRASE)

    def on_take_over(self) -> None:
        self._control.submit(lambda: self.say(CONTROL_PHRASE))

    def on_result(self, status: str, text: str) -> None:
        self._control.submit(lambda: self._on_result(status, text))

    def _on_result(self, status: str, text: str) -> None:
        with self._lock:
            answer, self._reply = self._reply, None
            going_on = status == "completed" and answer is not None and answer.end(text)
            self._reply_grew.notify_all()
        if going_on:
            return
        if status == "completed":
            self.say(answer_text(text))
        elif status != "cancelled":
            self.say(FAILED_PHRASE)
        else:
            self._quiet()

    # Hotkey thread (D30).

    def press(self, *, ends: bool = False) -> None:
        """`ends`: a click began it, so a long pause ends it too. A held key ends it itself."""
        self._quiet()  # First, before anything that can wait (D30).
        cap = TALK_CAP_S if ends and getattr(self._stt, "follows", False) else self._cap_s
        with self._mic_lock:
            with self._lock:
                if self._closed or self._capture is not None:
                    return
                refusal = self._refusal()
                if refusal is None:
                    generation, capture = self._begin_capture(cap)
            if refusal is None:
                self._open_capture(generation)  # Replaces any wake-word stream.
        if refusal is not None:
            self._show()  # The window says why (muted, voice off, a pending card).
            self._log.add("refused", refusal)
            if refusal == APPROVAL_PHRASE:
                self.say(APPROVAL_PHRASE)
            self._changed()
            return
        if not self.elsewhere():
            self._show()
        self._log.add("listening", _finish_hint(self.talk_key))
        self._decoder.submit(lambda: self._partials(generation, capture, ends=ends))
        self._changed()

    def talk(self) -> None:
        """One button or key that starts listening and, pressed again, ends it."""
        with self._lock:
            listening = self._capture is not None
        if listening:
            self.release()
        else:
            self.press(ends=True)

    def release(self) -> None:
        with self._lock:
            generation = self._generation
            if self._capture is None:
                return
        self._end_capture(generation)

    def discard(self) -> None:
        """Stop listening and forget what was said: the person closed the widget."""
        with self._lock:
            generation = self._generation
        self._end_capture(generation, discard=True)

    # Internals.

    def _begin_capture(self, cap_s: float, before: bytes = b"") -> tuple[int, Capture]:
        """Under _lock: a new utterance; the wake word stops listening."""
        self._generation += 1
        self._arm_generation += 1
        self._armed = False
        self._capture = Capture(cap_s, before)
        self._partial = ""
        return self._generation, self._capture

    def _open_capture(self, generation: int) -> None:
        """Under _mic_lock."""
        self._mic.open(lambda chunk: self._on_chunk(generation, chunk))
        self._mic_owner = "capture"

    def _rearm(self) -> None:
        with self._lock:
            if self._rearm_queued:
                return  # One queued check sees the latest state.
            self._rearm_queued = True
        self._control.submit(self._arm_or_disarm)

    def _arm_or_disarm(self) -> None:
        """On the control worker: open the wake-word stream only while Zoro is idle (D33)."""
        with self._lock:
            self._rearm_queued = False
        self._listen_over()
        with self._mic_lock:
            with self._lock:
                want = (
                    self._wake_on
                    and self._wake is not None
                    and self._available
                    and not self._closed
                    and not self._muted
                    and self._capture is None
                    and not self._decoding
                    and not self._speaking
                    and not self._running
                    and not self._card
                )
                if want == self._armed:
                    return
                self._armed = want
                self._arm_generation += 1
                generation, wake = self._arm_generation, self._wake
            if want and self._mic_owner != "capture":
                assert wake is not None
                wake.reset()
                self._mic.open(lambda chunk: self._wake_chunk(generation, chunk))
                self._mic_owner = "wake"
            elif not want and self._mic_owner == "wake":
                self._mic.close()
                self._mic_owner = None
        self._changed()

    def _listen_over(self) -> None:
        """While Zoro speaks and the person chose hands-free listening: stop when they talk
        (D162). It only stops the speech; nothing they say then is used."""
        with self._mic_lock:
            with self._lock:
                want = (
                    self._speaking
                    and self._wake_on
                    and self._over is not None
                    and not self._closed
                    and not self._muted
                    and not self._card
                    and self._capture is None
                )
                generation = self._speech_generation
            fresh = self._mic_owner != "over" or self._over_for != generation
            if want and fresh and self._mic_owner != "capture":
                self._mic.open(lambda chunk: self._over_chunk(generation, chunk))
                self._mic_owner, self._over_for = "over", generation
            elif not want and self._mic_owner == "over":
                self._mic.close()
                self._mic_owner = None

    def _over_chunk(self, generation: int, chunk: bytes) -> bool:
        if generation != self._speech_generation:
            return False
        self._frames.submit(lambda: self._over_heard(generation, chunk, self._played()))
        return True

    def _over_heard(self, generation: int, chunk: bytes, played: float) -> None:
        over = self._over
        if generation != self._speech_generation or over is None:
            return
        if over.heard(chunk, played):
            self._log.add("voice", "You started talking, so I stopped")
            self._control.submit(self._quiet)

    def _played(self) -> float:
        """The loudest thing played in the last 0.4 s, as an RMS of 16-bit samples."""
        with self._lock:
            levels = self._speech["levels"] if self._speech else []
            at = int((time.perf_counter() - self._speech_at) * 1000 / ENVELOPE_FRAME_MS)
        loudest = max(levels[max(0, at - 8) : at + 2], default=0.0)
        return loudest * loudest / 1.8 * 32768  # The inverse of audio.level().

    def _wake_chunk(self, generation: int, chunk: bytes) -> bool:
        """PortAudio thread: hand the frame on; never block here."""
        if generation != self._arm_generation:
            return False
        self._frames.submit(lambda: self._detect(generation, chunk))
        return True

    def _detect(self, generation: int, chunk: bytes) -> None:
        wake = self._wake
        if generation != self._arm_generation or wake is None:
            return
        if wake.detect(chunk):
            self._control.submit(lambda: self._woken(generation, wake.heard()))

    def _woken(self, generation: int, before: bytes = b"") -> None:
        """The wake word: a short tone, then capture until 1.0 s of silence (D33). `before` is the
        sentence so far when the person talks on: "Hello Zoro, open the weather" (D160)."""
        with self._mic_lock:
            with self._lock:
                if generation != self._arm_generation or not self._armed:
                    return
                if self._refusal() is not None or self._card_pending():
                    return
                talk, capture = self._begin_capture(WAKE_CAP_S, before)
            self._open_capture(talk)
        if not self.elsewhere():
            self._show()
        self._log.add("wake word", "Heard; say the command, then pause")
        # No tone into the middle of a sentence.
        if self.speech and self._out is not None and not before:
            with self._output:
                self._sound(tone(), SAMPLE_RATE, lambda: None)
        self._decoder.submit(lambda: self._partials(talk, capture, wake=True))
        self._changed()

    def _refusal(self) -> str | None:
        if not self._available:
            return self._notice or "Voice is off"
        if self._muted:
            return "Microphone is muted; unmute it in the window"
        if self._card_pending():
            return APPROVAL_PHRASE  # Voice never answers a card (D32, rule 15).
        return None

    def _on_chunk(self, generation: int, chunk: bytes) -> bool:
        with self._lock:
            capture = self._capture if generation == self._generation else None
        if capture is None:
            return False
        if capture.add(chunk):
            value, now, notify = level(chunk), time.perf_counter(), False
            with self._lock:
                if (
                    self._capture is capture
                    and value != self._level
                    and now - self._level_at >= LEVEL_NOTIFY_S
                ):
                    self._level, self._level_at, notify = value, now, True
            if notify:
                self._changed()
            return True
        self._log.add("listening", f"Capture cut at {capture.seconds:.0f} s")
        self._end_capture(generation, in_callback=True)
        return False

    def _end_capture(
        self, generation: int, *, discard: bool = False, in_callback: bool = False
    ) -> None:
        """Stop listening. From the audio callback the stream stops itself and is closed on
        the worker, because PortAudio cannot close a stream inside its own callback."""
        with self._lock:
            capture = self._capture
            if generation != self._generation or capture is None:
                return
            self._capture = None
            self._partial = ""
            self._level = 0.0
            self._released_at = time.perf_counter()
            if not discard:
                self._decoding = True
            self._held.notify_all()
        if in_callback:
            self._decoder.submit(self._close_capture)
        else:
            self._close_capture()
        self._changed()
        if not discard:
            self._decoder.submit(lambda: self._final(generation, capture))
        else:
            self._rearm()

    def _close_capture(self) -> None:
        with self._mic_lock:
            if self._mic_owner == "capture":
                self._mic.close()
                self._mic_owner = None

    def _sound(self, pcm: bytes, rate: int, on_done: Callable[[], None]) -> bool:
        """False: the speaker is gone. What Zoro says stands in the window as well."""
        assert self._out is not None
        try:
            self._out.play(pcm, rate, on_done)
        except Exception:
            self._log.add("voice", NO_SOUND)
            return False
        return True

    def _speak(self, generation: int, tts: TextToSpeech, parts: Iterator[str]) -> None:
        """Synthesize the next sentence while the current one plays."""
        parts = (words for words in map(plain, parts) if words)
        first = next(parts, None)
        pcm = tts.synthesize(first) if first is not None else b""
        while first is not None:
            done = threading.Event()
            with self._output:
                with self._lock:
                    if generation != self._speech_generation:
                        return
                    started, self._speaking = not self._speaking, True
                    self._speech_id += 1
                    self._speech = {
                        "id": self._speech_id,
                        "frame_ms": ENVELOPE_FRAME_MS,
                        "levels": envelope(pcm, tts.rate),
                    }
                    self._speech_at = time.perf_counter()
                    if self._waiting_since is not None:
                        waited = time.perf_counter() - self._waiting_since
                        self.first_word_ms.append(waited * 1000)
                        self._waiting_since = None
                played = self._sound(pcm, tts.rate, done.set)
            if not played:
                break
            if started:
                self._rearm()  # The wake word is muted while Zoro speaks (D33).
            self._changed()
            first = next(parts, None)
            following = tts.synthesize(first) if first is not None else b""
            done.wait(len(pcm) / (2 * tts.rate) + _PLAY_MARGIN_S)
            pcm = following
        with self._lock:
            if generation != self._speech_generation:
                return
            self._speaking, self._speech = False, None
        self._rearm()
        self._changed()

    def _live(self, generation: int, capture: Capture) -> bool:
        return generation == self._generation and self._capture is capture

    def _partials(
        self, generation: int, capture: Capture, *, wake: bool = False, ends: bool = False
    ) -> None:
        """Re-decode the growing buffer while listening; one decode at a time, stale ones
        dropped. After the wake word, Silero VAD also ends the capture after 1.0 s of silence.
        On the CPU a decode takes longer than the interval, so there are no live partials."""
        stt = self._stt
        if stt is not None and getattr(stt, "follows", False):
            self._follow(generation, capture, stt, ends or wake, wake)
            return
        if stt is not None and self.settings.vad_partials and not wake:
            self._pause_decodes(generation, capture, stt)
            return
        live = stt is not None and stt.device != "cpu"
        if not live and not wake:
            return  # Push-to-talk on the CPU: only the final decode, after release.
        began = time.perf_counter()
        next_at, check_at = began + self._partial_s, began + _VAD_STEP_S
        while stt is not None:
            until = min(next_at, check_at) if wake else next_at
            with self._lock:
                while self._live(generation, capture) and time.perf_counter() < until:
                    self._held.wait(until - time.perf_counter())
                if not self._live(generation, capture):
                    return
            now = time.perf_counter()
            if wake and now >= check_at:
                silence = stt.trailing_silence(capture.pcm()[capture.before :])
                patience = 1.5 if capture.before else self.wake_no_speech_s
                if silence is None and now - began >= patience and capture.before:
                    self._end_capture(generation)  # All of it was said before the capture began.
                    return
                if silence is None and now - began >= patience:
                    self._log.add("heard", "Nothing heard after the wake word; nothing was sent")
                    self._end_capture(generation, discard=True)
                    return
                if silence is not None and silence >= WAKE_SILENCE_S:
                    self._end_capture(generation)
                    return
                check_at = time.perf_counter() + _VAD_STEP_S
            if not live:
                next_at = now + self._partial_s  # Only the silence checks run.
                continue
            if now < next_at:
                continue
            if capture.seconds >= MIN_SPEECH_S:
                text = stt.transcribe(capture.pcm(), partial=True).text
                with self._lock:
                    if not self._live(generation, capture):
                        return  # Released meanwhile: this partial is stale.
                    self._partial = text
                self._changed()
            # The pause is counted from the end of a decode, so the GPU is idle part of the
            # time and a release rarely waits for a whole partial (measured, M7).
            next_at = time.perf_counter() + self._partial_s

    def _follow(
        self, generation: int, capture: Capture, stt: SpeechToText, ends: bool, wake: bool
    ) -> None:
        """D229, for an engine that is fast on every computer. The words appear while the person
        speaks; at each pause they are decoded once more and kept, so the end has nothing left to
        do; and a pause ends the sentence only when it is longer than thinking takes."""
        began = time.perf_counter()
        decoded_end, next_at, text = 0.0, began + self._partial_s, ""
        while True:
            until = time.perf_counter() + min(_VAD_STEP_S, self._partial_s)
            with self._lock:
                while self._live(generation, capture) and time.perf_counter() < until:
                    self._held.wait(until - time.perf_counter())
                if not self._live(generation, capture):
                    return
                kept = self._kept_part(generation)
            now, pcm = time.perf_counter(), capture.pcm()
            rest = pcm[kept[0] :]
            silence = stt.trailing_silence(rest)
            if silence is None:
                if not text and ends and now - began >= self._patience(wake):
                    self._log.add("heard", "Nothing heard; nothing was sent")
                    return self._end_capture(generation, discard=True)
                if not text:
                    continue
                silence = len(rest) / BYTES_PER_SECOND
            end = len(pcm) / BYTES_PER_SECOND - silence
            enough = len(rest) > MIN_SPEECH_S * BYTES_PER_SECOND
            fresh = enough and end > decoded_end + _REUSE_SLACK_S
            paused = silence >= PAUSE_S
            if fresh and (paused or now >= next_at):
                part = stt.transcribe(rest, partial=not paused)
                whole = _joined(kept[1], part)
                text = self._meant(whole.text, capture, stt, pcm)
                with self._lock:
                    if paused:  # Kept even if released meanwhile; `_reusable` checks it.
                        decoded_end, self._pause = end, (generation, end, whole)
                        if len(rest) > PART_S * BYTES_PER_SECOND:
                            self._kept = (generation, len(pcm), whole)
                    if not self._live(generation, capture):
                        return
                    self._partial = text
                next_at = time.perf_counter() + self._partial_s
                self._changed()
            if not ends or not paused:
                continue
            if not text:  # A cough, a door, or only "Hello Zoro" so far.
                if now - began >= self._patience(wake):
                    self._log.add("heard", "Nothing heard; nothing was sent")
                    return self._end_capture(generation, discard=True)
                continue
            over = text.rstrip().endswith((".", "?", "!", "\u2026")) and not goes_on(text)
            if silence >= (END_S if over else THINK_S):
                return self._end_capture(generation)

    def _patience(self, wake: bool) -> float:
        return self.wake_no_speech_s if wake else NO_SPEECH_S

    def _kept_part(self, generation: int) -> tuple[int, Transcript | None]:
        """Under _lock: how many bytes are done with, and what they said."""
        if self._kept is None or self._kept[0] != generation:
            return 0, None
        return self._kept[1], self._kept[2]

    @staticmethod
    def _meant(text: str, capture: Capture, stt: SpeechToText, pcm: bytes) -> str:
        """The request in what was written down; empty when it was only a sound."""
        text = tidy(without_phrase(text) if capture.before else text)
        return "" if only_noise(text, lambda: stt.speech_s(pcm)) else text

    def _pause_decodes(self, generation: int, capture: Capture, stt: SpeechToText) -> None:
        """D120.1 (off by default): no timer partials. Every 250 ms Silero VAD looks at the
        buffer; after new speech followed by a pause, one decode runs at final quality, so the
        release usually has nothing left to decode. On the CPU only the small model does this."""
        if stt.device == "cpu" and not getattr(stt, "small", False):
            return
        decoded_end = 0.0
        while True:
            until = time.perf_counter() + _VAD_STEP_S
            with self._lock:
                while self._live(generation, capture) and time.perf_counter() < until:
                    self._held.wait(until - time.perf_counter())
                if not self._live(generation, capture):
                    return
            pcm = capture.pcm()
            silence = stt.trailing_silence(pcm)
            if silence is None or silence < PAUSE_S:
                continue
            speech_end = len(pcm) / BYTES_PER_SECOND - silence
            if speech_end < MIN_SPEECH_S or speech_end <= decoded_end + _REUSE_SLACK_S:
                continue
            transcript = stt.transcribe(pcm, partial=False)
            decoded_end = speech_end
            with self._lock:
                # Kept even if released meanwhile: the final runs next on this worker and
                # reuses it only if nothing was said after the decoded audio.
                self._pause = (generation, speech_end, transcript)
                if not self._live(generation, capture):
                    return
                self._partial = transcript.text
            self._changed()

    def _reusable(self, generation: int, capture: Capture, stt: SpeechToText) -> Transcript | None:
        """The pause decode, if the whole capture has no speech after the audio it decoded."""
        with self._lock:
            stored, self._pause = self._pause, None
            done = self._kept_part(generation)[0]
        if stored is None or stored[0] != generation:
            return None
        pcm = capture.pcm()
        silence = stt.trailing_silence(pcm[done:])
        if silence is None:
            return stored[2] if done else None  # Quiet since the last part.
        if len(pcm) / BYTES_PER_SECOND - silence > stored[1] + _REUSE_SLACK_S:
            return None  # More speech came after the pause: never a stale transcript.
        return stored[2]

    def _doubt(self, stt: SpeechToText) -> float:
        """Below this certainty the words are shown and read back, and not sent (D32)."""
        chosen = self.settings.readback_logprob
        return chosen if chosen is not None else float(getattr(stt, "doubt", READBACK_LOGPROB))

    def _final(self, generation: int, capture: Capture) -> None:
        stt = self._stt
        try:
            if stt is None or capture.seconds < MIN_SPEECH_S:
                self._log.add("heard", "Too short; nothing was sent")
                return
            follows = getattr(stt, "follows", False)
            reuse = follows or self.settings.vad_partials
            transcript = self._reusable(generation, capture, stt) if reuse else None
            if transcript is None:
                with self._lock:
                    done, before = self._kept_part(generation)
                rest = stt.transcribe(capture.pcm()[done:], partial=False)
                transcript = _joined(before, rest)
            self.final_ms.append((time.perf_counter() - self._released_at) * 1000)
            meant = self._meant(transcript.text, capture, stt, capture.pcm())
            transcript = replace(transcript, text=meant)
            if not transcript.text:
                self._log.add("heard", "Nothing heard; nothing was sent")
                return
            confident = transcript.avg_logprob >= self._doubt(stt) and transcript.words >= MIN_WORDS
            with self._lock:
                if generation != self._generation or self._closed:
                    return
                self._finals += 1
                self._waiting_since = self._released_at
                self._heard = {
                    "id": self._finals,
                    "text": transcript.text,
                    "confident": confident,
                    "cut": capture.cut,
                }
            suffix = "" if confident else " (check the text, then press Enter)"
            self._log.add("heard", transcript.text + suffix)
            if not confident:
                self.say(transcript.text)  # Read back; nothing is sent until Enter (D32).
        finally:
            with self._lock:
                self._decoding = False
            self._rearm()
            self._changed()
