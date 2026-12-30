"""9.3 voice latency mechanisms (D120), OFF by default: VAD-gated pause decodes with final
reuse, and a capped first spoken phrase. Fake engines only; the gains
are measured by the owner in Phase T, never here."""

from urllib.parse import urlsplit

import pytest
from voice_fakes import FakeStt, VoiceHarness

from zoro.voice import engines, loader, models
from zoro.voice.audio import BYTES_PER_SECOND
from zoro.voice.controller import sentences
from zoro.voice.loader import whisper_folders
from zoro.voice.settings import VoiceSettings


def test_every_mechanism_is_off_by_default():
    settings = VoiceSettings()
    assert settings.vad_partials is False
    assert settings.cpu_model == "auto"
    assert settings.first_phrase_words == 0


def test_small_cpu_model_needs_english():
    assert VoiceSettings(cpu_model="small.en").cpu_model == "small.en"
    with pytest.raises(ValueError):
        VoiceSettings(cpu_model="small.en", language="auto")
    with pytest.raises(ValueError):
        VoiceSettings(cpu_model="tiny")
    with pytest.raises(ValueError):
        VoiceSettings(first_phrase_words=40)


# Capped first phrase.


def test_default_sentence_split_is_unchanged():
    text = "Here is the weather for today in Delhi. It is sunny."
    assert sentences(text) == ["Here is the weather for today in Delhi.", "It is sunny."]
    assert sentences(text, first_words=0) == sentences(text)


def test_the_first_chunk_is_capped_at_a_word_boundary():
    text = "Here is the weather for today in Delhi. It is sunny."
    parts = sentences(text, first_words=3)
    assert parts[0] == "Here is the"
    assert " ".join(parts) == text


def test_a_comma_inside_the_cap_is_preferred():
    parts = sentences("Done, the file is saved in your reports folder now.", first_words=4)
    assert parts[0] == "Done,"


def test_short_first_sentences_are_not_split():
    assert sentences("All done. Bye.", first_words=4) == ["All done.", "Bye."]


def test_say_speaks_the_capped_first_phrase_first():
    h = VoiceHarness(settings=VoiceSettings(first_phrase_words=3))
    h.voice.say("Here is the weather for today in Delhi.")
    h.settle()
    assert h.tts.spoken[0] == "Here is the"
    h.close()


# VAD-gated pause decodes.


def speech_until(seconds):
    """Trailing silence of a buffer whose speech ends at `seconds`."""

    def silence(pcm):
        total = len(pcm) / BYTES_PER_SECOND
        return None if total <= 0 else max(0.0, total - seconds)

    return silence


async def _wait(condition, limit=3.0):
    import asyncio

    async with asyncio.timeout(limit):
        while not condition():  # noqa: ASYNC110 (test-only wait on fake state)
            await asyncio.sleep(0.01)


async def test_a_pause_decode_is_reused_at_release_when_nothing_was_said_after():
    stt = FakeStt(text="open the weather page")
    stt.silence = speech_until(1.0)
    h = VoiceHarness(stt=stt, settings=VoiceSettings(vad_partials=True))
    h.voice.press()
    h.mic.speak(1.6)
    await _wait(lambda: len(stt.finals) == 1)
    assert stt.partials == []  # No timer partials in this mode.
    h.voice.release()
    h.settle()
    assert len(stt.finals) == 1  # Reused: no decode after release.
    assert h.view()["final"]["text"] == "open the weather page"
    h.close()


async def test_speech_after_the_pause_decode_is_decoded_again_never_stale():
    stt = FakeStt(text="open the weather page")
    stt.silence = speech_until(1.0)
    h = VoiceHarness(stt=stt, settings=VoiceSettings(vad_partials=True))
    h.voice.press()
    h.mic.speak(1.6)
    await _wait(lambda: len(stt.finals) == 1)
    stt.silence = speech_until(2.5)  # More speech arrived after the decoded part.
    stt.text = "open the weather page for Delhi"
    h.mic.speak(1.0)
    h.voice.release()
    h.settle()
    assert len(stt.finals) >= 2
    assert h.view()["final"]["text"] == "open the weather page for Delhi"
    h.close()


async def test_no_pause_decode_without_a_pause():
    stt = FakeStt()
    stt.silence = lambda pcm: 0.05  # Still speaking.
    h = VoiceHarness(stt=stt, settings=VoiceSettings(vad_partials=True))
    h.voice.press()
    h.mic.speak(1.0)
    import asyncio

    await asyncio.sleep(0.6)
    assert stt.finals == [] and stt.partials == []
    h.voice.release()
    h.settle()
    assert len(stt.finals) == 1
    h.close()


async def test_cpu_large_model_gets_no_pause_decodes():
    stt = FakeStt()
    stt.device = "cpu"
    stt.silence = speech_until(0.5)
    h = VoiceHarness(stt=stt, settings=VoiceSettings(vad_partials=True))
    h.voice.press()
    h.mic.speak(1.2)
    import asyncio

    await asyncio.sleep(0.6)
    assert stt.finals == []
    h.voice.release()
    h.settle()
    assert len(stt.finals) == 1
    h.close()


async def test_default_mode_keeps_timer_partials():
    stt = FakeStt(partial_text="open the")
    h = VoiceHarness(stt=stt)
    h.voice.press()
    h.mic.speak(1.0)
    await _wait(lambda: len(stt.partials) >= 1)
    h.voice.release()
    h.settle()
    assert len(stt.finals) == 1
    h.close()


# Small CPU model.


def test_small_cpu_model_files_are_pinned_to_one_commit_and_never_default():
    assert models.SMALL_EN_FILES and not set(models.SMALL_EN_FILES) & set(models.FILES)
    assert len(models.SMALL_EN_REVISION) == 40
    names = {f.path.rsplit("/", 1)[1] for f in models.SMALL_EN_FILES}
    assert names == {"config.json", "model.bin", "tokenizer.json", "vocabulary.txt"}
    for f in models.SMALL_EN_FILES:
        assert f.path.startswith(models.SMALL_EN_DIR + "/")
        assert f"/resolve/{models.SMALL_EN_REVISION}/" in f.url
        assert urlsplit(f.url).hostname in models.SOURCES and f.url.startswith("https://")
        assert len(f.sha256) == 64 and f.size > 0
    model = next(f for f in models.SMALL_EN_FILES if f.path.endswith("model.bin"))
    assert model.sha256 == "62b2a45b05ee59acb4a5341b33ee35e041395d378d418a18acfe4c9e768ee37a"
    assert model.size == 483_545_366


def test_setup_downloads_the_same_on_every_computer(monkeypatch, tmp_path):
    asked = []
    usual = models.PARAKEET_FILES + models.KOKORO_FILES + models.WAKE_FILES
    large, small = models.WHISPER_FILES, models.SMALL_EN_FILES
    monkeypatch.setattr(models, "model_root", lambda: tmp_path)
    monkeypatch.setattr(models, "setup", lambda root, files, client: asked.append(files) or 0)
    for argv, expected in (
        ([], usual),
        (["--cpu-small"], usual + small),
        (["--large", "--cpu-small"], usual + large + small),
    ):
        monkeypatch.setattr("sys.argv", ["zoro-voice-setup", *argv])
        with pytest.raises(SystemExit) as done:
            models.main()
        assert done.value.code == 0 and asked[-1] == expected
    monkeypatch.setattr("sys.argv", ["zoro-voice-setup", "--everything"])
    with pytest.raises(SystemExit) as done:
        models.main()
    assert done.value.code == 2


def test_the_default_is_the_small_model_on_the_cpu_when_it_is_installed(tmp_path):
    large, small = tmp_path / models.WHISPER_DIR, tmp_path / models.SMALL_EN_DIR
    for settings, missing, expected in (
        (VoiceSettings(), [], small),
        (VoiceSettings(), ["whisper-small.en/model.bin: missing"], large),
        (VoiceSettings(cpu_model="large-v3-turbo"), [], large),
        (VoiceSettings(language="auto"), [], large),
    ):
        found = whisper_folders(tmp_path, settings, check=lambda files, m=missing: m)
        assert found == (large, expected, None)


@pytest.mark.parametrize("cuda", [None, "no CUDA device"])
@pytest.mark.parametrize(
    "installed", [{"small"}, {"large"}, {"large", "small"}, set(), {"new", "large"}]
)
def test_voice_loads_with_whichever_speech_model_is_installed(
    tmp_path, monkeypatch, cuda, installed
):
    loaded, off = [], []

    class Whisper(FakeStt):
        def __init__(self, folder, language, *, cpu_folder=None):
            super().__init__()
            self.device, self.problem = ("cpu", cuda) if cuda else ("cuda", None)
            loaded.append((cpu_folder or folder) if cuda else folder)

    def problems(root, files=(), deep=True):
        if files == models.WHISPER_FILES:
            return [] if "large" in installed else ["large missing"]
        if files == models.PARAKEET_FILES:
            return [] if "new" in installed else ["new missing"]
        if files == models.SMALL_EN_FILES:
            return [] if "small" in installed else ["small missing"]
        return []

    class Parakeet(FakeStt):
        def __init__(self, folder, language):
            super().__init__()
            loaded.append(folder)

    monkeypatch.setattr(engines, "WhisperEngine", Whisper)
    monkeypatch.setattr(engines, "ParakeetEngine", Parakeet)
    monkeypatch.setattr(loader, "cuda_problem", lambda: cuda)
    monkeypatch.setattr(loader, "load_wake", lambda *args: None)
    monkeypatch.setattr(models, "problems", problems)

    class Controller:
        closed = False
        unavailable = staticmethod(off.append)

        def ready(self, stt, tts, *, notice):
            self.notice = notice

    controller = Controller()
    loader.load(controller, tmp_path, VoiceSettings(), speech=False)
    if not installed:
        assert not loaded and "zoro-voice-setup" in off[0]
        return
    if "new" in installed:
        assert loaded == [tmp_path / models.PARAKEET_DIR] and controller.notice is None
        loader.load(controller, tmp_path, VoiceSettings(cpu_model="large-v3-turbo"), speech=False)
        loader.load(controller, tmp_path, VoiceSettings(language="auto"), speech=False)
        assert loaded[1:] == [tmp_path / models.WHISPER_DIR] * 2
        return
    assert "zoro-voice-setup" in controller.notice  # It works, and there is something better.
    name = models.SMALL_EN_DIR
    if installed == {"large"} or (cuda is None and "large" in installed):
        name = models.WHISPER_DIR
    assert loaded == [tmp_path / name] and not off
    assert ("slow" in (controller.notice or "")) == (cuda is not None and installed == {"large"})


def test_small_model_is_used_only_on_the_cpu_and_only_when_verified(tmp_path):
    cuda, cpu, notice = whisper_folders(
        tmp_path, VoiceSettings(cpu_model="small.en"), check=lambda files: []
    )
    assert cuda == tmp_path / models.WHISPER_DIR and cpu == tmp_path / models.SMALL_EN_DIR
    assert notice is None
    cuda, cpu, notice = whisper_folders(
        tmp_path,
        VoiceSettings(cpu_model="small.en"),
        check=lambda files: ["whisper-small.en/model.bin: wrong size or SHA-256"],
    )
    assert cpu == tmp_path / models.WHISPER_DIR
    assert notice is not None and "--cpu-small" in notice


class _Factory:
    def __init__(self, fail_cuda=False):
        self.loads, self.fail_cuda = [], fail_cuda

    def __call__(self, path, *, device, compute_type, **options):
        self.loads.append((path, device))
        if device == "cuda" and self.fail_cuda:
            raise RuntimeError("cuda failed")
        return object()


def test_choose_whisper_loads_the_cpu_folder_only_on_the_cpu():
    factory = _Factory(fail_cuda=True)
    loaded = engines.choose_whisper(
        "big", factory, cuda_problem=None, warm=lambda m: None, cpu_folder="small"
    )
    assert factory.loads == [("big", "cuda"), ("small", "cpu")] and loaded.device == "cpu"
    assert loaded.small
    factory = _Factory()
    loaded = engines.choose_whisper(
        "big", factory, cuda_problem=None, warm=lambda m: None, cpu_folder="small"
    )
    assert factory.loads == [("big", "cuda")] and not loaded.small
    factory = _Factory(fail_cuda=True)
    loaded = engines.choose_whisper("big", factory, cuda_problem=None, warm=lambda m: None)
    assert factory.loads[-1] == ("big", "cpu") and not loaded.small


def test_timing_table_separates_first_model_text_from_voice_rendering():
    import runpy
    from pathlib import Path

    measure = runpy.run_path(str(Path(__file__).parents[1] / "scripts/measure_first_word.py"))
    parts = measure["split_latency"](0.0, 0.4, 0.5, 1.2, 1.8, 2.0)
    assert parts == {
        "recognition ms": 400,
        "dispatch ms": 100,
        "first text ms": 700,
        "phrase wait ms": 600,
        "synthesis and playback ms": 200,
    }
    assert sum(parts.values()) == 2000
