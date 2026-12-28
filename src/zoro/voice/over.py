"""Did the person start talking while Zoro speaks (D162)?

The microphone also hears Zoro through the loudspeaker. How loud that echo is, is learned from what
is being played; only speech clearly above it, for a quarter of a second, counts. With loud
speakers next to the microphone a quiet voice is missed: the key and Esc always work."""

from collections import deque
from collections.abc import Callable

from zoro.voice.wake import _rms

_ROOM = 180.0  # RMS of 16-bit samples: below this nobody is talking to the laptop.
_ABOVE = 3.0  # Times louder than the echo.
_LEARN = 8  # Chunks (0.6 s) of Zoro's own voice before the first decision.
_NEEDED = 3  # Chunks in a row (0.24 s).


class TalkOver:
    def __init__(self, speech: Callable[[bytes], bool]):
        self._speech = speech
        self._ratios: deque[float] = deque(maxlen=50)
        self.restart()

    def restart(self) -> None:
        """A new sentence or answer. What was learned about the echo stays."""
        self._row = 0
        self._recent = bytearray()

    def heard(self, chunk: bytes, played: float) -> bool:
        """`played`: the loudest RMS Zoro played in the last moments, on the same scale."""
        level = _rms(chunk)
        self._recent += chunk
        del self._recent[: max(0, len(self._recent) - 16_000)]
        learned = len(self._ratios) >= _LEARN
        ratio = level / played if played > 300 else None
        echo = self._echo()
        if not learned or level <= max(_ROOM, _ABOVE * echo * played):
            if ratio is not None:
                self._ratios.append(ratio)
            self._row = 0
            return False
        self._row = self._row + 1 if self._speech(bytes(self._recent)) else 0
        return self._row >= _NEEDED

    def _echo(self) -> float:
        ordered = sorted(self._ratios)
        return ordered[len(ordered) * 9 // 10] if ordered else 0.0
