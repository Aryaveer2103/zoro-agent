""" "Hello Zoro" without a trained wake word model (D160).

Three gates, each cheaper than the next: loudness (almost free, runs always), speech or not
(Silero, only when something is loud), and a small Whisper model (only at the start of something
that was said). The last one is asked how likely the phrase is, because a made-up name is written
in many ways. Everything stays in memory on this computer: at most three seconds, never a file."""

import math
import re
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any, Protocol

SAMPLE_RATE = 16_000
_KEEP = 3 * SAMPLE_RATE * 2  # Bytes of the utterance that are looked at.
_BEFORE = SAMPLE_RATE * 2 * 3 // 10  # The softly spoken start of the first word.
_MIN_S, _PAUSE_S, _GIVE_UP_S = 0.3, 0.24, 2.3
_CHECKS_S = (1.0, 1.4, 1.8, 2.2)  # In the middle of a sentence: "Hello Zoro, open the ...".
_QUIET_LEVEL = 90.0  # RMS of 16-bit samples; a silent room is well below.
_ABOVE_NOISE = 2.0
_WINDOW_S = 5  # Whisper is given this much, not its usual 30 s: about ten times faster.
SPELLINGS = (" Hello, Zoro", " Hello Zaro")  # The second only when the first is close.
_CLOSE = -5.0
_PHRASE = re.compile(
    r"^\W*(?:hello|hallo|hullo|yellow)\W+[zs]\w{0,4}r\w{0,3}\b[\W_]*", re.IGNORECASE
)


def without_phrase(text: str) -> str:
    """The command in "Hello Zoro, open the weather"."""
    rest = _PHRASE.sub("", text, count=1)
    return rest[:1].upper() + rest[1:]


def threshold(sensitivity: float) -> float:
    """Higher sensitivity, less certainty needed (mean log-probability per word piece)."""
    return round(-2.0 - 2.0 * sensitivity, 6)


class Ears(Protocol):
    def speech(self, pcm: bytes) -> bool: ...
    def phrase(self, pcm: bytes) -> float: ...


def _rms(pcm: bytes) -> float:
    samples = memoryview(pcm[: len(pcm) // 2 * 2]).cast("h")[::4]
    return math.sqrt(sum(x * x for x in samples) / len(samples)) if len(samples) else 0.0


class HelloZoro:
    name = "Hello Zoro"

    def __init__(self, ears: Ears, *, sensitivity: float = 0.5):
        self._ears, self._needed = ears, threshold(sensitivity)
        self._noise = 0.0
        self.checks = 0  # For measuring: how often the model was asked.
        self.reset()

    def reset(self) -> None:
        self._recent = bytearray()
        self._said: bytearray | None = None  # The utterance; None between two.
        self._silent_s, self._ignored, self._next = 0.0, False, 0
        self._spoken = b""

    def heard(self) -> bytes:
        """What was said since the phrase began, when the person is still talking; else nothing."""
        return self._spoken

    def detect(self, pcm: bytes) -> bool:
        seconds = len(pcm) / (2 * SAMPLE_RATE)
        level = _rms(pcm)
        loud = self._loud(level)
        self._recent += pcm
        del self._recent[: max(0, len(self._recent) - SAMPLE_RATE)]  # Half a second.
        if self._said is None:
            if not loud or not self._ears.speech(bytes(self._recent)):
                self._settle(level, seconds)
                return False
            self._said = bytearray(self._recent[-_BEFORE - len(pcm) :])
            self._silent_s, self._ignored, self._next = 0.0, False, 0
            return False
        talking = loud and self._ears.speech(bytes(self._recent))
        if not talking:
            self._settle(level, seconds)
        self._silent_s = 0.0 if talking else self._silent_s + seconds
        if not self._ignored:
            self._said += pcm
        length = (len(self._said) - _BEFORE) / (2 * SAMPLE_RATE)  # Since the voice began.
        paused = self._silent_s >= _PAUSE_S
        hit = False
        if not self._ignored:
            due = self._next < len(_CHECKS_S) and length >= _CHECKS_S[self._next]
            if (paused and length - self._silent_s >= _MIN_S) or (talking and due):
                self._next += due
                self.checks += 1
                hit = self._ears.phrase(bytes(self._said[:_KEEP])) >= self._needed
            if hit:
                self._spoken = b"" if paused else bytes(self._said)
            # Heard, or it began with something else: wait for the next pause.
            self._ignored = hit or length >= _GIVE_UP_S
        if paused:
            self._said = None
        return hit

    def _loud(self, level: float) -> bool:
        above = 1.0 if self._said is not None else _ABOVE_NOISE
        return level > max(_QUIET_LEVEL, above * self._noise)

    def _settle(self, level: float, seconds: float) -> None:
        """What is not speech is the room: a fan or music becomes the new quiet in about 5 s."""
        share = 1.0 if level < self._noise else min(1.0, seconds / 5)
        self._noise += (level - self._noise) * share


class SmallEars:
    """Silero (inside faster-whisper) and Whisper tiny.en, both on the CPU."""

    def __init__(self, folder: Path, *, threads: int = 2, spellings: Iterable[str] = SPELLINGS):
        import ctranslate2
        from faster_whisper import WhisperModel
        from faster_whisper.vad import get_vad_model

        self._speech: Callable[[Any], Any] = get_vad_model()
        whisper = WhisperModel(str(folder), device="cpu", compute_type="int8", cpu_threads=threads)
        self._model, self._features = whisper.model, whisper.feature_extractor
        self._view = ctranslate2.StorageView.from_array
        tokens = whisper.hf_tokenizer
        self._start = [
            tokens.token_to_id(name) for name in ("<|startoftranscript|>", "<|notimestamps|>")
        ]
        self._spellings = [tokens.encode(s, add_special_tokens=False).ids for s in spellings]

    def speech(self, pcm: bytes) -> bool:
        audio = _floats(pcm)
        frames = min(len(audio) // 512, 10)  # The last third of a second.
        if not frames:
            return False
        likely = self._speech(audio[-frames * 512 :]).ravel()
        return bool(likely[-3:].max() > 0.5)

    def phrase(self, pcm: bytes) -> float:
        import numpy as np

        audio = np.zeros(_WINDOW_S * SAMPLE_RATE, np.float32)
        said = _floats(pcm)[: len(audio)]
        audio[: len(said)] = said
        features = self._features(audio, padding=0)[:, : _WINDOW_S * 100]
        encoded = self._model.encode(self._view(np.ascontiguousarray(features[None], np.float32)))
        best = -math.inf
        for ids in self._spellings:
            found = self._model.align(
                encoded, self._start, [ids], [_WINDOW_S * 25], median_filter_width=1
            )[0].text_token_probs
            best = max(best, sum(math.log(max(p, 1e-9)) for p in found) / len(found))
            if best < _CLOSE:
                break
        return best


def _floats(pcm: bytes) -> Any:
    import numpy as np

    return np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
