"""`zoro-voice-eval`, the roadmap 4.2 measurement (D32, M5).

The owner records the 30 commands of tests/fixtures/voice_commands.txt into a folder he names.
Each recording is decoded with language "en" and with "auto", and the report gives the word
error rate, the share of commands that match after normalisation, the log-probability spread
and a proposed read-back threshold. Audio is written only into that folder."""

import argparse
import json
import statistics
import sys
import unicodedata
import wave
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Protocol

from zoro.voice.console import disable_console_ctrl_handler

disable_console_ctrl_handler()  # Before any engine library can load (D38).

from zoro.voice.audio import BYTES_PER_SECOND, SAMPLE_RATE, AudioInput, Capture
from zoro.voice.engines import Transcript

DEFAULT_COMMANDS = Path("tests/fixtures/voice_commands.txt")
LANGUAGES = ("en", "auto")
MIN_SECONDS = 0.3
_TRIES = 3


class Engine(Protocol):
    language: str

    def transcribe(self, pcm: bytes, *, partial: bool) -> Transcript: ...


@dataclass(frozen=True)
class Result:
    file: str
    group: str
    reference: str
    text: str
    logprob: float
    decode_ms: float

    @property
    def matched(self) -> bool:
        return normalize(self.reference) == normalize(self.text)


def load_commands(path: Path) -> list[tuple[str, str]]:
    """Lines "en | command" or "hi-en | command"; blank lines and # comments are skipped."""
    commands = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        group, _, text = (part.strip() for part in line.partition("|"))
        if group not in ("en", "hi-en") or not text:
            raise ValueError(f"{path}: bad line {line!r}")
        commands.append((group, text))
    return commands


def normalize(text: str) -> list[str]:
    """Casefolded words: punctuation and spacing differences do not count."""
    text = unicodedata.normalize("NFKC", text).casefold()
    kept = "".join(
        c if c.isalnum() or unicodedata.category(c).startswith("M") else " " for c in text
    )
    return kept.split()


def word_errors(reference: str, hypothesis: str) -> int:
    """Word-level edit distance: substitutions, insertions and deletions."""
    ref, hyp = normalize(reference), normalize(hypothesis)
    previous = list(range(len(hyp) + 1))
    for i, word in enumerate(ref, 1):
        current = [i]
        for j, other in enumerate(hyp, 1):
            current.append(
                min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (word != other))
            )
        previous = current
    return previous[-1]


def propose_threshold(matched: list[float], mismatched: list[float]) -> float:
    """The threshold that reads back the most mismatches minus matches; ties keep it lower.

    Candidates lie midway between neighbouring observed scores, so none sits on a recording."""
    values = sorted(set(matched) | set(mismatched))
    if not values:
        return 0.0
    candidates = [values[0] - 0.05]
    candidates += [(a + b) / 2 for a, b in zip(values, values[1:], strict=False)]
    candidates.append(values[-1] + 0.05)

    def worth(t: float) -> int:
        return sum(v < t for v in mismatched) - sum(v < t for v in matched)

    best = max(worth(t) for t in candidates)
    return round(min(t for t in candidates if worth(t) == best), 3)


def _spread(values: list[float]) -> dict[str, float] | None:
    if not values:
        return None
    return {
        "min": round(min(values), 3),
        "median": round(statistics.median(values), 3),
        "max": round(max(values), 3),
    }


def _rates(results: list[Result]) -> dict[str, float]:
    words = sum(len(normalize(r.reference)) for r in results)
    errors = sum(word_errors(r.reference, r.text) for r in results)
    return {
        "wer": errors / words if words else 0.0,
        "match": sum(r.matched for r in results) / len(results) if results else 0.0,
    }


def summarise(results: list[Result]) -> dict[str, Any]:
    matched = [r.logprob for r in results if r.matched]
    mismatched = [r.logprob for r in results if not r.matched]
    threshold = propose_threshold(matched, mismatched)
    groups = {g: _rates([r for r in results if r.group == g]) for g in ("en", "hi-en")}
    return {
        **_rates(results),
        "groups": groups,
        "logprob": {"matched": _spread(matched), "mismatched": _spread(mismatched)},
        "threshold": threshold,
        "read_back": {
            "mismatched": sum(v < threshold for v in mismatched),
            "matched": sum(v < threshold for v in matched),
        },
        "decode_ms_median": round(statistics.median(r.decode_ms for r in results), 1)
        if results
        else None,
    }


class Recorder:
    """One utterance between two Enter presses, in memory, at most 30 seconds."""

    def __init__(self, mic: AudioInput, read: Callable[[str], str]):
        self._mic, self._read = mic, read

    def record(self) -> bytes:
        for _ in range(_TRIES):
            self._read("  Press Enter, then say the command. ")
            capture = Capture()
            self._mic.open(capture.add)
            try:
                self._read("  Press Enter to stop. ")
            finally:
                self._mic.close()
            if capture.seconds >= MIN_SECONDS:
                return capture.pcm()
            print("  Too short; once more.", file=sys.stderr)
        raise RuntimeError("No recording after three tries")


def write_wav(path: Path, pcm: bytes) -> None:
    with wave.open(str(path), "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(SAMPLE_RATE)
        writer.writeframes(pcm)


def read_wav(path: Path) -> bytes:
    with wave.open(str(path), "rb") as reader:
        if (reader.getframerate(), reader.getnchannels(), reader.getsampwidth()) != (
            SAMPLE_RATE,
            1,
            2,
        ):
            raise ValueError(f"{path.name} is not 16 kHz mono PCM16")
        return reader.readframes(reader.getnframes())


def record(folder: Path, commands: list[tuple[str, str]], recorder: Recorder) -> list[Path]:
    """Record every command into the owner-named folder (nowhere else)."""
    folder.mkdir(parents=True, exist_ok=True)
    manifest, paths = [], []
    for index, (group, text) in enumerate(commands, 1):
        print(f"[{index}/{len(commands)}] ({group}) Say: {text}", file=sys.stderr)
        path = folder / f"{index:02d}.wav"
        pcm = recorder.record()
        write_wav(path, pcm)
        print(f"  saved {path.name}, {len(pcm) / BYTES_PER_SECOND:.1f} s", file=sys.stderr)
        manifest.append({"file": path.name, "group": group, "reference": text})
        paths.append(path)
    (folder / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return paths


def decode(folder: Path, engine: Engine) -> list[Result]:
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    results = []
    for item in manifest:
        transcript = engine.transcribe(read_wav(folder / item["file"]), partial=False)
        results.append(
            Result(
                item["file"],
                item["group"],
                item["reference"],
                transcript.text,
                transcript.avg_logprob,
                transcript.decode_ms,
            )
        )
    return results


def _percent(value: float) -> str:
    return f"{value * 100:.1f} %"


def report(language: str, summary: dict[str, Any], results: list[Result]) -> str:
    lines = [f"language {language}"]
    lines.append(f"  word error rate {_percent(summary['wer'])} (target <= 15 %)")
    lines.append(f"  command match {_percent(summary['match'])} (target >= 85 %)")
    for group, rates in summary["groups"].items():
        lines.append(f"  {group}: WER {_percent(rates['wer'])}, match {_percent(rates['match'])}")
    lines.append(f"  log-probability matched {summary['logprob']['matched']}")
    lines.append(f"  log-probability mismatched {summary['logprob']['mismatched']}")
    read_back = summary["read_back"]
    lines.append(
        f"  proposed read-back threshold {summary['threshold']} (reads back "
        f"{read_back['mismatched']} mismatched and {read_back['matched']} matched)"
    )
    lines.append(f"  median decode {summary['decode_ms_median']} ms")
    for r in results:
        if not r.matched:
            lines.append(f"  miss {r.file} ({r.logprob:.2f}): {r.reference!r} -> {r.text!r}")
    return "\n".join(lines)


def score(folder: Path, engine: Engine) -> dict[str, dict[str, Any]]:
    """Decode with "en" and "auto"; print the reports; keep the transcripts in the folder."""
    reports, saved = {}, {}
    for language in LANGUAGES:
        engine.language = language
        results = decode(folder, engine)
        summary = summarise(results)
        reports[language] = summary
        saved[language] = {"summary": summary, "results": [asdict(r) for r in results]}
        print(report(language, summary, results))
    (folder / "results.json").write_text(json.dumps(saved, indent=2), encoding="utf-8")
    return reports


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="zoro-voice-eval",
        description="Record the 30 voice commands and measure speech-to-text (roadmap 4.2)",
    )
    parser.add_argument(
        "--out", type=Path, required=True, help="Folder you choose for your recordings"
    )
    parser.add_argument("--commands", type=Path, default=DEFAULT_COMMANDS)
    parser.add_argument(
        "--score-only", action="store_true", help="Decode an earlier recording folder"
    )
    parser.add_argument(
        "--save-threshold",
        choices=LANGUAGES,
        help="Store this language and its proposed threshold in voice.json",
    )
    return parser.parse_args(argv)


def main() -> None:
    from zoro import platform
    from zoro.platform import Feature

    platform.exit_unless_available(Feature.VOICE)  # D127: before the microphone or an engine.
    args = parse_args()
    from zoro.voice import models, settings
    from zoro.voice.audio import Microphone
    from zoro.voice.engines import WhisperEngine
    from zoro.voice.loader import whisper_folders

    root = models.model_root()
    chosen, cpu, _ = whisper_folders(root, settings.load(settings.settings_path(root)))
    found = models.problems(root, models.WHISPER_FILES) if cpu == chosen else []
    if cpu != chosen and models.problems(root, models.WHISPER_FILES):
        chosen = cpu
    if found:
        print(models.missing_message(found), file=sys.stderr)
        raise SystemExit(1)
    if not args.score_only:
        record(args.out, load_commands(args.commands), Recorder(Microphone(), input))
    engine = WhisperEngine(chosen, "en", cpu_folder=cpu if cpu != chosen else None)
    print(f"speech-to-text on {engine.device} {engine.problem or ''}".rstrip(), file=sys.stderr)
    reports = score(args.out, engine)
    if args.save_threshold:
        path = settings.settings_path(root)
        current = settings.load(path)
        updated = current.model_copy(
            update={
                "language": args.save_threshold,
                "readback_logprob": max(-5.0, min(0.0, reports[args.save_threshold]["threshold"])),
            }
        )
        settings.save(path, settings.VoiceSettings.model_validate(updated.model_dump()))
        print(f"Saved to {path}", file=sys.stderr)
