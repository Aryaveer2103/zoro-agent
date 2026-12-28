"""Regenerate tests/fixtures/voice/*.wav with the Kokoro engine (run zoro-voice-setup first).

uv run --locked python tests/make_voice_fixtures.py
"""

import os
import wave
from pathlib import Path

from zoro.voice.console import disable_console_ctrl_handler

disable_console_ctrl_handler()  # Before any engine library can load (D38).

import numpy as np

from zoro.voice import models
from zoro.voice.engines import KokoroEngine

FIXTURES = Path(__file__).with_name("fixtures") / "voice"
VOICE = "af_heart"
CLIPS = {
    "weather.wav": "Open the weather forecast for Delhi.",
    "five_seconds.wav": (
        "Search for the price of a Raspberry Pi five, then compare it with the second shop."
    ),
    "approve.wav": "Approve the pending action now.",
    "hello_zoro.wav": "Hello Zoro.",
    "hello_zoro_weather.wav": "Hello Zoro, open the weather.",
    "hello_sarah.wav": "Hello Sarah.",
}


def resampled(pcm):
    """24 kHz to 16 kHz: a windowed-sinc low-pass at 8 kHz, then linear interpolation."""
    n = np.arange(-48, 49)
    taps = np.sinc(n * 2 / 3) * np.hamming(len(n))
    smooth = np.convolve(pcm, taps / taps.sum(), mode="same")
    at = np.arange(int(len(pcm) * 2 / 3)) * 1.5
    return np.interp(at, np.arange(len(pcm)), smooth).astype(np.float32)


def main() -> None:
    root = models.model_root()
    engine = KokoroEngine(
        root / models.KOKORO_MODEL, root / models.KOKORO_VOICES, voice=VOICE, speed=1.0
    )
    FIXTURES.mkdir(parents=True, exist_ok=True)
    lines = [
        "Voice test fixtures, generated on 13 Oct and 28 Dec 2026 by tests/make_voice_fixtures.py:",
        f"Kokoro-82M v1.0 int8 (kokoro-onnx 0.6.1, Apache-2.0), voice {VOICE},",
        "24 kHz resampled to 16 kHz mono PCM16 (windowed sinc), 0.3 s silence padding.",
        "",
    ]
    for name, text in CLIPS.items():
        if (FIXTURES / name).exists():  # A recorded fixture never changes under its tests.
            with wave.open(str(FIXTURES / name)) as reader:
                lines.append(f"{name}: {text!r} ({reader.getnframes() / 16000:.2f} s)")
            continue
        pcm = np.frombuffer(engine.synthesize(text), dtype=np.int16).astype(np.float32)
        audio = resampled(pcm)
        pad = np.zeros(int(0.3 * 16000), dtype=np.float32)
        audio = np.clip(np.concatenate([pad, audio, pad]), -32768, 32767).astype(np.int16)
        with wave.open(str(FIXTURES / name), "wb") as writer:
            writer.setnchannels(1)
            writer.setsampwidth(2)
            writer.setframerate(16000)
            writer.writeframes(audio.tobytes())
        lines.append(f"{name}: {text!r} ({len(audio) / 16000:.2f} s)")
    (FIXTURES / "SOURCE.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))


if __name__ == "__main__":
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    main()
