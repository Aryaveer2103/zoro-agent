"""D127 L3: voice on Linux. CUDA comes from the cu12 wheels' lib folders, else the CPU with the
reason; push-to-talk arrives from the window button or `zoro-shell --voice`; voice never approves
(that rule's own tests are unchanged: tests/test_voice_*). Real microphone/speaker/model tests stay
behind the `windows_audio` / `voice_models` markers, which run on Linux too when selected."""

import sys
import types
from pathlib import Path

import pytest

from zoro.voice import engines

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux voice")


@pytest.fixture
def wheels(tmp_path, monkeypatch):
    """A stand-in installed `nvidia` namespace package with the cu12 wheels' lib folders."""
    base = tmp_path / "nvidia"
    for package, name in engines._LINUX_CUDA:
        folder = base / package / "lib"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes(b"\x7fELF")
    spec = types.SimpleNamespace(submodule_search_locations=[str(base)])
    monkeypatch.setattr(engines.importlib.util, "find_spec", lambda name: spec)
    return base


def test_every_library_loads_in_order_from_the_wheel_folders(wheels):
    loaded = []
    assert engines._linux_cuda_problem(load=loaded.append, device_count=lambda: 1) is None
    assert [Path(p).name for p in loaded] == [name for _, name in engines._LINUX_CUDA]
    assert all(Path(p).parent.parent.parent == wheels for p in loaded)


def test_a_missing_wheel_library_is_the_cpu_reason(wheels):
    (wheels / "cudnn" / "lib" / "libcudnn.so.9").unlink()
    reason = engines._linux_cuda_problem(load=lambda p: None, device_count=lambda: 1)
    assert reason == "libcudnn.so.9 not found (the nvidia-cudnn-cu12 wheel)"


def test_a_library_that_does_not_load_is_the_cpu_reason(wheels):
    def broken(path):
        if path.endswith("libcublas.so.12"):
            raise OSError("undefined symbol")
        return None

    reason = engines._linux_cuda_problem(load=broken, device_count=lambda: 1)
    assert reason.startswith("libcublas.so.12 did not load")


@pytest.mark.parametrize(
    ("count", "expected"),
    [(lambda: 0, "no CUDA device"), (lambda: 1 / 0, "CUDA unavailable: ZeroDivisionError")],
)
def test_no_device_or_a_driver_error_is_the_cpu_reason(wheels, count, expected):
    assert engines._linux_cuda_problem(load=lambda p: None, device_count=count).startswith(expected)


def test_no_nvidia_package_at_all_is_the_cpu_reason(monkeypatch):
    monkeypatch.setattr(engines.importlib.util, "find_spec", lambda name: None)
    assert "not found" in engines._linux_cuda_problem(load=lambda p: None)


def test_cuda_problem_takes_the_linux_path_on_linux(monkeypatch):
    seen = []
    monkeypatch.setattr(engines, "_linux_cuda_problem", lambda: seen.append(1) or "reason")
    assert engines.cuda_problem() == "reason" and seen == [1]


def test_the_cpu_fallback_is_said_with_its_reason(tmp_path, monkeypatch):
    """The loader's notice names the CPU and, on Linux, why CUDA was not used."""
    from zoro.voice import loader, models
    from zoro.voice.settings import VoiceSettings

    class Engine:
        device, problem = "cpu", "libcudnn.so.9 not found (the nvidia-cudnn-cu12 wheel)"

        def __init__(self, *args, **kwargs):
            pass

    class Controller:
        closed = False
        notice = None

        def ready(self, stt, tts, notice=None):
            self.notice = notice

        def unavailable(self, text):
            raise AssertionError(text)

        def wake_unavailable(self, text):
            pass

    fake = types.SimpleNamespace(WhisperEngine=Engine, KokoroEngine=Engine, ParakeetEngine=Engine)
    monkeypatch.setattr(loader, "cuda_problem", lambda: Engine.problem)
    monkeypatch.setitem(sys.modules, "zoro.voice.engines", fake)
    monkeypatch.setattr(models, "problems", lambda root, files: [])
    monkeypatch.setattr(loader, "load_wake", lambda *a: None)
    controller = Controller()
    settings = VoiceSettings(cpu_model="large-v3-turbo")
    loader.load(controller, tmp_path, settings, speech=True)
    assert controller.notice == (
        "slow speech mode (CPU): libcudnn.so.9 not found (the nvidia-cudnn-cu12 wheel)"
    )


def test_voice_setup_and_eval_run_on_linux(monkeypatch, tmp_path, capsys):
    """The entry points no longer refuse on Linux: setup reaches its usage check."""
    from zoro.voice import models

    monkeypatch.setattr(sys, "argv", ["zoro-voice-setup", "--bogus"])
    with pytest.raises(SystemExit) as caught:
        models.main()
    assert caught.value.code == 2 and "usage" in capsys.readouterr().err


def test_push_to_talk_from_the_socket_never_approves(tmp_path, monkeypatch):
    """`zoro-shell --voice` only presses/releases the talk control; it carries no decision."""
    from zoro.shell import unix_instance

    assert unix_instance.COMMANDS == frozenset(
        {"toggle", "quick", "voice", "stop", "version", "show", "replace"}
    )
    source = Path(unix_instance.__file__).read_text()
    assert "approve" not in source.replace("no approval", "").replace("never approves", "")
