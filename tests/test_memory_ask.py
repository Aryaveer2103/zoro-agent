"""Phase 6 (D92): the window waits for the loop on a bridge thread, never on the loop itself."""

import asyncio
import threading

import pytest

from zoro.memory.service import default_path
from zoro.shell import app


class Quiet:
    def close(self):
        pass

    def stop(self):
        pass


def make_shell():
    return app.Shell(None, lambda: None, Quiet(), Quiet())  # type: ignore[arg-type]


@pytest.fixture
def loop_thread():
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    yield loop
    loop.call_soon_threadsafe(loop.stop)
    thread.join(5)
    loop.close()


def test_ask_returns_what_the_coroutine_answers_and_runs_it_on_the_loop_thread(loop_thread):
    shell = make_shell()
    shell._loop = loop_thread
    seen = []

    async def where(value):
        seen.append(threading.current_thread() is not threading.main_thread())
        return {"ok": True, "data": value}

    assert shell.ask(where, 5) == {"ok": True, "data": 5}
    assert seen == [True]


def test_ask_is_none_before_the_loop_exists_or_after_it_is_closed():
    async def never(*args):
        raise AssertionError("must not run")

    shell = make_shell()
    assert shell.ask(never) is None
    loop = asyncio.new_event_loop()
    shell._loop = loop
    loop.close()
    assert shell.ask(never) is None


def test_ask_gives_a_plain_error_when_the_work_is_too_slow_and_cancels_it(loop_thread, monkeypatch):
    monkeypatch.setattr(app, "_ASK_S", 0.05)
    shell = make_shell()
    shell._loop = loop_thread
    cancelled = threading.Event()

    async def slow():
        try:
            await asyncio.sleep(5)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    assert shell.ask(slow) == {"ok": False, "error": "That took too long; try again"}
    assert cancelled.wait(2)


def test_ask_hides_an_unexpected_failure_behind_fixed_text(loop_thread):
    shell = make_shell()
    shell._loop = loop_thread

    async def broken():
        raise RuntimeError("secret detail sk-should-not-leak")

    answer = shell.ask(broken)
    assert answer == {"ok": False, "error": "Zoro could not do that"}


def test_the_store_lives_in_the_profile_folder_only_when_there_is_one(monkeypatch, tmp_path):
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    monkeypatch.setattr("sys.platform", "win32")  # D127: Linux uses XDG (test_shell_linux.py).
    assert default_path() is None
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert default_path() == tmp_path / "Zoro" / "memory" / "zoro-memory.db"
