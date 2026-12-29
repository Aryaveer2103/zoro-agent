"""The background service (D180): it waits, tells once, survives sleep, crashes and no network."""

import os
import signal
import subprocess
import sys
import time

import pytest

if sys.platform == "win32":
    pytest.skip("Linux only", allow_module_level=True)

from zoro.background import state
from zoro.background.waiting import Service


class World:
    def __init__(self, tmp_path):
        self.now, self.online, self.window = time.time(), True, False
        self.told, self.jobs = [], 0
        self.where, self.folder = tmp_path / "bg", tmp_path / "Downloads"
        self.folder.mkdir()
        self.start()

    def start(self):
        self.service = Service(
            self.where,
            tell=self.told.append,
            start_job=self.job,
            clock=lambda: self.now,
            has_network=lambda: self.online,
            busy=lambda: self.window,
        )

    def job(self):
        self.jobs += 1

    def later(self, seconds):
        self.now += seconds
        return self.service.step()


@pytest.fixture
def world(tmp_path):
    w = World(tmp_path)
    yield w
    w.service.close()


def test_with_nothing_to_wait_for_it_sleeps_until_the_kernel_wakes_it(world):
    assert world.service.step() is None
    state.add(world.where, "timer", at=world.now + 10)
    assert world.service._folders.changed()  # Its own list changed: that woke it.


def test_a_timer_is_told_once_also_after_the_computer_slept_or_the_service_died(world):
    state.add(world.where, "timer", at=world.now + 3600, note="tea")
    assert world.service.step() <= 30  # Clock time: it looks again soon, in case of sleep.
    world.service.close()  # A crash: nothing was saved at the end.
    world.start()
    world.later(8 * 3600)
    world.later(1)
    assert world.told == ["timer"] and state.load(world.where).waits == ()


def test_a_browser_download_is_finished_when_the_partial_name_is_gone(world):
    state.add(world.where, "download", watch=str(world.folder))
    partial = world.folder / "Unconfirmed 1.crdownload"
    partial.write_bytes(b"x" * 10)
    for _ in range(5):  # Slow, even without any change for a long time: not finished.
        assert world.later(600) is None and world.told == []
    partial.rename(world.folder / "film.mkv")
    world.later(1)
    assert world.told == []
    world.later(3)
    world.later(3)
    assert world.told == ["done"]


def test_an_old_file_is_no_download_and_a_cancelled_one_says_so(world):
    old = world.folder / "old.zip"
    old.write_bytes(b"x")
    os.utime(old, (1, 1))
    world.now += 100
    with_since = state.add(world.where, "download", watch=str(world.folder))
    state.save(world.where, state.State((state.replace(with_since, made=world.now),), None, ()))
    assert world.service.step() is None and world.told == []
    part = world.folder / "a.part"
    part.write_bytes(b"x")
    world.later(1)
    part.unlink()
    world.later(1)
    world.later(3)
    assert world.told == ["stopped"]


def test_a_file_written_directly_counts_when_it_stays_the_same(world):
    state.add(world.where, "download", watch=str(world.folder))
    file = world.folder / "data.iso"
    for size in (10, 20, 30):
        file.write_bytes(b"x" * size)
        assert world.later(1) == pytest.approx(2.1)
    assert world.told == []
    world.later(3)
    assert world.told == ["done"]


def test_a_missing_folder_is_waited_for_and_never_an_event(world):
    state.add(world.where, "download", watch=str(world.folder / "usb"))
    assert world.later(1) == 30 and world.told == []


def test_a_routine_starts_once_when_due_and_waits_for_the_network(world):
    state.plan(world.where, world.now + 100, ())
    assert world.service.step() == 30
    world.online = False
    assert world.later(200) == 30 and world.jobs == 0
    world.online, world.window = True, True  # An open window runs its routines itself.
    assert world.later(30) == 30 and world.jobs == 0
    world.window = False
    world.later(30)
    world.later(1)
    assert world.jobs == 1  # The job itself plans the next time; meanwhile not again.
    state.plan(world.where, world.now + 86400, ())
    world.later(120)
    assert world.jobs == 1


def test_something_new_in_a_routines_folder_starts_a_job_and_nothing_else_does(world):
    state.plan(world.where, None, (str(world.folder),))
    assert world.service.step() is None
    assert world.later(3600) is None and world.jobs == 0
    (world.folder / "invoice.pdf").write_bytes(b"x")
    world.service.step()
    assert world.jobs == 1


def test_a_damaged_list_or_a_strange_entry_is_nothing_to_wait_for(world):
    world.where.joinpath("waiting.json").write_text("{not json")
    assert world.service.step() is None
    world.where.joinpath("waiting.json").write_text(
        '{"waits": [{"id": "../../x", "kind": "timer", "made": 1, "at": 1},'
        ' {"id": "0123456789abcdef", "kind": "run", "made": 1}]}'
    )
    assert world.service.step() is None and world.told == []


def test_only_the_standard_library_is_loaded_and_it_stops_cleanly(tmp_path):
    code = (
        "import sys, zoro.background.waiting;"
        "print([m for m in sys.modules if m.split('.')[0] in"
        " ('pydantic', 'httpx', 'webview', 'playwright', 'asyncio', 'sqlite3', 'gi')])"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert out.stdout.strip() == "[]"
    child = subprocess.Popen(
        [sys.executable, "-m", "zoro.background.waiting"],
        env={**os.environ, "ZORO_BACKGROUND_DIR": str(tmp_path / "bg")},
    )
    time.sleep(0.8)
    assert child.poll() is None
    child.send_signal(signal.SIGTERM)
    assert child.wait(5) == 0
