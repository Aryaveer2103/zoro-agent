"""Phase 6: the real schema chain, step by step, with data at every version (D88).

Each version is built by opening the file with only the first N migrations (what an older build
would have written), filling it with the rows that version knows about, then opening it with the
current chain. Rows survive, search still finds them, and a file from a newer chain is refused
untouched. There is no downgrade: the recorded contract is refusal."""

import hashlib
import sqlite3

import pytest
from memory_fixtures import make_state

from zoro.memory import schema
from zoro.memory.db import Database
from zoro.memory.errors import MemoryStoreError, StoreNewer
from zoro.memory.service import MemoryService

RUN = "ab" * 16
MEMORY = "cd" * 16


def raw(path, statement, params=()):
    conn = sqlite3.connect(path)
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        rows = conn.execute(statement, params).fetchall()
        conn.commit()
        return rows
    finally:
        conn.close()


async def build(path, version):
    """A file exactly as a build that knew only schema `version` would have left it."""
    db = await Database.open(path, migrations=schema.MIGRATIONS[:version])
    assert db.schema_version == version
    await db.close()
    seq = raw(
        path,
        "INSERT INTO runs(id, goal, status, started_at, finished_at, final_result)"
        " VALUES (?, 'old goal zqmigrated', 'completed', 't0', 't1', 'old answer') RETURNING seq",
        (RUN,),
    )[0][0]
    raw(
        path,
        "INSERT INTO runs_fts(rowid, goal, answer, steps, note)"
        " VALUES (?, 'old goal zqmigrated', 'old answer', '', '')",
        (seq,),
    )
    if version >= 2:
        mseq = raw(
            path,
            "INSERT INTO memories(id, kind, content, confidence, source_kind, source_ref,"
            " created_at, updated_at) VALUES (?, 'fact', 'old memory zqmigrated', 'stated',"
            " 'viewer', 'typed by you', 't0', 't0') RETURNING seq",
            (MEMORY,),
        )[0][0]
        raw(
            path,
            "INSERT INTO memories_fts(rowid, content, source)"
            " VALUES (?, 'old memory zqmigrated', '')",
            (mseq,),
        )


@pytest.mark.parametrize("version", range(1, schema.SCHEMA_VERSION))
async def test_a_file_from_every_older_version_opens_migrates_and_keeps_its_data(tmp_path, version):
    path = tmp_path / "m.db"
    await build(path, version)
    service = await MemoryService.open(path)
    try:
        assert service.schema_version == schema.SCHEMA_VERSION
        run = await service.get_run(RUN)
        assert run["goal"] == "old goal zqmigrated" and run["final_result"] == "old answer"
        assert [r["id"] for r in (await service.search_runs("zqmigrated"))["results"]] == [RUN]
        if version >= 2:
            found = await service.search_memories("zqmigrated")
            assert [m["content"] for m in found["memories"]] == ["old memory zqmigrated"]
            assert (await service.get_memory(MEMORY))["by"] == "stated by you"
        # The migrated file takes new data of every later kind.
        await service.record_run(make_state("a new run"))
        counts = await service.counts()
        assert counts["runs"] == 2 and counts["run_metrics"] == 1
        await service.create_project("After migration", "")
        history = [r[0] for r in raw(path, "SELECT version FROM schema_history ORDER BY version")]
    finally:
        await service.close()
    assert history == list(range(1, schema.SCHEMA_VERSION + 1))


async def test_every_migration_is_recorded_with_its_description(tmp_path):
    service = await MemoryService.open(tmp_path / "m.db")
    await service.close()
    rows = raw(
        tmp_path / "m.db", "SELECT version, description FROM schema_history ORDER BY version"
    )
    assert [(v, d) for v, d in rows] == [(m.version, m.description) for m in schema.MIGRATIONS]


async def test_upgrading_one_step_at_a_time_gives_the_same_tables_as_all_at_once(tmp_path):
    stepped = tmp_path / "stepped.db"
    for version in range(1, schema.SCHEMA_VERSION + 1):
        db = await Database.open(stepped, migrations=schema.MIGRATIONS[:version])
        await db.close()
    whole = tmp_path / "whole.db"
    db = await Database.open(whole)
    await db.close()

    def shape(path):
        return sorted(
            (r[0], r[1])
            for r in raw(
                path, "SELECT type, name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"
            )
        )

    assert shape(stepped) == shape(whole)


async def test_a_file_from_a_newer_chain_is_refused_and_left_byte_for_byte(tmp_path):
    path = tmp_path / "m.db"
    newer = schema.MIGRATIONS[-1]
    future = schema.Migration(
        newer.version + 1, "a later build", ("CREATE TABLE from_the_future(x)",)
    )
    db = await Database.open(path, migrations=(*schema.MIGRATIONS, future))
    await db.close()
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    with pytest.raises(StoreNewer):
        await MemoryService.open(path)
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before
    # An older build (fewer migrations) refuses a current file the same way: no downgrade.
    current = tmp_path / "current.db"
    await (await MemoryService.open(current)).close()
    before = hashlib.sha256(current.read_bytes()).hexdigest()
    with pytest.raises(StoreNewer):
        await Database.open(current, migrations=schema.MIGRATIONS[: schema.SCHEMA_VERSION - 2])
    assert hashlib.sha256(current.read_bytes()).hexdigest() == before


async def test_a_failing_later_migration_rolls_back_and_the_file_still_opens_as_before(tmp_path):
    path = tmp_path / "m.db"
    await build(path, 3)
    broken = schema.Migration(
        4, "broken", ("CREATE TABLE half(x)", "INSERT INTO nothing_here VALUES (1)")
    )
    with pytest.raises(MemoryStoreError):
        await Database.open(path, migrations=(*schema.MIGRATIONS[:3], broken))
    assert raw(path, "PRAGMA user_version")[0][0] == 3
    assert not raw(path, "SELECT name FROM sqlite_master WHERE name = 'half'")
    service = await MemoryService.open(path)  # the real chain still upgrades it
    try:
        assert service.schema_version == schema.SCHEMA_VERSION
        assert (await service.get_run(RUN))["goal"] == "old goal zqmigrated"
    finally:
        await service.close()


def test_the_chain_has_no_gaps_and_each_step_has_text():
    assert [m.version for m in schema.MIGRATIONS] == list(range(1, schema.SCHEMA_VERSION + 1))
    assert all(m.description and m.statements for m in schema.MIGRATIONS)
