"""From the end of a spoken question to Zoro's first spoken word, with a real model.

    python scripts/measure_first_word.py --model groq:openai/gpt-oss-20b [--cpu] [--runs 6]

The question is made with the speech engine and fed as if from the microphone, in real time. It
runs through the real recognition, the real agent (each run is one model call that streams) and
the real speech engine; nothing is played aloud. Nothing is retried."""

import argparse
import asyncio
import json
import statistics
import sys
import tempfile
import threading
import time
from pathlib import Path

from zoro.agent.runtime import RuntimeConfig
from zoro.agent.state import AgentState
from zoro.intelligence.generative.hub import ModelHub
from zoro.intelligence.generative.registry import ModelChoice
from zoro.intelligence.generative.writing import WRITING
from zoro.session import open_session, run_goal
from zoro.shell.events import EventLog
from zoro.voice import models
from zoro.voice.audio import CHUNK_SAMPLES
from zoro.voice.controller import PHRASES, VoiceController
from zoro.voice.engines import KokoroEngine, WhisperEngine
from zoro.voice.settings import VoiceSettings

QUESTIONS = [
    "What is the capital of Australia?",
    "Why is the sky blue?",
    "How do I boil an egg so that the middle stays soft?",
    "What is the difference between weather and climate?",
    "Give me three ideas for a quiet Sunday.",
    "How many minutes are there in a day?",
]


class Mic:
    on_chunk = None

    @property
    def is_open(self):
        return self.on_chunk is not None

    def open(self, on_chunk):
        self.on_chunk = on_chunk

    def close(self):
        self.on_chunk = None


class Silent:
    """A loudspeaker that says nothing and takes as long as the sound would."""

    timer = None

    def play(self, pcm, rate, on_done):
        self.done = on_done
        self.timer = threading.Timer(len(pcm) / 2 / rate, on_done)
        self.timer.start()

    def stop(self):
        if self.timer is not None and self.timer.is_alive():
            self.timer.cancel()
            threading.Thread(target=self.done).start()

    def warm(self):
        pass


def spoken(tts, text):
    import numpy as np

    pcm = np.frombuffer(tts.synthesize(text), np.int16).astype(np.float32)
    at = np.arange(int(len(pcm) * 16000 / tts.rate)) * tts.rate / 16000
    return np.interp(at, np.arange(len(pcm)), pcm).astype(np.int16).tobytes()


def split_latency(released, recognized, started, text, speaking, played):
    events = [released, recognized, started, text, speaking, played]
    labels = [
        "recognition ms",
        "dispatch ms",
        "first text ms",
        "phrase wait ms",
        "synthesis and playback ms",
    ]
    return {
        name: round((b - a) * 1000) if a is not None and b is not None else None
        for name, a, b in zip(labels, events[:-1], events[1:], strict=True)
    }


async def measure(args, stt, tts, folder):
    mic = Mic()
    voice = VoiceController(
        mic=mic,
        out=Silent(),
        log=EventLog(),
        changed=lambda: None,
        show=lambda: None,
        card_pending=lambda: False,
        settings=VoiceSettings(),
    )
    voice.ready(stt, tts)
    first_audio = None
    synthesize = tts.synthesize

    def timed_speech(text):
        nonlocal first_audio
        if first_audio is None:
            first_audio = time.perf_counter()
        return synthesize(text)

    tts.synthesize = timed_speech
    choice = ModelChoice.parse(args.model)
    rows = []

    async def provider(client):
        if choice.adapter == "chatgpt":
            from zoro.evals.chatgpt import signed_in_provider

            return await signed_in_provider(client, choice.model, args.ledger, args.token_cap)
        hub = ModelHub(client, rate_limit_wait_s=30)
        await hub.initialize(choice)
        return hub

    async def nobody(pending):
        raise RuntimeError("a question asked for approval")

    config = RuntimeConfig(max_iterations=3, timeout_seconds=60)
    options = dict(model=args.model, base_url="", api_key="", provider_factory=provider)
    async with open_session(
        config, headless=True, artifact_root=Path(folder), **options
    ) as session:
        for question in (QUESTIONS * 9)[: args.runs]:
            sound = spoken(tts, question)
            before = len(voice.first_word_ms)
            await asyncio.to_thread(voice.press)
            for start in range(0, len(sound), CHUNK_SAMPLES * 2):
                mic.on_chunk(sound[start : start + CHUNK_SAMPLES * 2])
                await asyncio.sleep(CHUNK_SAMPLES / 16000)
            released = time.perf_counter()
            await asyncio.to_thread(voice.release)
            async with asyncio.timeout(60):
                while voice.view()["final"] is None:  # noqa: ASYNC110 (as the window looks)
                    await asyncio.sleep(0.01)
            text = voice.view()["final"]["text"]
            state = AgentState(goal=text)
            recognized = time.perf_counter()
            initial = first_audio = None

            def on_text(part):
                nonlocal initial
                if part and initial is None:
                    initial = time.perf_counter()
                voice.on_writing(part)

            token = WRITING.set(on_text)
            started = time.perf_counter()
            try:
                await run_goal(session, state, nobody)
            finally:
                WRITING.reset(token)
            if initial is None and state.final_result:
                initial = time.perf_counter()
            voice.on_result(state.status.value, state.final_result or "")
            for _ in range(200):
                if len(voice.first_word_ms) > before:
                    break
                await asyncio.sleep(0.05)
            word = voice.first_word_ms[-1] if len(voice.first_word_ms) > before else None
            rows.append(
                {
                    **split_latency(
                        released,
                        recognized,
                        started,
                        initial,
                        first_audio,
                        released + word / 1000 if word else None,
                    ),
                    "status": state.status.value,
                    "failures": [f.code for f in state.failures],
                    "recognition ms": round(voice.final_ms[-1]),
                    "first word ms": word and round(word),
                }
            )
            print(json.dumps(rows[-1]), file=sys.stderr, flush=True)
            voice.quiet()
            await asyncio.sleep(args.pause)
    voice.close()
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True)
    parser.add_argument("--runs", type=int, default=6)
    parser.add_argument("--pause", type=float, default=4, help="Seconds between questions")
    parser.add_argument("--cpu", action="store_true")
    parser.add_argument("--ledger", type=Path)
    parser.add_argument("--token-cap", type=int)
    args = parser.parse_args()
    if args.model.startswith("chatgpt:") and (
        not args.ledger or not args.token_cap or not 0 < args.token_cap <= 2500000
    ):
        parser.error("ChatGPT requires --ledger and --token-cap")
    root = models.model_root()
    folder = models.SMALL_EN_DIR if args.cpu else models.WHISPER_DIR
    stt = WhisperEngine(root / folder, "en", force_cpu=args.cpu)
    tts = KokoroEngine(
        root / models.KOKORO_MODEL,
        root / models.KOKORO_VOICES,
        voice="af_heart",
        speed=1.0,
        phrases=PHRASES,
    )
    with tempfile.TemporaryDirectory(prefix="zoro-first-word-") as temporary:
        rows = asyncio.run(measure(args, stt, tts, temporary))
    # "That did not work" is spoken too, but it is no answer: only answered questions count.
    answered = [r for r in rows if r["status"] == "completed"]
    times = [r["first word ms"] for r in answered if r["first word ms"]]
    result = {"model": args.model, "recognition on": stt.device, "runs": len(rows)}
    result["answered"] = len(answered)
    if times:
        result |= {"median ms": statistics.median(times), "slowest ms": max(times)}
        result["under 2 s"] = f"{sum(t < 2000 for t in times)} of {len(rows)}"
    print(json.dumps(result, indent=1))


if __name__ == "__main__":
    main()
