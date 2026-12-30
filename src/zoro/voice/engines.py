"""The real speech engines (D28). Each engine library, and numpy, is imported inside these
classes only, so tests, mypy and the CLI work where they are not installed.

Audio crosses this boundary as PCM16 mono bytes at 16 kHz (`SAMPLE_RATE`)."""

import ctypes
import importlib.util
import os
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

SAMPLE_RATE = 16_000
SLOW_MODE = "slow speech mode (CPU)"
_WINDOW_S, _SHORT_S = 15, 13  # Leave some silence at the end of the window.
# Loaded by CTranslate2 and cuDNN at model load or at the first decode. A DLL that only
# fails then can end the process, so each is loaded here first, where failure is an error.
_CUDA_DLLS: tuple[str, ...] = ("cublas64_12.dll", "cublasLt64_12.dll", "cudnn64_9.dll")
_CUDA_DLLS += ("cudnn_ops64_9.dll", "cudnn_cnn64_9.dll")
_CUDA_PACKAGES = ("cublas", "cudnn", "cuda_nvrtc")
# D127 L3: the same cu12 wheels on Linux ship shared objects in <package>/lib. Order matters:
# cuBLASLt before cuBLAS, the cuDNN core before the sub-libraries it opens by soname.
_LINUX_CUDA: tuple[tuple[str, str], ...] = (
    ("cublas", "libcublasLt.so.12"),
    ("cublas", "libcublas.so.12"),
    ("cudnn", "libcudnn.so.9"),
    ("cudnn", "libcudnn_ops.so.9"),
    ("cudnn", "libcudnn_cnn.so.9"),
)


@dataclass(frozen=True)
class Transcript:
    text: str
    avg_logprob: float  # Duration-weighted mean over the decoded segments; 0.0 when empty.
    language: str
    decode_ms: float

    @property
    def words(self) -> int:
        return len(self.text.split())


class SpeechToText(Protocol):
    device: str
    problem: str | None  # Why CUDA is not used, if it is not.

    def transcribe(self, pcm: bytes, *, partial: bool) -> Transcript: ...
    def trailing_silence(self, pcm: bytes) -> float | None: ...
    def speech_s(self, pcm: bytes) -> float: ...


class WakeDetector(Protocol):
    name: str

    def detect(self, pcm: bytes) -> bool: ...
    def heard(self) -> bytes: ...  # The sentence so far, if the person is still talking.
    def reset(self) -> None: ...


class TextToSpeech(Protocol):
    rate: int

    def synthesize(self, text: str) -> bytes: ...


@dataclass(frozen=True)
class LoadedWhisper:
    model: Any
    device: str
    problem: str | None
    small: bool = False  # D120.2: the small English model on the CPU fallback.
    compute_type: str | None = None  # What the model was loaded with; None when not known.


def choose_whisper(
    folder: str,
    factory: Callable[..., Any],
    *,
    cuda_problem: str | None,
    warm: Callable[[Any], None],
    cpu_threads: int = 0,
    cpu_folder: str | None = None,
) -> LoadedWhisper:
    """CUDA int8_float16 when it loads and decodes; otherwise CPU int8 with the reason. A
    `cpu_folder` (D120.2, the verified small model) is used on the CPU only."""
    problem = cuda_problem
    if problem is None:
        try:
            model = factory(folder, device="cuda", compute_type="int8_float16")
            warm(model)  # cuDNN loads at the first decode, not at model load.
            return LoadedWhisper(model, "cuda", None, compute_type="int8_float16")
        except Exception as exc:  # Any CUDA, cuBLAS or cuDNN failure means CPU.
            problem = f"CUDA failed: {type(exc).__name__}: {exc}"[:300]
    cpu = cpu_folder or folder
    model = factory(cpu, device="cpu", compute_type="int8", cpu_threads=cpu_threads)
    warm(model)
    return LoadedWhisper(model, "cpu", problem, small=cpu_folder is not None, compute_type="int8")


def describe_whisper(device: str, compute_type: str | None, problem: str | None) -> str:
    """One line for a log or a test: the device, then only the details that are known."""
    details = "; ".join(part for part in (compute_type, problem) if part)
    return f"whisper on {device} ({details})" if details else f"whisper on {device}"


def cuda_problem() -> str | None:
    """Make the CUDA wheels' DLLs findable for this process; None when all of them load."""
    if sys.platform.startswith("linux"):
        return _linux_cuda_problem()
    if os.name != "nt":
        return "CUDA probe runs on Windows only"
    spec = importlib.util.find_spec("nvidia")
    bases = list(spec.submodule_search_locations or ()) if spec is not None else []
    folders = [Path(b) / p / "bin" for b in bases for p in _CUDA_PACKAGES]
    folders = [folder for folder in folders if folder.is_dir()]
    for folder in folders:
        os.add_dll_directory(str(folder))
    os.environ["PATH"] = os.pathsep.join([*map(str, folders), os.environ.get("PATH", "")])
    for name in _CUDA_DLLS:
        try:
            ctypes.WinDLL(name)
        except OSError:
            return f"{name} not found"
    import ctranslate2

    if ctranslate2.get_cuda_device_count() < 1:
        return "no CUDA device"
    return None


def _linux_cuda_problem(
    load: Callable[[str], object] | None = None,
    device_count: Callable[[], int] | None = None,
) -> str | None:
    """D127 L3: preload the cu12 wheels' cuBLAS/cuDNN from their exact installed lib folders
    (RTLD_GLOBAL, so CTranslate2 and cuDNN find them by soname); None when every one loads and a
    CUDA device exists. Any failure is the reason the engine uses the CPU instead."""
    spec = importlib.util.find_spec("nvidia")
    bases = [Path(b) for b in (spec.submodule_search_locations or ())] if spec is not None else []
    opener = load or (lambda path: ctypes.CDLL(path, mode=ctypes.RTLD_GLOBAL))
    for package, name in _LINUX_CUDA:
        found = [base / package / "lib" / name for base in bases]
        found = [path for path in found if path.is_file()]
        if not found:
            return f"{name} not found (the nvidia-{package}-cu12 wheel)"
        try:
            opener(str(found[0]))
        except OSError as exc:
            return f"{name} did not load: {exc}"[:300]
    if device_count is None:
        import ctranslate2

        device_count = ctranslate2.get_cuda_device_count
    try:
        if device_count() < 1:
            return "no CUDA device"
    except Exception as exc:  # A driver/runtime mismatch is a reason, not a crash.
        return f"CUDA unavailable: {type(exc).__name__}: {exc}"[:300]
    return None


def _floats(pcm: bytes) -> Any:
    import numpy as np

    return np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0


def _warm(model: Any) -> None:
    import numpy as np

    noise = np.random.default_rng(0).normal(0, 0.01, SAMPLE_RATE).astype(np.float32)
    segments, _ = model.transcribe(noise, language="en", beam_size=1, without_timestamps=True)
    list(segments)


class WhisperEngine:
    """faster-whisper large-v3-turbo, loaded once and kept warm (D29)."""

    def __init__(
        self,
        folder: Path,
        language: str,
        *,
        beam_size: int = 5,
        force_cpu: bool = False,
        cpu_folder: Path | None = None,
    ):
        from faster_whisper import WhisperModel

        threads = min(4, os.cpu_count() or 1)  # Fastest of 4, 8, 12 on the owner's i5-12450H.
        problem = "CPU chosen" if force_cpu else cuda_problem()
        loaded = choose_whisper(
            str(folder),
            WhisperModel,
            cuda_problem=problem,
            warm=_warm,
            cpu_threads=threads,
            cpu_folder=str(cpu_folder) if cpu_folder is not None else None,
        )
        self._model = loaded.model
        self.device, self.problem, self.small = loaded.device, loaded.problem, loaded.small
        self.compute_type = loaded.compute_type
        self.language = language  # "en" or "auto" (detected per utterance).
        self._beam_size = beam_size

    def transcribe(self, pcm: bytes, *, partial: bool) -> Transcript:
        start = time.perf_counter()
        if (
            self.device == "cpu"
            and self.language == "en"
            and len(pcm) <= _SHORT_S * 2 * SAMPLE_RATE
        ):
            return self._short(pcm, partial=partial, start=start)
        segments, info = self._model.transcribe(
            _floats(pcm),
            language=None if self.language == "auto" else self.language,
            beam_size=1 if partial else self._beam_size,
            temperature=0.0,  # One pass; a low score is read back instead of re-decoded (D32).
            condition_on_previous_text=False,
            without_timestamps=True,
            vad_filter=not partial,
        )
        texts, weighted, seconds = [], 0.0, 0.0
        for segment in segments:
            texts.append(segment.text.strip())
            length = max(segment.end - segment.start, 0.01)
            weighted += segment.avg_logprob * length
            seconds += length
        text = " ".join(t for t in texts if t)
        return Transcript(
            text,
            weighted / seconds if seconds else 0.0,
            info.language,
            (time.perf_counter() - start) * 1000,
        )

    def _short(self, pcm: bytes, *, partial: bool, start: float) -> Transcript:
        """D163: a command is a few seconds long, but Whisper always listens to 30. On the CPU a
        15 s window takes well under half the time with the same words; shorter ones lose some."""
        import ctranslate2
        import numpy as np
        from faster_whisper.vad import get_speech_timestamps

        audio = _floats(pcm)
        if not partial:  # Silence is where Whisper invents words.
            spans = get_speech_timestamps(audio)
            audio = audio[spans[0]["start"] : spans[-1]["end"]] if spans else audio[:0]
        text, certain = "", 0.0
        if len(audio):
            window = np.zeros(_WINDOW_S * SAMPLE_RATE, np.float32)
            window[: len(audio)] = audio
            features = self._model.feature_extractor(window, padding=0)[:, : _WINDOW_S * 100]
            tokens = self._model.hf_tokenizer
            names = ["<|startoftranscript|>", "<|notimestamps|>"]
            if self._model.model.is_multilingual:
                names[1:1] = ["<|en|>", "<|transcribe|>"]
            result = self._model.model.generate(
                ctranslate2.StorageView.from_array(np.ascontiguousarray(features[None])),
                [[tokens.token_to_id(name) for name in names]],
                beam_size=1 if partial else self._beam_size,
                max_length=224,
                return_scores=True,
            )[0]
            ids = result.sequences_ids[0]
            text = tokens.decode(ids).strip()
            certain = result.scores[0] * len(ids) / (len(ids) + 1)  # As faster-whisper counts it.
        return Transcript(text, certain, "en", (time.perf_counter() - start) * 1000)

    def trailing_silence(self, pcm: bytes) -> float | None:
        return trailing_silence(pcm)

    def speech_s(self, pcm: bytes) -> float:
        return speech_s(pcm)


def _spans(audio: Any) -> list[dict[str, int]]:
    from faster_whisper.vad import VadOptions, get_speech_timestamps

    options = VadOptions(min_silence_duration_ms=300, speech_pad_ms=0)
    return list(get_speech_timestamps(audio, options))


def trailing_silence(pcm: bytes) -> float | None:
    """Seconds since the last speech in pcm (Silero VAD), or None if no speech yet."""
    audio = _floats(pcm)
    spans = _spans(audio)
    return float(len(audio) - spans[-1]["end"]) / SAMPLE_RATE if spans else None


def speech_s(pcm: bytes) -> float:
    """Seconds of speech in pcm (Silero VAD)."""
    return sum(s["end"] - s["start"] for s in _spans(_floats(pcm))) / SAMPLE_RATE


class ParakeetEngine:
    """Parakeet TDT 0.6B v3 in Moondream's "Ultra" training, 8-bit, on the CPU (D229). It hears 25
    European languages by itself, and one second of speech takes about 0.08 s."""

    follows = True  # Fast enough on every computer to write along (D229).
    # Of 116 recorded commands 14 were heard wrongly; this shows 8 of them for a check first, and
    # only 4 of the 102 right ones.
    doubt = -0.08

    def __init__(self, folder: Path, language: str = "auto"):
        import numpy as np
        import onnx_asr
        import onnxruntime as ort

        options = ort.SessionOptions()
        options.intra_op_num_threads = min(6, os.cpu_count() or 1)  # 8 was 5 % faster than 6.
        options.add_session_config_entry("session.intra_op.allow_spinning", "0")
        self._model = onnx_asr.load_model(
            "nemo-conformer-tdt",
            folder,
            quantization="int8",
            sess_options=options,
            providers=["CPUExecutionProvider"],
        ).with_timestamps()
        self.device, self.language = "cpu", language
        self.problem: str | None = None
        self._model.recognize(np.zeros(SAMPLE_RATE, dtype=np.float32))  # The first one is slow.

    def transcribe(self, pcm: bytes, *, partial: bool) -> Transcript:
        start = time.perf_counter()
        result = self._model.recognize(_floats(pcm))
        certain = result.logprobs or [0.0]
        return Transcript(
            " ".join(result.text.split()),
            float(sum(certain) / len(certain)),
            "en" if self.language == "en" else "",
            (time.perf_counter() - start) * 1000,
        )

    def trailing_silence(self, pcm: bytes) -> float | None:
        return trailing_silence(pcm)

    def speech_s(self, pcm: bytes) -> float:
        return speech_s(pcm)


class KokoroEngine:
    """Kokoro-82M through kokoro-onnx on the CPU, loaded once and kept warm (D28, D29).

    The fixed phrases are synthesized at load, so they start at once when spoken."""

    def __init__(
        self, model: Path, voices: Path, *, voice: str, speed: float, phrases: tuple[str, ...] = ()
    ):
        import onnxruntime as ort
        from kokoro_onnx import Kokoro

        options = ort.SessionOptions()
        options.intra_op_num_threads = min(8, os.cpu_count() or 1)  # Fastest measured here.
        # Without this the thread pool spins at ~66 % CPU for seconds after each sentence.
        options.add_session_config_entry("session.intra_op.allow_spinning", "0")
        session = ort.InferenceSession(str(model), options, providers=["CPUExecutionProvider"])
        self._kokoro = Kokoro.from_session(session, str(voices))
        self._voice, self._speed = voice, speed
        self.rate = 24_000
        self._cache = {text: self._render(text) for text in ("Ready.", *phrases)}

    def synthesize(self, text: str) -> bytes:
        cached = self._cache.get(text)
        return cached if cached is not None else self._render(text)

    def _render(self, text: str) -> bytes:
        import numpy as np

        samples, rate = self._kokoro.create(
            text, voice=self._voice, speed=self._speed, lang="en-us"
        )
        self.rate = int(rate)
        return bytes((np.clip(samples, -1.0, 1.0) * 32767).astype(np.int16).tobytes())
