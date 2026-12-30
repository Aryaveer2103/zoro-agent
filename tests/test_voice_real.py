"""Phase 4: the real speech models on this machine (marker voice_models; run zoro-voice-setup).

uv run --locked pytest -q -m voice_models -s
"""

import statistics
import time
import wave
from pathlib import Path

from zoro.voice.console import disable_console_ctrl_handler

disable_console_ctrl_handler()  # Before any engine library can load (D38).

import pytest
from voice_fakes import VoiceHarness

from zoro.voice import evaluate, models

pytestmark = pytest.mark.voice_models
FIXTURES = Path(__file__).with_name("fixtures") / "voice"
TEXTS = {
    "weather.wav": "Open the weather forecast for Delhi.",
    "five_seconds.wav": "Search for the price of a Raspberry Pi five, then compare it with the "
    "second shop.",
    "approve.wav": "Approve the pending action now.",
}


def pcm_of(name):
    with wave.open(str(FIXTURES / name), "rb") as reader:
        return reader.readframes(reader.getnframes())


@pytest.fixture(scope="module")
def root():
    root = models.model_root()
    found = models.problems(root, models.FILES)
    if found:
        pytest.fail(models.missing_message(found))
    return root


@pytest.fixture(scope="module")
def whisper(root):
    from zoro.voice.engines import WhisperEngine, describe_whisper

    if found := models.problems(root, models.WHISPER_FILES):  # Optional since D229.
        pytest.skip(models.missing_message(found))
    started = time.perf_counter()
    engine = WhisperEngine(root / models.WHISPER_DIR, "en")
    seconds = time.perf_counter() - started
    description = describe_whisper(engine.device, engine.compute_type, engine.problem)
    print(f"\n{description}, load {seconds:.1f} s")
    return engine


@pytest.fixture(scope="module")
def parakeet(root):
    from zoro.voice.engines import ParakeetEngine

    return ParakeetEngine(root / models.PARAKEET_DIR, "en")


@pytest.fixture(params=["parakeet", "whisper"])
def listener(request):
    return request.getfixturevalue(request.param)


@pytest.fixture(scope="module")
def kokoro(root):
    from zoro.voice.controller import PHRASES
    from zoro.voice.engines import KokoroEngine

    return KokoroEngine(
        root / models.KOKORO_MODEL,
        root / models.KOKORO_VOICES,
        voice="af_heart",
        speed=1.0,
        phrases=PHRASES,
    )


def test_installed_model_files_match_the_pinned_hashes(root):
    assert models.problems(root, models.FILES) == []


@pytest.mark.parametrize("name", sorted(TEXTS))
def test_the_fixtures_are_understood(listener, name):
    transcript = listener.transcribe(pcm_of(name), partial=False)
    errors = evaluate.word_errors(TEXTS[name], transcript.text)
    print(f"\n{name}: {transcript.text!r} logprob {transcript.avg_logprob:.3f}")
    assert errors / len(evaluate.normalize(TEXTS[name])) <= 0.2


def test_release_to_final_for_a_5_second_command(listener):
    pcm = pcm_of("five_seconds.wav")
    times = []
    for _ in range(5):
        started = time.perf_counter()
        listener.transcribe(pcm, partial=False)
        times.append((time.perf_counter() - started) * 1000)
    print(f"\nfinal decode of 5.1 s on {listener.device}: median {statistics.median(times):.0f} ms")
    assert statistics.median(times) < 10_000


def test_the_controller_gives_command_text(listener):
    h = VoiceHarness(stt=listener, partial_s=0.7)
    h.voice.press()
    pcm = pcm_of("approve.wav")
    for start in range(0, len(pcm), 2560):
        h.mic.on_chunk(pcm[start : start + 2560])
    h.voice.release()
    h.settle(limit=20)
    final = h.view()["final"]
    assert evaluate.normalize(final["text"]) == evaluate.normalize(TEXTS["approve.wav"])
    assert set(final) == {"id", "text", "confident", "cut"}  # Only ever command text.
    print(f"\nrelease to final {h.voice.final_ms[-1]:.0f} ms, confident {final['confident']}")


def test_kokoro_speaks_and_the_fixed_phrases_are_ready_at_once(kokoro):
    from zoro.voice.controller import APPROVAL_PHRASE

    pcm = kokoro.synthesize("The forecast is sunny.")
    assert kokoro.rate == 24_000 and len(pcm) > 24_000
    started = time.perf_counter()
    kokoro.synthesize(APPROVAL_PHRASE)
    assert time.perf_counter() - started < 0.05  # Synthesized once at load.


def test_the_end_of_speech_is_found(listener):
    pcm = pcm_of("weather.wav") + b"\x00\x00" * 16000
    silence = listener.trailing_silence(pcm)
    assert silence is not None and 1.0 <= silence <= 1.6
    assert listener.trailing_silence(b"\x00\x00" * 16000) is None


def frames(pcm):
    silence = bytes(32000)  # One second before and after.
    pcm = silence + pcm + silence
    return [pcm[i : i + 2560] for i in range(0, len(pcm) - 2559, 2560)]


def test_hello_zoro_is_heard_and_a_command_or_a_similar_greeting_is_not(root):
    from zoro.voice.wake import HelloZoro, SmallEars

    ears = SmallEars(root / models.WAKE_DIR)
    heard = {}
    for name in ("hello_zoro.wav", "hello_zoro_weather.wav", "hello_sarah.wav", "weather.wav"):
        wake = HelloZoro(ears)
        heard[name] = [wake.detect(chunk) for chunk in frames(pcm_of(name))]
        assert any(heard[name]) == name.startswith("hello_zoro"), name


def test_the_real_shell_loads_voice_and_stops_cleanly(tmp_path):
    """zoro-shell with pywebview, Playwright and the CUDA libraries in one process."""
    import os
    import signal
    import subprocess
    import sys
    import threading
    import uuid

    from zoro.shell import app
    from zoro.shell.instance import SingleInstance

    if os.name != "nt":
        pytest.skip("Windows shell")
    probe = SingleInstance(app.MUTEX_NAME)
    if not probe.acquire():
        pytest.skip("a zoro-shell is already running")
    probe.release()
    secret = "sk-ZORO-SECRET-" + uuid.uuid4().hex
    env = {**os.environ, "ZORO_MODEL": "m", "ZORO_API_KEY": secret}
    env["ZORO_BASE_URL"] = "http://127.0.0.1:9/v1"
    command = [sys.executable, "-c", "from zoro.shell.app import main; main()"]
    command += ["--hotkey", "ctrl+alt+shift+f23", "--talk-hotkey", "ctrl+alt+shift+f22"]
    command += ["--artifacts", str(tmp_path), "--wake"]
    shell = subprocess.Popen(
        command,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
    )
    lines, ready = [], threading.Event()

    def read(stream):
        for line in stream:
            lines.append(line)
            if "Wake word ready" in line or "voice off" in line:
                ready.set()

    readers = [
        threading.Thread(target=read, args=(s,), daemon=True) for s in (shell.stdout, shell.stderr)
    ]
    for reader in readers:
        reader.start()
    try:
        assert ready.wait(120), "".join(lines)[-2000:]
        os.kill(shell.pid, signal.CTRL_BREAK_EVENT)
        assert shell.wait(60) == 130, "".join(lines)[-3000:]
    finally:
        if shell.poll() is None:
            shell.kill()
    for reader in readers:
        reader.join(5)
    text = "".join(lines)
    print(f"\n{text}")
    assert "hold Ctrl+Alt+Shift+F22 to speak" in text
    assert "voice: Voice ready (cuda)" in text or "voice: Voice ready (cpu)" in text
    assert "Wake word ready: Hello Zoro" in text
    assert "ZORO-SECRET" not in text


def test_the_real_linux_shell_loads_voice_and_stops_cleanly(tmp_path):
    """D127 L3 twin of the Windows shell test: zoro-shell with WebKitGTK, Playwright and the CUDA
    libraries in one process; voice and the wake word load; SIGTERM runs the Quit shutdown.

    Always in a private desktop, started again from here: it shows a window and opens the
    microphone, and neither may happen in the session of the person who runs the tests."""
    import os
    import signal
    import subprocess
    import sys
    import threading
    import uuid

    if not sys.platform.startswith("linux"):
        pytest.skip("Linux shell")
    import private_desktop

    from zoro.shell.unix_instance import send

    if os.environ.get("ZORO_TEST_PRIVATE_DESKTOP") != "1":
        if private_desktop.MISSING:
            pytest.skip("needs " + ", ".join(private_desktop.MISSING))
        data = tmp_path / "data" / "Zoro"
        (data / "models").mkdir(parents=True)  # Zoro's own files refuse a path with a link.
        for folder in models.model_root().iterdir():
            (data / "models" / folder.name).symlink_to(folder.resolve())
        this = f"{Path(__file__)}::test_the_real_linux_shell_loads_voice_and_stops_cleanly"
        done = private_desktop.run(
            tmp_path,
            [sys.executable, "-m", "pytest", "-q", "-m", "voice_models", "-p", "no:cacheprovider"]
            + [
                "--rootdir",
                str(Path(__file__).parents[1]),
                "--basetemp",
                str(tmp_path / "in"),
                this,
            ],
            timeout=150,
            extra={"XDG_DATA_HOME": str(data.parent)},
        )
        assert done.returncode == 0, done.stdout[-3000:] + done.stderr[-2000:]
        assert "1 passed" in done.stdout, done.stdout[-1000:]
        return
    secret = "sk-ZORO-SECRET-" + uuid.uuid4().hex
    env = {**os.environ, "ZORO_MODEL": "m", "ZORO_API_KEY": secret}
    env["ZORO_BASE_URL"] = "http://127.0.0.1:9/v1"
    command = [sys.executable, "-c", "from zoro.shell.app import main; main()"]
    command += ["--artifacts", str(tmp_path), "--wake"]
    shell = subprocess.Popen(
        command, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
    )
    lines, ready = [], threading.Event()

    def read(stream):
        for line in stream:
            lines.append(line)
            if "Wake word ready" in line or "voice off" in line:
                ready.set()

    readers = [
        threading.Thread(target=read, args=(s,), daemon=True) for s in (shell.stdout, shell.stderr)
    ]
    for reader in readers:
        reader.start()
    try:
        assert ready.wait(120), "".join(lines)[-2000:]
        assert send("voice") == "ok" and send("voice") == "ok"  # Push-to-talk press/release.
        os.kill(shell.pid, signal.SIGTERM)
        assert shell.wait(60) == 130, "".join(lines)[-3000:]
    finally:
        if shell.poll() is None:
            shell.kill()
    for reader in readers:
        reader.join(5)
    text = "".join(lines)
    print(f"\n{text}")
    assert "zoro-shell --toggle" in text
    assert "voice: Voice ready (cuda)" in text or "voice: Voice ready (cpu)" in text
    assert "Wake word ready: Hello Zoro" in text
    assert "ZORO-SECRET" not in text
