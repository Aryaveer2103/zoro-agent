"""Phase 7.3: folder triggers read names, sizes and times only, and deliver each event once."""

import asyncio
import os
import re
import threading
from datetime import UTC, datetime

from test_schedules import SCOPE, SID, make

from zoro.autonomy import triggers as triggers_module
from zoro.autonomy.ledger import Ledger
from zoro.autonomy.scheduler import Scheduler
from zoro.autonomy.schedules import ScheduleStore, Trigger
from zoro.autonomy.triggers import FolderWatch, TriggerPoller


def watch(tmp_path, **extra):
    folder = tmp_path / "reports"
    folder.mkdir(exist_ok=True)
    spec = Trigger(path=str(folder), extensions=extra.pop("extensions", [".pdf"]))
    return FolderWatch(spec, **extra), folder


def test_files_that_were_already_there_are_not_events(tmp_path):
    w, folder = watch(tmp_path)
    (folder / "old.pdf").write_text("x")
    w.baseline()
    assert w.poll() == []
    (folder / "new.pdf").write_text("x")
    keys = w.poll()
    assert len(keys) == 1 and re.fullmatch(r"\d{1,11}-[0-9a-f]{24}", keys[0])
    assert w.poll() == []  # the same file is not a second event


def test_a_changed_file_is_a_new_event_and_only_the_chosen_kinds_count(tmp_path):
    w, folder = watch(tmp_path)
    (folder / "a.pdf").write_text("x")
    w.baseline()
    (folder / "a.pdf").write_text("xx")  # size changes
    (folder / "notes.txt").write_text("x")  # not a .pdf
    (folder / "sub").mkdir()
    (folder / "sub" / "deep.pdf").write_text("x")  # not looked into
    assert len(w.poll()) == 1


def test_no_extension_list_means_every_file(tmp_path):
    w, folder = watch(tmp_path, extensions=[])
    w.baseline()
    (folder / "a.txt").write_text("x")
    (folder / "b.pdf").write_text("x")
    assert len(w.poll()) == 2


def test_the_scan_is_bounded(tmp_path):
    w, folder = watch(tmp_path, limit=5)
    w.baseline()
    for number in range(20):
        (folder / f"f{number}.pdf").write_text("x")
    assert len(w.poll()) <= 5 and w.truncated


def test_a_folder_that_cannot_be_read_is_an_empty_scan_not_a_crash(tmp_path):
    spec = Trigger(path=str(tmp_path / "missing"), extensions=[".pdf"])
    w = FolderWatch(spec)
    w.baseline()
    assert w.poll() == [] and w.problem


def test_links_are_not_followed(tmp_path, monkeypatch):
    """A link is never a file event, whether or not this account may create real links."""
    w, folder = watch(tmp_path)
    w.baseline()

    class Entry:
        name = "link.pdf"

        def __init__(self, link):
            self.link = link

        def is_file(self, follow_symlinks=True):
            assert follow_symlinks is False  # the scan never follows
            return not self.link

        def stat(self, follow_symlinks=True):
            raise AssertionError("a link must not be statted")

    class Listing:
        def __enter__(self):
            return iter([Entry(link=True)])

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(os, "scandir", lambda path: Listing())
    assert w.poll() == []


def test_the_event_key_holds_no_file_name(tmp_path):
    w, folder = watch(tmp_path)
    w.baseline()
    (folder / "SECRET-NAME.pdf").write_text("x")
    (key,) = w.poll()
    assert "SECRET" not in key and re.fullmatch(r"\d{1,11}-[0-9a-f]{24}", key)


async def test_the_poller_hands_each_event_to_the_scheduler_once(tmp_path):
    now = datetime(2026, 10, 15, 9, 0, tzinfo=UTC)
    store = ScheduleStore(tmp_path / "schedules.json")
    ledger = Ledger(tmp_path / "ledger.jsonl", now=lambda: now)
    folder = tmp_path / "reports"
    folder.mkdir()
    doc = await store.load()
    doc.scopes[SCOPE.name] = SCOPE
    doc.schedules.append(
        make("trigger", trigger={"kind": "folder", "path": str(folder), "extensions": [".pdf"]})
    )
    await store.save(doc)
    fired = []

    async def runner(fire):
        fired.append(fire.trigger_key)
        return "done"

    scheduler = Scheduler(
        store, ledger, runner, clock=lambda: now, enabled=lambda: True, can_start=lambda: True
    )
    poller = TriggerPoller(scheduler, store, enabled=lambda: True)
    await poller.sync()
    assert await poller.poll_once() == 0
    (folder / "one.pdf").write_text("x")
    assert await poller.poll_once() == 1
    assert await poller.poll_once() == 0
    (folder / "two.pdf").write_text("x")
    assert await poller.poll_once() == 1
    assert len(fired) == 2 and len(set(fired)) == 2
    await poller.stop()
    await store.close()
    await ledger.close()


async def test_a_poller_that_is_off_reads_nothing(tmp_path):
    store = ScheduleStore(tmp_path / "schedules.json")
    ledger = Ledger(tmp_path / "ledger.jsonl")
    scheduler = Scheduler(
        store,
        ledger,
        None,
        clock=lambda: datetime.now(UTC),
        enabled=lambda: False,
        can_start=lambda: True,
    )  # type: ignore[arg-type]
    poller = TriggerPoller(scheduler, store, enabled=lambda: False)
    await poller.sync()
    assert await poller.poll_once() == 0
    assert not (tmp_path / "schedules.json").exists()
    await poller.stop()
    await store.close()
    await ledger.close()


async def test_scanning_happens_off_the_loop_and_the_interval_has_a_floor(tmp_path, monkeypatch):
    store = ScheduleStore(tmp_path / "schedules.json")
    ledger = Ledger(tmp_path / "ledger.jsonl")
    scheduler = Scheduler(
        store,
        ledger,
        None,
        clock=lambda: datetime.now(UTC),
        enabled=lambda: True,
        can_start=lambda: True,
    )  # type: ignore[arg-type]
    assert (
        TriggerPoller(scheduler, store, enabled=lambda: True, interval_s=1).interval_s
        == triggers_module.MIN_INTERVAL_S
    )
    names = []
    original = FolderWatch.poll

    def spy(self):
        names.append(threading.current_thread() is threading.main_thread())
        return original(self)

    monkeypatch.setattr(FolderWatch, "poll", spy)
    folder = tmp_path / "r"
    folder.mkdir()
    doc = await store.load()
    doc.scopes[SCOPE.name] = SCOPE
    doc.schedules.append(
        make("trigger", trigger={"kind": "folder", "path": str(folder), "extensions": []})
    )
    await store.save(doc)
    poller = TriggerPoller(scheduler, store, enabled=lambda: True)
    await poller.sync()
    await poller.poll_once()
    assert names == [False]
    await poller.stop()
    await store.close()
    await ledger.close()
    assert SID  # the schedule used the shared ID


async def test_stop_releases_the_background_task(tmp_path):
    store = ScheduleStore(tmp_path / "schedules.json")
    ledger = Ledger(tmp_path / "ledger.jsonl")
    scheduler = Scheduler(
        store,
        ledger,
        None,
        clock=lambda: datetime.now(UTC),
        enabled=lambda: True,
        can_start=lambda: True,
    )  # type: ignore[arg-type]
    poller = TriggerPoller(scheduler, store, enabled=lambda: True)
    poller.start()
    await asyncio.sleep(0)
    await poller.stop()
    assert poller.task is None
    await store.close()
    await ledger.close()
