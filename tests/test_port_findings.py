"""Linux port findings F-L2-1, F-L2-2, F-FINAL-1, F-L3-1 and F-L3-2 (red first).

Each test pins the bug itself; Windows behaviour is asserted unchanged where a Windows twin
exists."""

import subprocess
import sys
import textwrap

import pytest

# ---------------------------------------------------------------- F-L2-1: no model at start


def _session(tmp_path, model, **extra):
    from test_memory_session import Browser

    from zoro.agent.runtime import RuntimeConfig
    from zoro.session import open_session

    return open_session(
        RuntimeConfig(),
        model=model,
        base_url="http://127.0.0.1:9",
        api_key="",
        artifact_root=tmp_path / "artifacts",
        headless=True,
        browser_factory=Browser,
        **extra,
    )


async def test_a_provider_factory_session_builds_no_provider_with_an_empty_model(
    tmp_path, monkeypatch
):
    """The shell starts with no model (D78/U.2): the hub builds the real provider later, so the
    session must not construct a default one from the empty name."""
    from zoro import session as session_module

    built = []
    real = session_module.CompatibleProvider

    class Recording(real):  # type: ignore[valid-type, misc]
        def __init__(self, *args, **kwargs):
            built.append(kwargs.get("model"))
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(session_module, "CompatibleProvider", Recording)
    marker = object()

    async def factory(client):
        return marker

    async with _session(tmp_path, "", provider_factory=factory) as session:
        assert session.model is marker
    assert built == []


async def test_a_provider_factory_session_still_works_with_a_model_name(tmp_path):
    marker = object()

    async def factory(client):
        return marker

    async with _session(tmp_path, "some-model", provider_factory=factory) as session:
        assert session.model is marker


async def test_without_a_provider_factory_an_empty_model_is_still_refused(tmp_path):
    with pytest.raises(ValueError, match="model name is required"):
        async with _session(tmp_path, ""):
            pass


async def test_the_hub_provider_chain_starts_with_no_model(tmp_path, monkeypatch):
    """The shell's own factory: a hub with no choice, through the real open_session."""
    from test_model_credentials import Vault

    from zoro.intelligence.generative.base import ProviderError
    from zoro.intelligence.generative.credentials import CredentialStore
    from zoro.intelligence.generative.hub import ModelHub

    holder = []

    async def factory(client):
        hub = ModelHub(
            client, store=CredentialStore(backend=Vault()), verified_path=tmp_path / "v.json"
        )
        await hub.initialize(None)
        holder.append(hub)
        return hub

    async with _session(tmp_path, "", provider_factory=factory) as session:
        assert session.model is holder[0]
        assert holder[0].view()["selected"] is None
        with pytest.raises(ProviderError, match="Choose a model"):
            await holder[0].generate(None)


# ------------------------------------------------- F-L2-2: a shell that dies early leaves nothing

LINGER = textwrap.dedent(
    """
    import sys, threading
    from zoro.shell import app

    blocked = threading.Event()
    threading.Thread(target=blocked.wait, name="stuck-bridge-reply").start()  # non-daemon
    app.finish_process(int(sys.argv[1]))
    print("NOT REACHED")
    """
)


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux shell exit")
@pytest.mark.parametrize("code", [0, 1, 2])
def test_finish_process_ends_the_process_with_a_non_daemon_thread_still_blocked(code):
    done = subprocess.run(
        [sys.executable, "-c", LINGER, str(code)], capture_output=True, text=True, timeout=20
    )
    assert done.returncode == code
    assert "NOT REACHED" not in done.stdout


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux shell exit")
def test_finish_process_flushes_what_was_written_before_it_ends():
    script = LINGER.replace(
        "app.finish_process", "print('last words', flush=False); app.finish_process"
    )
    done = subprocess.run(
        [sys.executable, "-c", script, "0"], capture_output=True, text=True, timeout=20
    )
    assert done.stdout.strip() == "last words"


def test_finish_process_returns_when_no_other_thread_lingers(monkeypatch):
    import threading

    from zoro.shell import app

    monkeypatch.setattr(threading, "enumerate", lambda: [threading.main_thread()])
    assert app.finish_process(3, exit_process=lambda code: pytest.fail("must not exit")) is None


def test_finish_process_never_forces_the_exit_on_windows(monkeypatch):
    import threading

    from zoro import platform
    from zoro.shell import app

    stuck = threading.Event()
    thread = threading.Thread(target=stuck.wait, daemon=False)
    thread.start()
    try:
        monkeypatch.setattr(platform, "current", lambda: platform.System.WINDOWS)
        app.finish_process(0, exit_process=lambda code: pytest.fail("Windows exits as before"))
    finally:
        stuck.set()
        thread.join(2)


def test_main_releases_the_instance_and_then_finishes_the_process(monkeypatch):
    from zoro.shell import app

    order = []

    class Instance:
        def release(self):
            order.append("release")

    monkeypatch.setattr(app, "parse_args", lambda: type("A", (), {"model": "", "hotkey": "x"})())
    monkeypatch.setattr(app.platform, "exit_unless_available", lambda feature: None)
    monkeypatch.setattr(app, "single_instance", lambda hotkey: Instance())
    monkeypatch.setattr(app, "_run", lambda args: order.append("run") or 1)
    monkeypatch.setattr(app, "finish_process", lambda code: order.append(("finish", code)))
    with pytest.raises(SystemExit) as stop:
        app.main()
    assert order == ["run", "release", ("finish", 1)]
    assert stop.value.code == 1


REAL = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="the real Linux shell (marker linux_gui)"
)


@REAL
@pytest.mark.linux_gui
def test_the_real_shell_that_dies_in_its_first_second_leaves_no_process(tmp_path):
    """A worker that fails at once (a workspace folder that does not exist) must end the whole
    process group, remove its socket and exit non-zero. Owner command:
    .venv/bin/python -m pytest -m linux_gui tests/test_port_findings.py -q"""
    import os
    import signal
    import time
    from pathlib import Path

    runtime = tmp_path / "run"
    runtime.mkdir(mode=0o700)
    env = {
        **os.environ,
        "XDG_RUNTIME_DIR": str(runtime),
        "XDG_DATA_HOME": str(tmp_path / "data"),
        "XDG_CONFIG_HOME": str(tmp_path / "config"),
        "XDG_CACHE_HOME": str(tmp_path / "cache"),
    }
    real_runtime = os.environ.get("XDG_RUNTIME_DIR", "")
    if real_runtime and not os.environ.get("WAYLAND_DISPLAY", "/").startswith("/"):
        env["WAYLAND_DISPLAY"] = str(Path(real_runtime) / os.environ["WAYLAND_DISPLAY"])
    command = [
        sys.executable,
        "-c",
        "from zoro.shell.app import main; main()",
        "--model",
        "ollama:qwen3:4b",
        "--no-voice",
        "--workspace-root",
        str(tmp_path / "missing"),
    ]
    process = subprocess.Popen(
        command, env=env, start_new_session=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE
    )
    group = process.pid
    try:
        try:
            _, err = process.communicate(timeout=30)
        except subprocess.TimeoutExpired:
            pytest.fail("the shell is still running 30 s after its worker died")
        assert process.returncode == 1, err[-2000:]
        assert b"Zoro shell stopped" in err
        time.sleep(0.5)
        with pytest.raises(ProcessLookupError):
            os.killpg(group, 0)  # No process of the shell's group is left (WebKit helpers too).
        assert not list(runtime.rglob("*.sock")) and not [
            p for p in runtime.rglob("*") if p.is_socket()
        ]
    finally:
        try:
            os.killpg(group, signal.SIGKILL)
        except ProcessLookupError:
            pass


# ------------------------------------------------------------- F-FINAL-1: g5-a never vacuous


def _run_g5(monkeypatch, capsys, results):
    from zoro.evals import gate

    monkeypatch.setattr(sys, "argv", ["gate", "g5-a"])
    monkeypatch.setattr(gate, "run_desktop_item", lambda name: results[name])
    with pytest.raises(SystemExit) as stop:
        gate.main()
    return stop.value.code, capsys.readouterr().out.splitlines()


def test_a_refused_store_says_why_and_other_errors_only_their_names():
    from zoro.shell.app import _why
    from zoro.storage import FormatRefused

    assert "is a link" in _why(FormatRefused("A store path is a link; the file was left untouched"))
    assert _why(RuntimeError("sk-secret")) == "RuntimeError"


def test_g5_a_reports_skipped_when_a_desktop_item_ran_no_test(monkeypatch, capsys):
    code, lines = _run_g5(
        monkeypatch,
        capsys,
        {
            "desktop offline tests": (True, "68 passed"),
            "desktop real UIA tasks": (True, "no summary"),
        },
    )
    assert lines[0] == "PASS desktop offline tests (68 passed)"
    assert lines[1] == "SKIPPED desktop real UIA tasks (no summary)"
    assert lines[-1].startswith("SKIPPED g5-a")
    assert not any(line.startswith("PASS g5-a") for line in lines)
    assert code == 3  # Neither the pass code (0) nor the failure code (1).


def test_g5_a_reports_skipped_when_every_test_was_skipped(monkeypatch, capsys):
    code, lines = _run_g5(
        monkeypatch,
        capsys,
        {
            "desktop offline tests": (True, "3 skipped"),
            "desktop real UIA tasks": (True, "9 skipped"),
        },
    )
    assert [line.split(" (")[0] for line in lines[:2]] == [
        "SKIPPED desktop offline tests",
        "SKIPPED desktop real UIA tasks",
    ]
    assert lines[-1].startswith("SKIPPED g5-a") and code == 3


def test_g5_a_a_failure_stays_a_failure_even_beside_a_skip(monkeypatch, capsys):
    code, lines = _run_g5(
        monkeypatch,
        capsys,
        {
            "desktop offline tests": (False, "1 failed, 5 passed"),
            "desktop real UIA tasks": (True, "no summary"),
        },
    )
    assert code == 1
    assert lines[0] == "FAIL desktop offline tests (1 failed, 5 passed)"
    assert not any(line.startswith("SKIPPED g5-a") for line in lines)


def test_g5_a_all_passing_output_and_exit_are_unchanged(monkeypatch, capsys):
    code, lines = _run_g5(
        monkeypatch,
        capsys,
        {
            "desktop offline tests": (True, "68 passed"),
            "desktop real UIA tasks": (True, "15 passed, 1 skipped"),
        },
    )
    assert code == 0
    assert lines == [
        "PASS desktop offline tests (68 passed)",
        "PASS desktop real UIA tasks (15 passed, 1 skipped)",
    ]


@pytest.mark.parametrize(
    "stdout,summary",
    [
        ("....\n4 skipped in 0.01s\n", "4 skipped"),
        ("....\n8 passed, 1 skipped in 2.50s\n", "8 passed, 1 skipped"),
        ("", "no summary"),
    ],
)
def test_the_real_item_summary_names_an_all_skipped_run(monkeypatch, stdout, summary):
    from zoro.evals import gate

    monkeypatch.setattr(
        gate.subprocess,
        "run",
        lambda command, **kwargs: subprocess.CompletedProcess(command, 0, stdout, ""),
    )
    assert gate.run_desktop_item("desktop real UIA tasks") == (True, summary)


# ------------------------------------------------ F-L3-1: the voice-ready wording per platform


def _ready_text(monkeypatch, system):
    from voice_fakes import FakeStt, FakeTts

    from zoro import platform
    from zoro.voice.controller import VoiceController

    monkeypatch.setattr(platform, "current", lambda: system)
    from test_voice_lifecycle import bare

    voice, _, log = bare()
    voice.ready(FakeStt(), FakeTts())
    return [e["text"] for e in log.read(0)["events"] if "Voice ready" in e["text"]], VoiceController


def test_voice_ready_says_the_voice_bind_on_linux(monkeypatch):
    from zoro import platform

    texts, _ = _ready_text(monkeypatch, platform.System.LINUX)
    assert texts == [
        "Voice ready (cuda); use the `zoro-shell --voice` bind to speak (docs/USER_GUIDE.md)"
    ]
    assert "hotkey" not in texts[0]


def test_voice_ready_wording_is_unchanged_on_windows(monkeypatch):
    from zoro import platform

    texts, _ = _ready_text(monkeypatch, platform.System.WINDOWS)
    assert texts == ["Voice ready (cuda); hold the talk hotkey to speak"]


@pytest.mark.parametrize(
    "system,expected",
    [
        ("WINDOWS", "Release the talk hotkey when you have finished"),
        ("LINUX", "Run `zoro-shell --voice` again when you have finished"),
    ],
)
def test_the_listening_hint_follows_the_platform(monkeypatch, system, expected):
    from test_voice_lifecycle import bare
    from voice_fakes import FakeStt, FakeTts

    from zoro import platform

    monkeypatch.setattr(platform, "current", lambda: platform.System[system])
    voice, _, log = bare()
    voice.ready(FakeStt(), FakeTts())
    voice.press()
    texts = [e["text"] for e in log.read(0)["events"]]
    assert expected in texts


# --------------------------------------------- F-L3-2: no empty "(None)" compute-type field


def test_choose_whisper_reports_the_compute_type_it_loaded():
    from zoro.voice.engines import choose_whisper

    calls = []

    def factory(folder, **kwargs):
        calls.append(kwargs)
        return object()

    gpu = choose_whisper("f", factory, cuda_problem=None, warm=lambda m: None)
    assert (gpu.device, gpu.compute_type, gpu.problem) == ("cuda", "int8_float16", None)
    cpu = choose_whisper("f", factory, cuda_problem="no CUDA device", warm=lambda m: None)
    assert (cpu.device, cpu.compute_type, cpu.problem) == ("cpu", "int8", "no CUDA device")
    assert [c["compute_type"] for c in calls] == ["int8_float16", "int8"]


@pytest.mark.parametrize(
    "device,compute,problem,expected",
    [
        ("cuda", "int8_float16", None, "whisper on cuda (int8_float16)"),
        ("cpu", "int8", "no CUDA device", "whisper on cpu (int8; no CUDA device)"),
        ("cuda", None, None, "whisper on cuda"),
        ("cpu", None, "no CUDA device", "whisper on cpu (no CUDA device)"),
    ],
)
def test_the_whisper_description_prints_only_what_is_known(device, compute, problem, expected):
    from zoro.voice.engines import describe_whisper

    text = describe_whisper(device, compute, problem)
    assert text == expected
    assert "None" not in text and "()" not in text
