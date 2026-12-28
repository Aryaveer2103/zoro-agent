"""Phase 7.4: observation records only what its scope names, only while it is on, only in memory
(rule 26, D102). Everything it records can be read and cleared; it never acts."""

import asyncio
import builtins
import os
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from zoro.autonomy import observe as observe_module
from zoro.autonomy.observe import (
    AppSource,
    FolderSource,
    Observer,
    ObserveRunner,
    ObserveScope,
)

T0 = datetime(2026, 10, 15, 9, 0, tzinfo=UTC)
WORK = "C:\\Work\\Pramaan"


def scope(folders=(WORK,), apps=("excel.exe",)):
    return ObserveScope(folders=list(folders), apps=list(apps))


class Clock:
    def __init__(self):
        self.now = T0

    def __call__(self):
        return self.now


def on(**kw):
    clock = Clock()
    observer = Observer(now=clock)
    observer.start(scope(**kw))
    return observer, clock


# ------------------------------------------------------------------ off by default, opt-in, visible


def test_observation_is_off_until_started_and_records_nothing_while_off():
    observer = Observer()
    assert observer.state == "off"
    assert observer.accept("file", WORK, "a.txt") is False
    assert observer.records() == []
    assert observer.view()["state"] == "off"


def test_a_new_observer_is_always_off_nothing_is_remembered_between_sessions(tmp_path):
    first, _ = on()
    first.accept("file", WORK, "a.txt")
    assert Observer().state == "off" and Observer().records() == []


def test_start_needs_a_scope_and_cannot_be_started_twice():
    observer = Observer()
    with pytest.raises(ValueError):
        ObserveScope(folders=[], apps=[])
    observer.start(scope())
    with pytest.raises(observe_module.ObserveRefused):
        observer.start(scope())


@pytest.mark.parametrize(
    "bad",
    [
        {"folders": ["relative\\path"]},
        {"folders": ["C:\\a", "C:\\b", "C:\\c", "C:\\d", "C:\\e", "C:\\f"]},
        {"folders": ["C:\\..\\x"]},
        {"apps": ["Excel"]},
        {"apps": ["excel.exe"] * 11},
        {"apps": ["C:\\x\\excel.exe"]},
        {"folders": ["C:\\"], "apps": []},
    ],
)
def test_a_scope_is_a_few_plain_places(bad):
    with pytest.raises(ValueError):
        ObserveScope.model_validate({"folders": [WORK], "apps": ["excel.exe"], **bad})


def test_the_indicator_says_what_is_watched_and_whether_it_is_paused():
    observer, _ = on()
    view = observer.view()
    assert view["state"] == "on" and view["places"] == ["Pramaan", "excel.exe"]
    observer.pause()
    assert observer.view()["state"] == "paused"
    observer.stop()
    assert observer.view() == {"state": "off", "places": [], "count": 0}


# ------------------------------------------------------------------ nothing outside the scope


def test_only_the_named_folder_and_apps_are_recorded():
    observer, _ = on()
    assert observer.accept("file", WORK, "plan.docx")
    assert observer.accept("file", WORK.lower(), "plan2.docx")  # Windows paths ignore case
    assert observer.accept("file", WORK + "\\", "plan3.docx")
    assert observer.accept("app", "", "EXCEL.EXE")
    for kind, source, name in (
        ("file", "C:\\Work\\Pramaan2", "x.docx"),
        ("file", "C:\\Work", "x.docx"),
        ("file", "C:\\Work\\Pramaan\\sub", "x.docx"),
        ("file", "C:\\Other", "x.docx"),
        ("file", "C:\\Work\\Pramaan\\..\\Other", "x.docx"),
        ("app", "", "chrome.exe"),
        ("app", "", "notexcel.exe"),
        ("file", WORK, "..\\..\\secret.txt"),
        ("file", WORK, "a/b.txt"),
        ("file", WORK, ""),
        ("window", "", "Bank - Chrome"),
    ):
        assert observer.accept(kind, source, name) is False, (kind, source, name)
    names = [r.name for r in observer.records()]
    assert names == ["plan.docx", "plan2.docx", "plan3.docx", "excel.exe"]


def test_nothing_out_of_scope_survives_anywhere(caplog):
    caplog.set_level("DEBUG")
    observer, _ = on()
    observer.accept("file", "C:\\Private", "OUT-OF-SCOPE-SENTINEL.txt")
    observer.accept("app", "", "outofscope.exe")
    everything = repr(vars(observer)) + repr(observer.view()) + repr(observer.records())
    everything += caplog.text
    assert "SENTINEL" not in everything and "outofscope" not in everything


def test_pausing_stops_recording_and_stopping_clears_everything():
    observer, _ = on()
    observer.accept("file", WORK, "a.txt")
    observer.pause()
    assert observer.accept("file", WORK, "b.txt") is False
    observer.resume()
    assert observer.accept("file", WORK, "c.txt") is True
    assert [r.name for r in observer.records()] == ["a.txt", "c.txt"]
    observer.stop()
    assert observer.records() == [] and observer.state == "off"
    assert observer.accept("file", WORK, "d.txt") is False


def test_the_person_can_read_and_clear_what_was_recorded():
    observer, _ = on()
    observer.accept("file", WORK, "a.txt")
    assert observer.view()["count"] == 1
    assert observer.clear() == 1 and observer.records() == []
    assert observer.state == "on"  # clearing does not stop watching


def test_records_are_bounded_in_number_and_age_and_names_are_cleaned():
    observer, clock = on()
    for number in range(observe_module.MAX_RECORDS + 20):
        observer.accept("file", WORK, f"f{number}.txt")
    assert len(observer.records()) == observe_module.MAX_RECORDS
    clock.now += timedelta(hours=25)
    assert observer.records() == []
    observer.accept("file", WORK, "x" * 500 + ".txt")
    assert len(observer.records()[0].name) <= observe_module.NAME_CHARS
    observer.accept("file", WORK, "a\u202eb\x00c.txt")
    assert "\u202e" not in observer.records()[-1].name and "\x00" not in observer.records()[-1].name


def test_a_name_that_holds_a_secret_is_redacted():
    observer, _ = on()
    observer.accept("file", WORK, "password is hunter2abc.txt")
    assert "hunter2abc" not in observer.records()[0].name


def test_observation_writes_nothing_to_disk(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    real_open = builtins.open

    def refuse(file, mode="r", *args, **kwargs):
        if any(flag in mode for flag in "wax+"):
            raise AssertionError(f"observation tried to write {file!r}")
        return real_open(file, mode, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", refuse)
    monkeypatch.setattr(Path, "write_text", lambda *a, **k: (_ for _ in ()).throw(AssertionError))
    monkeypatch.setattr(Path, "write_bytes", lambda *a, **k: (_ for _ in ()).throw(AssertionError))
    observer, _ = on()
    for name in ("a", "b", "c"):
        observer.accept("file", WORK, name + ".txt")
    observer.pause()
    observer.resume()
    observer.clear()
    observer.stop()
    assert list(tmp_path.iterdir()) == []


# ------------------------------------------------------------------ the sources


def test_the_folder_source_ignores_what_was_there_and_reports_new_names(tmp_path):
    folder = tmp_path / "Pramaan"
    folder.mkdir()
    (folder / "old.txt").write_text("x")
    source = FolderSource([str(folder)])
    source.baseline()
    assert source.poll() == []
    (folder / "new.txt").write_text("x")
    assert source.poll() == [(str(folder), "new.txt")]
    assert source.poll() == []


def test_the_folder_source_only_ever_lists_the_scope(tmp_path, monkeypatch):
    inside, outside = tmp_path / "in", tmp_path / "out"
    inside.mkdir()
    outside.mkdir()
    listed = []
    real = os.scandir

    def spy(path="."):
        listed.append(os.path.normcase(os.path.abspath(path)))
        return real(path)

    monkeypatch.setattr(os, "scandir", spy)
    source = FolderSource([str(inside)])
    source.baseline()
    source.poll()
    assert listed == [os.path.normcase(str(inside))] * 2


def test_the_app_source_reports_a_scoped_app_when_it_comes_to_the_front():
    seen = iter([None, "chrome.exe", "excel.exe", "excel.exe", "chrome.exe", "EXCEL.EXE"])
    source = AppSource(lambda: next(seen), ["excel.exe"])
    out = [source.poll() for _ in range(6)]
    assert out == [[], [], ["excel.exe"], [], [], ["excel.exe"]]  # only on a change, only scoped


def test_nothing_in_the_module_reads_a_window_title_or_content():
    import inspect

    source = inspect.getsource(observe_module)
    for forbidden in ("window_title", "GetWindowText", "screenshot", "extract_text", "read_text"):
        assert forbidden not in source


async def test_the_runner_polls_only_while_on_and_never_while_paused(tmp_path):
    folder = tmp_path / "w"
    folder.mkdir()
    observer = Observer()
    calls = []
    threads = []

    class Spy(FolderSource):
        def poll(self):
            calls.append("poll")
            threads.append(threading.current_thread() is threading.main_thread())
            return super().poll()

    runner = ObserveRunner(observer, interval_s=0)
    runner.sources = lambda scope_: [Spy(scope_.folders)]
    assert await runner.poll_once() == 0 and calls == []  # off: nothing is read
    observer.start(ObserveScope(folders=[str(folder)], apps=[]))
    await runner.begin()
    (folder / "a.txt").write_text("x")
    assert await runner.poll_once() == 1
    observer.pause()
    (folder / "b.txt").write_text("x")
    before = len(calls)
    assert await runner.poll_once() == 0 and len(calls) == before  # paused: not even looked at
    observer.resume()
    await runner.begin()  # a new baseline: what happened while paused is not recorded
    assert await runner.poll_once() == 0
    (folder / "c.txt").write_text("x")
    assert await runner.poll_once() == 1
    assert [r.name for r in observer.records()] == ["a.txt", "c.txt"]
    assert threads and not any(threads)
    await runner.stop()


async def test_the_runner_waits_with_a_timed_event_and_stops_cleanly(tmp_path):
    observer = Observer()
    runner = ObserveRunner(observer, interval_s=60)
    assert runner.interval_s >= observe_module.MIN_INTERVAL_S
    runner.start()
    await asyncio.sleep(0)
    await runner.stop()
    assert runner.task is None


@pytest.mark.skipif(os.name != "nt", reason="Win32 foreground window")
def test_the_real_foreground_reader_returns_a_program_name_or_nothing():
    name = observe_module.real_foreground()
    assert name is None or (isinstance(name, str) and "\\" not in name and name == name.casefold())
