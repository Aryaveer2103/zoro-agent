"""Measure the Phase 4 voice TARGETS on this machine (prints a summary and JSON).

    uv run --locked --with psutil python tests/measure_voice.py targets [--runs 10]
        [--vad-partials] [--cpu-small] [--first-phrase-words N]   (Phase 9.3, D120)
("Hello Zoro" has its own: scripts/measure_wake.py.)

`targets` uses the production controller and engines with the real speaker; the microphone is
replaced by the 5.1 s fixture fed in real time (80 ms chunks), so partial decodes run while the
"key is held" as they do in use. The CPU fallback is measured by loading a second model on the
CPU. The idle figures use the real microphone (wake word armed). Run zoro-voice-setup first.
"""

import argparse
import json
import statistics
import subprocess
import sys
import threading
import time
from pathlib import Path

from zoro.voice.console import disable_console_ctrl_handler

disable_console_ctrl_handler()  # Before any engine library can load (D38).

import psutil
from voice_fakes import FakeMic, FakeUi

from zoro.shell.events import EventLog
from zoro.voice import evaluate, models
from zoro.voice.audio import CHUNK_SAMPLES, Microphone, Speaker
from zoro.voice.controller import PHRASES, VoiceController
from zoro.voice.engines import KokoroEngine, WhisperEngine
from zoro.voice.settings import VoiceSettings
from zoro.voice.wake import HelloZoro, SmallEars

FIXTURES = Path(__file__).with_name("fixtures") / "voice"
REPLIES = [
    "The forecast for Delhi is sunny with a high of thirty two degrees.",
    "I found three files in your workspace folder.",
    "The soil pH for tomatoes should be between six and six point eight.",
    "The post office opens at nine in the morning.",
    "The cheaper laptop costs forty two thousand rupees.",
    "Your report is saved in the workspace.",
    "The train leaves Delhi at six fifteen tomorrow morning.",
    "The page lists twelve search results.",
    "The contact email is help at example dot com.",
    "The main point is that electric scooters cost less to run.",
]


def stats(values):
    return {
        "n": len(values),
        "median": round(statistics.median(values), 1),
        "max": round(max(values), 1),
    }


class TimedSpeaker(Speaker):
    def __init__(self):
        super().__init__()
        self.first_play = None

    def play(self, pcm, rate, on_done):
        if self.first_play is None:
            self.first_play = time.perf_counter()
        super().play(pcm, rate, on_done)


def controller(mic, out, stt=None, tts=None, partial_s=0.7, settings=None):
    voice = VoiceController(
        mic=mic,
        out=out,
        log=EventLog(),
        changed=lambda: None,
        show=FakeUi().show,
        card_pending=lambda: False,
        settings=settings or VoiceSettings(),
        partial_s=partial_s,
    )
    if stt is not None:
        voice.ready(stt, tts)
    return voice


def release_to_final(stt, runs, settings=None):
    pcm = evaluate.read_wav(FIXTURES / "five_seconds.wav")
    step = CHUNK_SAMPLES * 2
    times = []
    for _ in range(runs):
        mic = FakeMic()
        voice = controller(mic, None, stt, settings=settings)
        voice.press()
        for start in range(0, len(pcm), step):
            mic.on_chunk(pcm[start : start + step])
            time.sleep(CHUNK_SAMPLES / 16000)
        voice.release()
        assert voice.idle(30)
        times.append(voice.final_ms[-1])
        voice.close()
    return times


def press_to_stop(runs):
    times = []
    for _ in range(runs):
        voice = controller(FakeMic(), Speaker(), _Long(), _Long())
        voice.say("A long reply.")
        deadline = time.perf_counter() + 5
        while not voice.view()["speaking"] and time.perf_counter() < deadline:
            time.sleep(0.01)
        time.sleep(0.3)
        started = time.perf_counter()
        voice.press()
        times.append((time.perf_counter() - started) * 1000)
        voice.release()
        voice.close()
    return times


class _Long:
    """A stand-in TTS that returns 4 s of tone at once: this measures stopping, not synthesis."""

    rate = 16000
    device, problem = "cpu", None

    def synthesize(self, text):
        from zoro.voice.audio import tone

        return tone(330.0, seconds=4.0)

    def transcribe(self, pcm, *, partial):
        raise AssertionError("not used")

    def trailing_silence(self, pcm):
        return None


def first_audio(stt, tts, runs, settings=None):
    times = []
    for text in (REPLIES * ((runs + 9) // 10))[:runs]:
        out = TimedSpeaker()
        voice = controller(FakeMic(), out, stt, tts, settings=settings)
        out.first_play = None  # Ready warmed the speaker with silence.
        started = time.perf_counter()
        voice.say(text)
        deadline = started + 10
        while out.first_play is None and time.perf_counter() < deadline:
            time.sleep(0.002)
        times.append((out.first_play - started) * 1000)
        voice.quiet()
        voice.close()
    return times


def gpu_memory_mb():
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=10,
        ).stdout
        return float(out.strip().splitlines()[0])
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return None


def cpu_percent(process, seconds):
    process.cpu_percent(None)
    time.sleep(seconds)
    return process.cpu_percent(None)  # Percent of one core.


def targets(args):
    root = models.model_root()
    found = models.problems(root, models.FILES)
    if args.cpu_small:
        found += models.problems(root, models.SMALL_EN_FILES)
    if found:
        sys.exit(models.missing_message(found))
    # Phase 9.3 (D120): each flag is measured on its own against the default run.
    settings = VoiceSettings(
        vad_partials=args.vad_partials,
        cpu_model="small.en" if args.cpu_small else "large-v3-turbo",
        first_phrase_words=args.first_phrase_words,
    )
    process = psutil.Process()
    gpu_before = gpu_memory_mb()
    rss_before = process.memory_info().rss / 2**20
    started = time.perf_counter()
    stt = WhisperEngine(root / models.WHISPER_DIR, "en")
    tts = KokoroEngine(
        root / models.KOKORO_MODEL,
        root / models.KOKORO_VOICES,
        voice="af_heart",
        speed=1.0,
        phrases=PHRASES,
    )
    wake = HelloZoro(SmallEars(root / models.WAKE_DIR))
    load_s = time.perf_counter() - started
    result = {"device": stt.device, "problem": stt.problem, "load_s": round(load_s, 1)}
    result["flags"] = {
        "vad_partials": settings.vad_partials,
        "cpu_model": settings.cpu_model,
        "first_phrase_words": settings.first_phrase_words,
    }
    print(f"loaded on {stt.device} in {load_s:.1f} s", file=sys.stderr)
    result["release_to_final_ms"] = stats(release_to_final(stt, args.runs, settings))
    print(f"release to final: {result['release_to_final_ms']}", file=sys.stderr)
    result["press_to_speech_stop_ms"] = stats(press_to_stop(args.runs))
    print(f"press to stop: {result['press_to_speech_stop_ms']}", file=sys.stderr)
    result["tts_first_audio_ms"] = stats(first_audio(stt, tts, args.runs, settings))
    print(f"TTS first audio: {result['tts_first_audio_ms']}", file=sys.stderr)
    result["python_rss_mb"] = round(process.memory_info().rss / 2**20, 1)
    result["python_rss_before_load_mb"] = round(rss_before, 1)
    gpu_after = gpu_memory_mb()
    if gpu_before is not None and gpu_after is not None:
        result["gpu_memory_mb"] = {"before": gpu_before, "loaded": gpu_after}
    voice = controller(Microphone(), Speaker(), stt, tts)
    voice.wake_ready(wake)
    voice.idle(5)
    result["idle_cpu_wake_off_percent"] = round(cpu_percent(process, args.idle_s), 2)
    voice.set_wake(True)
    voice.idle(5)
    armed = voice.view()["mic"]
    result["idle_cpu_wake_on_percent"] = round(cpu_percent(process, args.idle_s), 2)
    result["wake_state_during_measure"] = armed
    voice.close()
    if not args.skip_cpu:
        small = root / models.SMALL_EN_DIR if args.cpu_small else None
        cpu = WhisperEngine(root / models.WHISPER_DIR, "en", force_cpu=True, cpu_folder=small)
        result["cpu_model"] = "small.en" if cpu.small else "large-v3-turbo"
        result["cpu_release_to_final_ms"] = stats(
            release_to_final(cpu, max(3, args.runs // 2), settings)
        )
        print(f"CPU release to final: {result['cpu_release_to_final_ms']}", file=sys.stderr)
    print(json.dumps(result, indent=2))


def main():
    parser = argparse.ArgumentParser(prog="measure_voice")
    commands = parser.add_subparsers(dest="command", required=True)
    target = commands.add_parser("targets")
    target.add_argument("--runs", type=int, default=10)
    target.add_argument("--idle-s", type=float, default=10.0)
    target.add_argument("--skip-cpu", action="store_true")
    target.add_argument("--vad-partials", action="store_true")
    target.add_argument("--cpu-small", action="store_true")
    target.add_argument("--first-phrase-words", type=int, default=0)
    args = parser.parse_args()
    targets(args)
    threading.Event().wait(0.1)


if __name__ == "__main__":
    main()
