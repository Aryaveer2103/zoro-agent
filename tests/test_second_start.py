"""D228: opening Zoro while it runs shows the window, or lets a new version take over."""

import json
import subprocess
import sys
import threading
import time
from pathlib import Path

import private_desktop
import pytest

from zoro.product import VERSION
from zoro.shell import second_start, unix_instance
from zoro.shell.unix_instance import UnixSingleInstance, holder

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux shell")

OTHER = """
import sys, time
from zoro.shell.unix_instance import UnixSingleInstance
one = UnixSingleInstance(); assert one.acquire()
print("ready", flush=True)
if sys.argv[1] == "old":
    one.serve({"toggle": lambda: None})
time.sleep(60)
"""


@pytest.fixture
def path(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    return tmp_path / "zoro" / "shell.sock"


@pytest.fixture
def running(path):
    """A shell in this process that answers with the given words."""
    shells = []

    def start(**answers):
        shell = UnixSingleInstance()
        assert shell.acquire()
        heard = []

        def handler(word, answer):
            def handle():
                heard.append(word)
                if word == "replace" and answer == "ok":
                    threading.Thread(target=shell.release).start()
                return answer

            return handle

        shell.serve({word: handler(word, answer) for word, answer in answers.items()})
        shells.append(shell)
        return heard

    yield start
    for shell in shells:
        shell.release()


@pytest.fixture
def other(path):
    """Another process that holds the socket."""
    started = []

    def start(kind):
        process = subprocess.Popen(
            [sys.executable, "-c", OTHER, kind], stdout=subprocess.PIPE, text=True
        )
        started.append(process)
        assert process.stdout.readline().strip() == "ready"
        return process

    yield start
    for process in started:
        process.kill()
        process.wait()
        process.stdout.close()


def open_again(answer=None, start_s=0.3):
    asked, said, busy = [], [], []

    def ask(question):
        asked.append(question)
        assert answer is not None, "no question was expected"
        return answer

    new = UnixSingleInstance()
    assert not new.acquire()
    held = second_start.open_again(
        new, tell=said.append, busy=lambda: busy.append(1), ask=ask, start_s=start_s
    )
    if held:
        new.release()
    return held, asked, said, busy


def test_the_same_version_shows_its_window(running):
    heard = running(version=VERSION, show="ok")
    held, _, said, _ = open_again()
    assert not held and heard == ["version", "show"] and "window is open" in said[0]


def test_after_an_update_the_idle_old_one_makes_room(running):
    heard = running(version="1.0.0-alpha.0", show="ok", replace="ok")
    assert open_again()[0] and heard == ["version", "replace"]


def test_a_running_task_is_never_stopped_for_an_update(running):
    heard = running(version="1.0.0-alpha.0", show="ok", replace="busy")
    held, asked, said, busy = open_again()
    assert (held, asked, busy) == (False, [], [1])
    assert heard == ["version", "replace", "show"] and "working on a task" in said[0]


@pytest.mark.parametrize(
    ("kind", "question"), [("old", second_start.OLDER), ("silent", second_start.SILENT)]
)
def test_one_from_before_or_one_that_hangs_is_closed_only_after_a_yes(
    other, path, monkeypatch, kind, question
):
    monkeypatch.setattr(unix_instance, "_CLIENT_TIMEOUT_S", 0.3)
    process = other(kind)
    assert holder(path) == process.pid
    held, asked, _, _ = open_again(answer=False)
    assert not held and asked == [question] and process.poll() is None
    assert open_again(answer=True)[0] and process.wait(5) == -15


def test_a_window_that_hangs_is_reported(running):
    running(version=VERSION, show="stuck")
    assert open_again(answer=False)[1] == [second_start.SILENT]


def test_a_shell_that_is_still_starting_is_not_doubled(path, monkeypatch):
    """It holds the socket but does not answer yet: its socket was once taken for a leftover."""
    monkeypatch.setattr(unix_instance, "_CLIENT_TIMEOUT_S", 0.2)
    first = UnixSingleInstance()
    assert first.acquire()
    assert not UnixSingleInstance().acquire() and path.exists()
    shown = threading.Event()
    words = {"version": lambda: VERSION, "show": shown.set}
    timer = threading.Timer(0.6, first.serve, [words])
    timer.start()
    assert not open_again(start_s=5)[0] and shown.is_set()
    first.release()


def test_many_starts_in_the_same_moment_give_one_zoro(path):
    """Also over the leftover of one that crashed."""
    left = UnixSingleInstance()
    assert left.acquire()
    left._socket.close()
    left._socket = None
    shells = [UnixSingleInstance() for _ in range(12)]
    gate, held = threading.Barrier(12), []

    def start(shell):
        gate.wait()
        held.append(shell.acquire())

    threads = [threading.Thread(target=start, args=(shell,)) for shell in shells]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert held.count(True) == 1 and holder(path) is not None
    for shell in shells:
        shell.release()
    assert not path.exists()


def test_an_answer_is_short_and_plain(running):
    running(version="x" * 200, show="two words\n")
    assert unix_instance.send("version") == "ok" == unix_instance.send("show")


@pytest.mark.parametrize("code", [1, 0])
def test_a_start_that_fails_from_the_menu_tells_the_person(monkeypatch, code):
    from zoro.notify import Notice
    from zoro.shell import app

    said = []

    def start(args):
        raise SystemExit(code)

    monkeypatch.setattr(app, "_start", start)
    monkeypatch.setattr(app, "_say_unseen", said.append)
    monkeypatch.setattr(sys, "argv", ["zoro-shell"])
    with pytest.raises(SystemExit):
        app.main()
    assert said == ([Notice.NOT_STARTED] if code else [])


@pytest.mark.linux_desktop
def test_closed_and_opened_again_with_the_real_window(tmp_path):
    """What happened to a person: closed the window, updated, opened Zoro, and saw nothing."""
    if private_desktop.MISSING or private_desktop.hyprland_missing():
        pytest.skip("needs Hyprland, sway, grim, dbus-run-session and wtype")
    child = Path(__file__).with_name("second_start_child.py")
    begun = time.monotonic()
    done = private_desktop.run(
        tmp_path, [sys.executable, str(child), str(tmp_path)], timeout=110, hyprland=True
    )
    lines = [line for line in str(done.stdout).splitlines() if line.startswith("REPORT ")]
    assert lines, (time.monotonic() - begun, str(done.stderr)[-3000:])
    report = json.loads(lines[-1].removeprefix("REPORT "))
    assert report == {
        "opened": True,
        "closed_but_running": True,
        "opened_again": [0, True],
        "same_process": True,
        "update_takes_over": True,
        "old_one_ended": True,
        "older_cancel_keeps_it": [0, True],
        "older_yes_takes_over": True,
        "older_one_ended": True,
    }
