"""Phase 6.1: the SQLite store's file, schema versions, worker thread and failure behavior."""

import asyncio
import hashlib
import sqlite3
import threading
import time

import pytest

from zoro.memory import schema
from zoro.memory.db import Database, Migration
from zoro.memory.errors import (
    MemoryStoreError,
    StoreBusy,
    StoreClosed,
    StoreCorrupt,
    StoreForeign,
    StoreNewer,
)


def digest(path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


_EARLIER: list[threading.Thread] = []  # Workers another test left behind are not counted.


@pytest.fixture(autouse=True)
def _only_own_workers():
    _EARLIER[:] = threading.enumerate()


def worker_threads() -> list[threading.Thread]:
    return [
        t
        for t in threading.enumerate()
        if t.name.startswith("zoro-memory-db") and t not in _EARLIER
    ]


@pytest.fixture
def path(tmp_path):
    return tmp_path / "data" / "zoro-memory.db"


async def test_a_new_file_is_wal_current_version_and_recorded(path):
    db = await Database.open(path)
    try:
        assert db.schema_version == schema.SCHEMA_VERSION

        def facts(conn):
            return {
                "journal": conn.execute("PRAGMA journal_mode").fetchone()[0],
                "version": conn.execute("PRAGMA user_version").fetchone()[0],
                "app": conn.execute("PRAGMA application_id").fetchone()[0],
                "fk": conn.execute("PRAGMA foreign_keys").fetchone()[0],
                "secure": conn.execute("PRAGMA secure_delete").fetchone()[0],
                "history": [r[0] for r in conn.execute("SELECT version FROM schema_history")],
            }

        got = await db.run(facts)
        assert got == {
            "journal": "wal",
            "version": schema.SCHEMA_VERSION,
            "app": schema.APPLICATION_ID,
            "fk": 1,
            "secure": 1,
            "history": list(range(1, schema.SCHEMA_VERSION + 1)),
        }
    finally:
        await db.close()


async def test_the_parent_folder_is_created_and_a_directory_path_is_refused(tmp_path):
    db = await Database.open(tmp_path / "a" / "b" / "m.db")
    await db.close()
    assert (tmp_path / "a" / "b" / "m.db").is_file()
    with pytest.raises(MemoryStoreError):
        await Database.open(tmp_path)  # a folder, not a file
    assert worker_threads() == []


async def test_an_older_file_migrates_forward_in_order_and_keeps_its_rows(path):
    first = schema.MIGRATIONS[0]
    add_column = Migration(2, "adds a column", ("ALTER TABLE runs ADD COLUMN extra TEXT",))
    add_index = Migration(3, "adds an index", ("CREATE INDEX runs_extra ON runs(extra)",))
    old = await Database.open(path, migrations=(first,))
    assert old.schema_version == 1
    await old.run(
        lambda c: c.execute(
            "INSERT INTO runs(id, goal, status, started_at, finished_at) VALUES"
            " ('%s', 'old goal about invoices', 'completed', 't0', 't1')" % ("a" * 32)
        )
    )
    await old.close()

    staged = await Database.open(path, migrations=(first, add_column))  # one stage at a time
    assert staged.schema_version == 2
    await staged.close()

    now = await Database.open(path, migrations=(first, add_column, add_index))
    try:
        assert now.schema_version == 3
        rows = await now.run(lambda c: c.execute("SELECT goal, extra FROM runs").fetchall())
        assert [tuple(r) for r in rows] == [("old goal about invoices", None)]
        history = await now.run(
            lambda c: [r[0] for r in c.execute("SELECT version FROM schema_history")]
        )
        assert history == [1, 2, 3]
    finally:
        await now.close()


async def test_a_migration_that_fails_rolls_back_whole_and_keeps_the_old_version(path):
    base = await Database.open(path)
    await base.close()
    broken = Migration(
        schema.SCHEMA_VERSION + 1,
        "broken",
        ("CREATE TABLE half_done(x)", "INSERT INTO no_such_table VALUES (1)"),
    )
    with pytest.raises(MemoryStoreError):
        await Database.open(path, migrations=(*schema.MIGRATIONS, broken))
    check = sqlite3.connect(path)
    try:
        assert check.execute("PRAGMA user_version").fetchone()[0] == schema.SCHEMA_VERSION
        tables = {r[0] for r in check.execute("SELECT name FROM sqlite_master")}
        assert "half_done" not in tables
        assert check.execute("SELECT MAX(version) FROM schema_history").fetchone()[0] == (
            schema.SCHEMA_VERSION
        )
    finally:
        check.close()
    assert worker_threads() == []


async def test_a_file_from_a_newer_zoro_is_refused_and_not_changed(path):
    db = await Database.open(path)
    await db.close()
    raw = sqlite3.connect(path)
    raw.execute(f"PRAGMA user_version = {schema.SCHEMA_VERSION + 50}")
    raw.commit()
    raw.close()
    before = digest(path)
    with pytest.raises(StoreNewer):
        await Database.open(path)
    assert digest(path) == before
    assert worker_threads() == []


async def test_another_applications_sqlite_file_is_refused_and_not_changed(path):
    path.parent.mkdir(parents=True)
    other = sqlite3.connect(path)
    other.execute("CREATE TABLE notes(x)")
    other.execute("INSERT INTO notes VALUES ('not ours')")
    other.commit()
    other.close()
    before = digest(path)
    with pytest.raises(StoreForeign):
        await Database.open(path)
    assert digest(path) == before


async def test_a_file_that_is_not_a_database_is_corrupt_and_is_never_replaced(path):
    path.parent.mkdir(parents=True)
    path.write_bytes(b"this is not a sqlite file" * 400)
    before = digest(path)
    with pytest.raises(StoreCorrupt):
        await Database.open(path)
    assert digest(path) == before
    assert worker_threads() == []


async def test_a_damaged_page_is_corrupt_and_the_file_is_left_for_the_owner(path):
    db = await Database.open(path)
    await db.run(
        lambda c: c.executemany(
            "INSERT INTO runs(id, goal, status, started_at, finished_at)"
            " VALUES (?, ?, 'completed', 't', 't')",
            [(f"{i:032x}", "goal " * 40) for i in range(300)],
        )
    )
    await db.close()
    size = path.stat().st_size
    assert size > 3 * 4096
    with path.open("r+b") as handle:
        handle.seek(4096 * 2)
        handle.write(b"\xff" * 4096)
    before = digest(path)
    with pytest.raises(StoreCorrupt):
        await Database.open(path)
    assert digest(path) == before


async def test_database_work_runs_on_its_own_thread_not_the_event_loop(path):
    db = await Database.open(path)
    try:
        loop_thread = threading.get_ident()
        seen = await db.run(lambda c: threading.get_ident())
        assert seen != loop_thread
        assert len(worker_threads()) == 1
        assert await db.run(lambda c: threading.current_thread().name) == "zoro-memory-db"
    finally:
        await db.close()


async def test_a_slow_query_does_not_stall_the_event_loop(path):
    db = await Database.open(path)
    gaps: list[float] = []
    stop = False

    async def ticker():
        last = time.perf_counter()
        while not stop:
            await asyncio.sleep(0.005)
            now = time.perf_counter()
            gaps.append(now - last)
            last = now

    task = asyncio.create_task(ticker())
    try:
        await db.run(lambda c: time.sleep(0.4))
    finally:
        stop = True
        await task
        await db.close()
    assert len(gaps) > 20
    assert max(gaps) < 0.15, max(gaps)


async def test_the_queue_is_bounded_and_overflow_is_refused_at_once(path):
    db = await Database.open(path, max_queue=3)
    release = threading.Event()
    try:
        blocker = asyncio.create_task(db.run(lambda c: release.wait(5)))
        await asyncio.sleep(0.05)  # the worker now holds the blocker
        queued = [asyncio.create_task(db.run(lambda c, n=n: n)) for n in range(3)]
        await asyncio.sleep(0.05)
        with pytest.raises(StoreBusy):
            await db.run(lambda c: 0)
        release.set()
        await blocker
        assert await asyncio.gather(*queued) == [0, 1, 2]
    finally:
        release.set()
        await db.close()


async def test_cancelling_a_queued_call_means_it_never_runs(path):
    db = await Database.open(path)
    release = threading.Event()
    ran: list[str] = []
    try:
        blocker = asyncio.create_task(db.run(lambda c: release.wait(5)))
        await asyncio.sleep(0.05)
        victim = asyncio.create_task(db.run(lambda c: ran.append("victim")))
        survivor = asyncio.create_task(db.run(lambda c: ran.append("survivor")))
        await asyncio.sleep(0.05)
        victim.cancel()
        with pytest.raises(asyncio.CancelledError):
            await victim
        release.set()
        await blocker
        await survivor
        assert ran == ["survivor"]
    finally:
        release.set()
        await db.close()


async def test_cancelling_a_running_write_leaves_it_whole_not_half_applied(path):
    db = await Database.open(path)
    started = threading.Event()

    def write(conn):
        conn.execute("INSERT INTO meta(key, value) VALUES ('a', '1')")
        started.set()
        time.sleep(0.2)
        conn.execute("INSERT INTO meta(key, value) VALUES ('b', '2')")

    try:
        task = asyncio.create_task(db.run(write))
        await asyncio.to_thread(started.wait, 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.sleep(0.4)  # cancellation is not rollback: the worker finishes the job
        keys = await db.run(
            lambda c: [r[0] for r in c.execute("SELECT key FROM meta ORDER BY key")]
        )
        assert keys in (["a", "b"],)  # all of it, never just one
    finally:
        await db.close()


async def test_a_failing_job_rolls_back_and_the_worker_keeps_serving(path):
    db = await Database.open(path)
    try:

        def bad(conn):
            conn.execute("INSERT INTO meta(key, value) VALUES ('x', '1')")
            raise RuntimeError("boom")

        with pytest.raises(RuntimeError):
            await db.run(bad)
        assert (
            await db.run(
                lambda c: c.execute("SELECT COUNT(*) FROM meta WHERE key='x'").fetchone()[0]
            )
            == 0
        )
        assert await db.run(lambda c: 7) == 7
    finally:
        await db.close()


async def test_sqlite_errors_become_a_typed_store_error_without_sql_text(path):
    db = await Database.open(path)
    try:
        with pytest.raises(MemoryStoreError) as caught:
            await db.run(lambda c: c.execute("SELECT * FROM table_that_is_not_there"))
        assert "table_that_is_not_there" not in str(caught.value)
        assert caught.value.code == "store_error"
    finally:
        await db.close()


async def test_close_drains_queued_work_stops_the_thread_and_is_idempotent(path):
    db = await Database.open(path)
    release = threading.Event()
    blocker = asyncio.create_task(db.run(lambda c: release.wait(5)))
    await asyncio.sleep(0.05)
    last = asyncio.create_task(db.run(lambda c: c.execute("INSERT INTO meta VALUES ('k', 'v')")))
    await asyncio.sleep(0.05)
    closing = asyncio.create_task(db.close())
    await asyncio.sleep(0.05)
    with pytest.raises(StoreClosed):  # nothing new is accepted once closing began
        await db.run(lambda c: 1)
    release.set()
    await blocker
    await last
    await closing
    await db.close()
    assert worker_threads() == []
    check = sqlite3.connect(path)
    try:
        assert check.execute("SELECT value FROM meta WHERE key='k'").fetchone()[0] == "v"
    finally:
        check.close()
    with pytest.raises(StoreClosed):
        await db.run(lambda c: 1)


async def test_close_checkpoints_so_no_wal_content_is_left_behind(path):
    db = await Database.open(path)
    await db.run(lambda c: c.execute("INSERT INTO meta VALUES ('k', 'v')"))
    await db.close()
    wal = path.with_name(path.name + "-wal")
    assert not wal.exists() or wal.stat().st_size == 0


async def test_opening_twice_in_one_process_gives_two_independent_workers_that_both_close(path):
    first = await Database.open(path)
    try:
        second = await Database.open(path)
        assert len(worker_threads()) == 2
        await second.close()
    finally:
        await first.close()
    assert worker_threads() == []


def test_migrations_are_numbered_without_gaps_and_end_at_the_schema_version():
    assert [m.version for m in schema.MIGRATIONS] == list(range(1, schema.SCHEMA_VERSION + 1))
    assert all(m.description for m in schema.MIGRATIONS)


async def test_a_read_only_file_is_reported_with_fixed_text_and_left_alone(path):
    import os
    import stat

    db = await Database.open(path)
    await db.close()
    before = digest(path)
    os.chmod(path, stat.S_IREAD)
    try:
        with pytest.raises(MemoryStoreError) as caught:
            await Database.open(path)
        assert str(path) not in str(caught.value) and caught.value.code in {
            "unavailable",
            "store_error",
        }
        assert digest(path) == before
    finally:
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
    assert worker_threads() == []
