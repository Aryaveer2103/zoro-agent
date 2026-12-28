"""Load the voice engines once, on their own thread, at shell start (D29).

The shell is usable for typing while this runs; voice stays off with a reason if a model file
is missing or changed, or an engine cannot load."""

import os
import sys
import threading
from collections.abc import Callable, Iterable
from pathlib import Path

from zoro.voice.console import disable_console_ctrl_handler

disable_console_ctrl_handler()  # Before any engine library can load (D38).
# numpy's maths threads wait by spinning: "Hello Zoro" used a whole core with them, 15% without.
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")

from zoro.voice import models
from zoro.voice.controller import PHRASES, VoiceController
from zoro.voice.engines import SLOW_MODE, SpeechToText, TextToSpeech, cuda_problem
from zoro.voice.settings import VoiceSettings


def whisper_folders(
    root: Path,
    settings: VoiceSettings,
    *,
    check: Callable[[Iterable[models.ModelFile]], list[str]] | None = None,
) -> tuple[Path, Path, str | None]:
    """The NVIDIA folder, the CPU folder and a notice (D120.2, D163). On the CPU the small English
    model is used when every one of its files is present with its pinned hash; otherwise the large
    one, and when the owner asked for the small one the notice says why."""
    main = root / models.WHISPER_DIR
    if settings.language != "en" or settings.cpu_model == "large-v3-turbo":
        return main, main, None
    found = (check or (lambda files: models.problems(root, files)))(models.SMALL_EN_FILES)
    if not found:
        return main, root / models.SMALL_EN_DIR, None
    if settings.cpu_model == "auto":
        return main, main, None
    return (
        main,
        main,
        f"Small CPU speech model not used ({found[0]}); "
        f"run {models.SETUP_COMMAND} {models.CPU_SMALL_OPTION}",
    )


def load(controller: VoiceController, root: Path, settings: VoiceSettings, *, speech: bool) -> None:
    if controller.closed:  # close() is the cancellation signal (D36).
        return
    # Every byte of what is used is hashed before anything loads.
    folder, cpu_folder, folder_notice = whisper_folders(root, settings)
    small = cpu_folder != folder
    found = (
        [] if small and cuda_problem() is not None else models.problems(root, models.WHISPER_FILES)
    )
    if found and small:  # Only the small model was installed: it runs on either device.
        folder, found = cpu_folder, []
    found += models.problems(root, models.KOKORO_FILES) if speech else []
    if found:
        controller.unavailable(models.missing_message(found))
        return
    if controller.closed:
        return
    try:
        from zoro.voice.engines import KokoroEngine, WhisperEngine

        stt: SpeechToText = WhisperEngine(
            folder, settings.language, cpu_folder=cpu_folder if cpu_folder != folder else None
        )
        tts: TextToSpeech | None = None
        if speech:
            tts = KokoroEngine(
                root / models.KOKORO_MODEL,
                root / models.KOKORO_VOICES,
                voice=settings.voice,
                speed=settings.speed,
                phrases=PHRASES,
            )
    except Exception as exc:  # A broken install must not stop the shell.
        controller.unavailable(f"Voice is off: a speech engine did not load ({exc})"[:300])
        return
    if controller.closed:
        return
    slow = SLOW_MODE if stt.device == "cpu" and not small else None
    if slow and stt.problem and sys.platform.startswith("linux"):
        slow = f"{SLOW_MODE}: {stt.problem}"[:300]  # D127 L3: say why CUDA is not used.
    notices = (folder_notice, slow)
    controller.ready(stt, tts, notice="; ".join(n for n in notices if n) or None)
    load_wake(controller, root, settings)


def load_wake(controller: VoiceController, root: Path, settings: VoiceSettings) -> None:
    """ "Hello Zoro" (D160). Loaded, but it listens only when the person turned it on."""
    if controller.closed:
        return
    found = models.problems(root, models.WAKE_FILES)
    if found:
        controller.wake_unavailable(models.missing_message(found))
        return
    try:
        from zoro.voice.over import TalkOver
        from zoro.voice.wake import HelloZoro, SmallEars

        ears = SmallEars(root / models.WAKE_DIR)
        wake = HelloZoro(ears, sensitivity=settings.wake_sensitivity)
    except Exception as exc:
        controller.wake_unavailable(f"Wake word did not load ({exc})"[:300])
        return
    if not controller.closed:
        controller.wake_ready(wake, TalkOver(ears.speech))


def start(
    controller: VoiceController, root: Path, settings: VoiceSettings, *, speech: bool
) -> threading.Thread:
    thread = threading.Thread(
        target=load,
        args=(controller, root, settings),
        kwargs={"speech": speech},
        name="zoro-voice-load",
        daemon=True,
    )
    thread.start()
    return thread
