"""D127 L2: the Linux shell's singleton/control socket, command thread and entry point."""

import os
import socket
import stat
import sys
import threading
import time

import pytest

from zoro.shell import unix_instance
from zoro.shell.commands import CommandThread
from zoro.shell.unix_instance import InstanceRefused, UnixSingleInstance, send

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux shell")


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    folder = tmp_path / "run"
    folder.mkdir(mode=0o700)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(folder))
    return folder


def wait_for(predicate, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.01)
    return False


def test_socket_is_private_and_single(runtime):
    first = UnixSingleInstance()
    assert first.acquire()
    try:
        directory = runtime / "zoro"
        assert stat.S_IMODE(directory.stat().st_mode) == 0o700
        info = os.lstat(directory / "shell.sock")
        assert stat.S_ISSOCK(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o600
        first.serve({})
        assert not UnixSingleInstance().acquire()  # The first answers ping.
    finally:
        first.release()
    assert not (runtime / "zoro" / "shell.sock").exists()


def test_stale_socket_of_this_user_is_replaced(runtime):
    (runtime / "zoro").mkdir(mode=0o700)
    stale = socket.socket(socket.AF_UNIX)
    stale.bind(str(runtime / "zoro" / "shell.sock"))
    stale.close()  # Nobody listens: a crashed shell's leftover.
    instance = UnixSingleInstance()
    assert instance.acquire()
    instance.release()


@pytest.mark.parametrize("kind", ["file", "symlink-dir", "open-dir", "not-set"])
def test_unsafe_places_refuse(runtime, tmp_path, monkeypatch, kind):
    directory = runtime / "zoro"
    if kind == "file":
        directory.mkdir(mode=0o700)
        (directory / "shell.sock").write_text("not a socket")
    elif kind == "symlink-dir":
        other = tmp_path / "elsewhere"
        other.mkdir(mode=0o700)
        directory.symlink_to(other)
    elif kind == "open-dir":
        directory.mkdir()
        directory.chmod(0o755)
    else:
        monkeypatch.delenv("XDG_RUNTIME_DIR")
    with pytest.raises(InstanceRefused):
        UnixSingleInstance().acquire()


def test_only_the_known_words_reach_their_handlers(runtime):
    seen = []
    instance = UnixSingleInstance()
    assert instance.acquire()
    instance.serve({"toggle": lambda: seen.append("toggle"), "voice": lambda: seen.append("voice")})
    try:
        assert send("toggle") == "ok"
        assert send("voice") == "ok"
        assert send("approve") == "refused"
        assert send("toggle; rm -rf /") == "refused"
        assert seen == ["toggle", "voice"]
    finally:
        instance.release()
    assert send("toggle") is None  # Nobody runs any more.


def test_no_other_handler_can_be_added(runtime):
    instance = UnixSingleInstance()
    assert instance.acquire()
    try:
        with pytest.raises(ValueError):
            instance.serve({"approve": lambda: None})
    finally:
        instance.release()


def test_another_users_connection_gets_no_answer(runtime, monkeypatch):
    seen = []
    instance = UnixSingleInstance()
    assert instance.acquire()
    real = unix_instance._peer_uid
    instance.serve({"toggle": lambda: seen.append(1)})
    try:
        monkeypatch.setattr(unix_instance, "_peer_uid", lambda c: real(c) + 1)
        assert send("toggle") is None  # The client also refuses a server of another uid.
        monkeypatch.setattr(unix_instance, "_peer_uid", real)
        # Before connecting: the server checks the peer as soon as it accepts.
        monkeypatch.setattr(unix_instance, "_uid", lambda: os.getuid() + 1)
        client = socket.socket(socket.AF_UNIX)
        client.connect(str(runtime / "zoro" / "shell.sock"))
        client.settimeout(2)
        try:
            client.sendall(b"toggle\n")
            reply = client.recv(16)
        except (ConnectionResetError, BrokenPipeError):
            reply = b""  # Closed unread, after or already before the word was sent.
        assert reply == b""  # Dropped without an answer.
        client.close()
        assert seen == []
    finally:
        monkeypatch.setattr(unix_instance, "_uid", os.getuid)
        instance.release()


def test_release_never_removes_another_shells_socket(runtime):
    first = UnixSingleInstance()
    assert first.acquire()
    path = runtime / "zoro" / "shell.sock"
    os.unlink(path)  # Someone replaced it.
    replacement = socket.socket(socket.AF_UNIX)
    replacement.bind(str(path))
    try:
        first.release()
        assert path.exists()
    finally:
        replacement.close()
        path.unlink()


def test_command_thread_runs_posted_commands_in_order_and_stops():
    seen, done = [], threading.Event()

    def run(command):
        seen.append((command, threading.current_thread().name))
        if command == 3:
            done.set()

    thread = CommandThread(on_command=run)
    thread.start()
    assert thread.post(1) and thread.post(2) and thread.post(3)
    assert done.wait(3)
    assert [c for c, _ in seen] == [1, 2, 3] and {n for _, n in seen} == {"zoro-commands"}
    assert thread.set_pause(None) is True and thread.set_pause("ctrl+alt+p") is False
    thread.stop()
    assert not thread.alive and thread.post(1) is False


def test_toggle_and_voice_flags_exist_only_on_linux(monkeypatch, capsys):
    from zoro.shell import app

    args = app.parse_args(["--toggle"])
    assert args.toggle and not args.voice and app.parse_args(["--stop"]).stop
    with pytest.raises(SystemExit):
        app.parse_args(["--toggle", "--voice"])
    monkeypatch.setattr(sys, "platform", "win32")
    with pytest.raises(SystemExit):
        app.parse_args(["--toggle"])
    capsys.readouterr()
    with pytest.raises(SystemExit):
        app.parse_args(["--help"])
    assert "--toggle" not in capsys.readouterr().out  # Windows help is unchanged.


@pytest.mark.parametrize("running", [False, True])
def test_toggle_command_talks_to_the_running_shell(runtime, monkeypatch, capsys, running):
    from zoro.shell import app

    seen = []
    instance = UnixSingleInstance()
    if running:
        assert instance.acquire()
        instance.serve({"toggle": lambda: seen.append(1)})
    monkeypatch.setattr(sys, "argv", ["zoro-shell", "--toggle"])
    try:
        with pytest.raises(SystemExit) as caught:
            app.main()
    finally:
        instance.release()
    assert caught.value.code == (0 if running else 1)
    assert seen == ([1] if running else [])
    if not running:
        assert "not running" in capsys.readouterr().err


def test_linux_controls_toggle_and_push_to_talk(runtime):
    from types import SimpleNamespace

    from zoro.shell import app

    toggled, voice_calls, done = [], [], threading.Event()

    class Ui:
        def run(self, command):
            pass

        def toggle(self):
            toggled.append(1)
            done.set()

        def quick(self):
            toggled.append("quick")
            done.set()

    class Voice:
        def talk(self):
            voice_calls.append("talk")
            if len(voice_calls) == 2:
                done.set()

    instance = UnixSingleInstance()
    assert instance.acquire()
    stopped = threading.Event()
    commands = app._linux_controls(
        SimpleNamespace(instance=instance), Ui(), Voice(), lambda: stopped.set()
    )
    try:
        assert send("toggle") == "ok"
        assert done.wait(3)
        done.clear()
        assert send("quick") == "ok" and done.wait(3)
        done.clear()
        assert send("voice") == "ok" and send("voice") == "ok"
        assert done.wait(3)
        assert toggled == [1, "quick"] and voice_calls == ["talk", "talk"]
        assert send("stop") == "ok" and stopped.wait(3)
    finally:
        commands.stop()
        instance.release()


def test_window_uses_gtk_on_linux_and_webview2_on_windows(monkeypatch):
    import importlib

    from zoro.shell import window

    assert window.START_OPTIONS["gui"] == "gtk"
    monkeypatch.setattr(sys, "platform", "win32")
    try:
        assert importlib.reload(window).START_OPTIONS["gui"] == "edgechromium"
    finally:
        monkeypatch.undo()
        importlib.reload(window)


def test_data_lives_under_xdg_on_linux_and_localappdata_on_windows(tmp_path, monkeypatch):
    from zoro import platform

    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    assert platform.local_data() == str(tmp_path / "xdg")
    monkeypatch.setenv("XDG_DATA_HOME", "relative")
    assert platform.local_data() == os.path.join(os.path.expanduser("~"), ".local", "share")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "redirected"))
    assert platform.local_data() == str(tmp_path / "redirected")
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.delenv("LOCALAPPDATA")
    assert platform.local_data() is None and platform.local_data("x") == "x"


def test_settings_memory_autonomy_and_models_paths_follow_xdg(tmp_path, monkeypatch):
    from zoro.autonomy.config import data_dir
    from zoro.memory.service import default_path
    from zoro.persona.settings import settings_path
    from zoro.voice.models import model_root

    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    monkeypatch.delenv("ZORO_MEMORY_DB", raising=False)
    monkeypatch.delenv("ZORO_AUTONOMY_DIR", raising=False)
    monkeypatch.delenv("ZORO_AUTONOMY", raising=False)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    zoro = tmp_path / "Zoro"
    assert settings_path() == zoro / "settings.json"
    assert default_path() == zoro / "memory" / "zoro-memory.db"
    assert data_dir() == zoro / "autonomy"
    assert model_root() == zoro / "models"


def test_memory_projects_take_linux_folders():
    from zoro.memory.errors import MemoryRefused
    from zoro.memory.projects import folder_path

    assert folder_path("/home/me/Work/Project/") == ("/home/me/Work/Project", "Project")
    assert folder_path("C:\\Work\\Project")[1] == "Project"  # Pure text, as before.
    for bad in ("//server/share", "/home/me/../root", "relative/path"):
        with pytest.raises(MemoryRefused):
            folder_path(bad)


def test_zoro_app_launcher_stays_windows_only(monkeypatch, capsys):
    from zoro import launch

    monkeypatch.setattr(sys, "argv", ["zoro-app"])
    with pytest.raises(SystemExit) as caught:
        launch.main()
    assert caught.value.code == 1
    assert "zoro-shell" in capsys.readouterr().err
