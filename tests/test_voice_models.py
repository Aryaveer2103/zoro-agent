"""Phase 4 M1: pinned voice model files, `zoro-voice-setup`, lazy imports, CUDA probe (D28, D29)."""

import hashlib
import json
import subprocess
import sys
from urllib.parse import urlsplit

import httpx
import pytest

from zoro.voice import engines, models
from zoro.voice.models import FILES, ModelFile, ModelRefused, download, problems


def fake_file(path="x/model.bin", content=b"model bytes", url="https://huggingface.co/x/model.bin"):
    return ModelFile(path, url, hashlib.sha256(content).hexdigest(), len(content))


def client_serving(content, seen=None):
    def handle(request):
        if seen is not None:
            seen.append(str(request.url))
        return httpx.Response(200, content=content)

    return httpx.Client(transport=httpx.MockTransport(handle))


def test_every_model_file_has_a_pinned_sha256_size_and_official_https_source():
    assert FILES
    paths = [f.path for f in FILES]
    assert len(set(paths)) == len(paths)
    for f in FILES:
        assert len(f.sha256) == 64 and int(f.sha256, 16) >= 0 and f.sha256 == f.sha256.lower()
        assert f.size > 0
        url = urlsplit(f.url)
        assert url.scheme == "https" and url.hostname in models.SOURCES
        assert "/" in f.path and ".." not in f.path.split("/") and not f.path.startswith("/")


def test_speech_model_sources_pin_a_revision_not_a_branch():
    assert set(models.PARAKEET_FILES) <= set(FILES)
    for f in models.PARAKEET_FILES:
        assert f"/resolve/{models.PARAKEET_REVISION}/" in f.url
        assert f.path.startswith(models.PARAKEET_DIR + "/") and len(f.sha256) == 64
    whisper = models.WHISPER_FILES
    assert {f.path.rsplit("/", 1)[1] for f in whisper} >= {"model.bin", "config.json"}
    for f in whisper:
        assert (
            f"/resolve/{models.WHISPER_REVISION}/" in f.url and len(models.WHISPER_REVISION) == 40
        )


def test_model_root_is_under_localappdata(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert models.model_root() == tmp_path / "Zoro" / "models"
    monkeypatch.delenv("LOCALAPPDATA")
    monkeypatch.setattr("sys.platform", "win32")  # D127: Linux uses XDG (test_shell_linux.py).
    with pytest.raises(ModelRefused, match="LOCALAPPDATA"):
        models.model_root()


def test_download_keeps_a_file_whose_hash_matches(tmp_path):
    f = fake_file()
    download(f, tmp_path, client_serving(b"model bytes"))
    assert (tmp_path / "x" / "model.bin").read_bytes() == b"model bytes"
    assert list((tmp_path / "x").iterdir()) == [tmp_path / "x" / "model.bin"]


def test_model_file_with_a_wrong_hash_is_refused(tmp_path):
    """Security: a download whose SHA-256 differs from the pinned hash is refused and removed."""
    f = fake_file()
    with pytest.raises(ModelRefused, match="SHA-256"):
        download(f, tmp_path, client_serving(b"model bytez"))
    assert not (tmp_path / "x" / "model.bin").exists()
    assert list((tmp_path / "x").iterdir()) == []


def test_a_download_larger_than_the_pinned_size_is_cut_and_refused(tmp_path):
    f = fake_file()
    with pytest.raises(ModelRefused, match="bytes"):
        download(f, tmp_path, client_serving(b"model bytes" * 1000))
    assert list((tmp_path / "x").iterdir()) == []


def test_an_installed_file_with_a_wrong_hash_is_reported_and_never_loaded(tmp_path):
    """Security: the shell verifies the files before loading; a changed file stops voice."""
    good, bad = fake_file("a/good.bin", b"good"), fake_file("a/bad.bin", b"bad")
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "good.bin").write_bytes(b"good")
    (tmp_path / "a" / "bad.bin").write_bytes(b"BAD")
    assert problems(tmp_path, (good, bad)) == ["a/bad.bin: wrong size or SHA-256"]
    missing = fake_file("a/missing.bin", b"m")
    assert problems(tmp_path, (missing,), deep=False) == ["a/missing.bin: missing"]


def test_setup_downloads_missing_files_skips_verified_ones_and_refuses_a_mismatch(tmp_path, capsys):
    present, absent = fake_file("m/a.bin", b"aaa"), fake_file("m/b.bin", b"bbb")
    (tmp_path / "m").mkdir()
    (tmp_path / "m" / "a.bin").write_bytes(b"aaa")
    seen = []
    assert models.setup(tmp_path, (present, absent), client_serving(b"bbb", seen)) == 0
    assert seen == [absent.url]
    assert (tmp_path / "m" / "b.bin").read_bytes() == b"bbb"
    (tmp_path / "m" / "b.bin").unlink()
    assert models.setup(tmp_path, (present, absent), client_serving(b"xxx")) == 1
    assert "refused" in capsys.readouterr().err
    assert not (tmp_path / "m" / "b.bin").exists()


def test_missing_models_message_names_the_setup_command(tmp_path):
    text = models.missing_message(["whisper-large-v3-turbo/model.bin: missing"])
    assert "zoro-voice-setup" in text and "model.bin" in text


VOICE_MODULES = ["zoro.voice.models", "zoro.voice.engines", "zoro.voice.settings"]
VOICE_MODULES += ["zoro.voice.audio", "zoro.voice.controller", "zoro.voice.loader"]
VOICE_MODULES += ["zoro.voice.evaluate"]


def test_voice_and_shell_modules_import_no_engine_library():
    """D28: engines are imported lazily, so tests, mypy and the CLI work without them."""
    heavy = ["faster_whisper", "ctranslate2", "kokoro_onnx", "sounddevice"]
    heavy += ["numpy", "onnxruntime"]
    code = (
        "import sys, json\n"
        "import zoro.cli, zoro.shell.app\n"
        f"import {', '.join(VOICE_MODULES)}\n"
        f"print(json.dumps([m for m in {heavy!r} if m in sys.modules]))\n"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert json.loads(out.stdout) == []


class FakeWhisper:
    def __init__(self, fail_cuda=False):
        self.fail_cuda = fail_cuda
        self.loads = []

    def __call__(self, path, *, device, compute_type, **options):
        self.loads.append((device, compute_type))
        if device == "cuda" and self.fail_cuda:
            raise RuntimeError("Library cublas64_12.dll is not found or cannot be loaded")
        return object()


def test_whisper_loads_on_cuda_int8_float16_when_cuda_works():
    factory = FakeWhisper()
    loaded = engines.choose_whisper("m", factory, cuda_problem=None, warm=lambda model: None)
    assert (loaded.device, loaded.problem) == ("cuda", None)
    assert factory.loads == [("cuda", "int8_float16")]


def test_whisper_falls_back_to_cpu_int8_when_cuda_or_cudnn_fails():
    factory = FakeWhisper(fail_cuda=True)
    loaded = engines.choose_whisper("m", factory, cuda_problem=None, warm=lambda model: None)
    assert loaded.device == "cpu" and "cublas64_12" in loaded.problem
    assert factory.loads == [("cuda", "int8_float16"), ("cpu", "int8")]
    assert engines.SLOW_MODE == "slow speech mode (CPU)"


def test_whisper_falls_back_when_the_warm_up_decode_fails_on_cuda():
    """cuDNN is loaded at the first decode, not at model load."""
    factory = FakeWhisper()
    calls = []

    def warm(model):
        calls.append(model)
        if len(calls) == 1:
            raise RuntimeError("Could not load library cudnn_ops64_9.dll")

    loaded = engines.choose_whisper("m", factory, cuda_problem=None, warm=warm)
    assert loaded.device == "cpu" and "cudnn_ops64_9" in loaded.problem
    assert factory.loads == [("cuda", "int8_float16"), ("cpu", "int8")]


def test_whisper_skips_cuda_when_the_probe_found_no_cuda_libraries():
    factory = FakeWhisper()
    loaded = engines.choose_whisper(
        "m", factory, cuda_problem="cudnn64_9.dll not found", warm=lambda model: None
    )
    assert loaded.device == "cpu" and loaded.problem == "cudnn64_9.dll not found"
    assert factory.loads == [("cpu", "int8")]
