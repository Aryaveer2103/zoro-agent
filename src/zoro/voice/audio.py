"""Microphone and speaker through sounddevice (PortAudio), and the capture buffer (D28, D30).

Audio is PCM16 mono bytes. Capture stays in memory and is capped; nothing here writes a file.
sounddevice is imported when a device is opened, never at import time."""

import math
import struct
import threading
from collections.abc import Callable
from typing import Any, Protocol

SAMPLE_RATE = 16_000
BYTES_PER_SECOND = SAMPLE_RATE * 2
CHUNK_SAMPLES = 1280  # 80 ms.
CAPTURE_CAP_S = 30.0  # Push-to-talk (D30).

OnChunk = Callable[[bytes], bool]  # Return False to stop the stream (the cap is reached).


LEVEL_STEP = 0.05
ENVELOPE_FRAME_MS = 50
ENVELOPE_LIMIT = 600  # 30 s of frames; longer speech keeps its first 30 s.
_SAMPLE_STRIDE = 4  # Every 4th sample: ~0.1 ms per 80 ms chunk in pure Python.


def level(pcm: bytes) -> float:
    """Display level 0..1 of PCM16 audio (RMS on a perceptual square-root curve), quantised."""
    count = len(pcm) // 2
    if count == 0:
        return 0.0
    samples = memoryview(pcm[: count * 2]).cast("h")[::_SAMPLE_STRIDE]
    if not len(samples):
        return 0.0
    rms = math.sqrt(sum(x * x for x in samples) / len(samples)) / 32768
    value = min(1.0, math.sqrt(min(1.0, rms * 1.8)))
    return round(round(value / LEVEL_STEP) * LEVEL_STEP, 2)


def envelope(pcm: bytes, rate: int) -> list[float]:
    """Levels of PCM16 speech in 50 ms frames, capped at ENVELOPE_LIMIT frames."""
    frame = max(2, rate * ENVELOPE_FRAME_MS // 1000 * 2)
    frames: list[float] = []
    for start in range(0, len(pcm) - len(pcm) % 2, frame):
        if len(frames) >= ENVELOPE_LIMIT:
            break
        frames.append(level(pcm[start : start + frame]))
    return frames


class AudioInput(Protocol):
    def open(self, on_chunk: OnChunk) -> None: ...
    def close(self) -> None: ...


class AudioOutput(Protocol):
    def play(self, pcm: bytes, rate: int, on_done: Callable[[], None]) -> None: ...
    def stop(self) -> None: ...
    def warm(self) -> None: ...


class Capture:
    """The growing utterance, at most cap_s seconds. Thread-safe."""

    def __init__(self, cap_s: float = CAPTURE_CAP_S, before: bytes = b""):
        """`before`: the sentence so far, when the wake phrase came at its beginning (D160)."""
        self._limit = int(cap_s * SAMPLE_RATE) * 2
        self._data = bytearray(before[: self._limit])
        self.before = len(self._data)
        self._lock = threading.Lock()
        self.cut = False

    def add(self, chunk: bytes) -> bool:
        """Append; False once the cap is reached (the rest of the chunk is dropped)."""
        with self._lock:
            room = self._limit - len(self._data)
            self._data += chunk[: max(room, 0)]
            if len(chunk) > room:
                self.cut = True
            return not self.cut

    def pcm(self) -> bytes:
        with self._lock:
            return bytes(self._data)

    @property
    def seconds(self) -> float:
        with self._lock:
            return len(self._data) / BYTES_PER_SECOND


def tone(frequency: float = 880.0, seconds: float = 0.12, rate: int = SAMPLE_RATE) -> bytes:
    """A short soft beep with a fade, as PCM16 (the wake-word acknowledgement, D33)."""
    count = int(seconds * rate)
    fade = max(1, count // 6)
    samples = []
    for index in range(count):
        envelope = min(1.0, index / fade, (count - index) / fade)
        samples.append(int(6000 * envelope * math.sin(2 * math.pi * frequency * index / rate)))
    return struct.pack(f"<{count}h", *samples)


class Microphone:
    """The default input device at 16 kHz mono, opened only while listening."""

    def __init__(self) -> None:
        self._stream: Any = None
        self._lock = threading.Lock()

    def open(self, on_chunk: OnChunk) -> None:
        import sounddevice as sd

        def callback(data: Any, frames: int, timing: Any, status: Any) -> None:
            if not on_chunk(bytes(data)):
                raise sd.CallbackStop

        stream = sd.RawInputStream(
            samplerate=SAMPLE_RATE,
            channels=1,
            dtype="int16",
            blocksize=CHUNK_SAMPLES,
            callback=callback,
        )
        with self._lock:
            self._close_locked()
            self._stream = stream
            stream.start()

    def close(self) -> None:
        with self._lock:
            self._close_locked()

    def _close_locked(self) -> None:
        stream, self._stream = self._stream, None
        if stream is not None:
            stream.abort()
            stream.close()


class Speaker:
    """The default output device. play() returns at once; stop() cuts the sound at once."""

    def __init__(self) -> None:
        self._stream: Any = None
        self._lock = threading.Lock()

    def play(self, pcm: bytes, rate: int, on_done: Callable[[], None]) -> None:
        import sounddevice as sd

        data, position = memoryview(pcm), 0

        def callback(out: Any, frames: int, timing: Any, status: Any) -> None:
            nonlocal position
            size = len(out)
            piece = data[position : position + size]
            out[: len(piece)] = piece
            if len(piece) < size:
                out[len(piece) :] = b"\x00" * (size - len(piece))
                raise sd.CallbackStop
            position += size

        stream = sd.RawOutputStream(
            samplerate=rate,
            channels=1,
            dtype="int16",
            callback=callback,
            finished_callback=on_done,
        )
        with self._lock:
            self._stop_locked()
            self._stream = stream
            stream.start()

    def stop(self) -> None:
        with self._lock:
            self._stop_locked()

    def warm(self) -> None:
        """Play and stop 50 ms of silence once: the first abort in a process takes ~600 ms
        on the owner's machine, later ones ~40 ms (measured)."""
        self.play(bytes(1600), SAMPLE_RATE, lambda: None)
        self.stop()

    def _stop_locked(self) -> None:
        stream, self._stream = self._stream, None
        if stream is not None:
            stream.abort()  # Discards what is buffered: silence at once.
            stream.close()
