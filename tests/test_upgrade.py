"""10.1 disk contracts. Legacy payloads use the oldest committed writers' shapes.

Schema 1 comes from f91a443; journal/config/schedules from d29b22f; voice from
ca41a32; companion/undo from 539e7ce; knights from 8d58fc4; routing from 42bfcb1.
No restore path turns saved approvals into authority.
"""

import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from zoro.storage import FormatRefused, read_document, write_document
from zoro.upgrade import upgrade

DOCUMENTS = {
    "installation": {"version": "0.1.0", "install_root": "C:\\Zoro", "shortcuts": []},
    "companion": {"name": "Zoro", "look": "pebble", "onboarded": True},
    "voice": {"language": "en", "speed": 1.2},
    "routing": {"enabled": False},
    # D127: Phase 8 exchanges are Windows paths on Windows, absolute Linux paths on Linux.
    "phase8": {
        "exchange": "/srv/zoro-exchange" if sys.platform.startswith("linux") else "C:\\ZoroExchange"
    },
    "desktop": {"apps": [{"name": "Notepad", "process": "notepad.exe"}]},
    "verified": {"version": 1, "models": {"old:model": {"kept": "verbatim"}}},
    "autonomy": {"version": 1},
    "schedules": {"version": 1, "scopes": {}, "schedules": []},
    "knights": {"task_id": "a" * 32, "goal": "old task", "stages": [], "knights": []},
    "undo-index": {
        "version": 1,
        "next_sequence": 1,
        "pruned_undoable": 0,
        "pending_delete": [],
        "operations": {},
    },
    "memory-export": {
        "format": "zoro-memory-export",
        "version": 1,
        "schema_version": 1,
        "memories": [],
        "runs": [],
    },
}


@pytest.mark.parametrize("kind", DOCUMENTS)
def test_oldest_documents_upgrade_with_exact_backup_and_no_field_loss(tmp_path, kind):
    path = tmp_path / "old.json"
    original = json.dumps(DOCUMENTS[kind], indent=1).encode()
    path.write_bytes(original)
    backup = upgrade(kind, path)
    assert backup is not None and backup.read_bytes() == original
    assert json.loads(path.read_bytes()) == {**DOCUMENTS[kind], "_format_version": 1}
    assert (
        read_document(path, native=None if kind == "installation" else "version") == DOCUMENTS[kind]
    )
    assert upgrade(kind, path) is None  # Idempotent, no repeated backups.


@pytest.mark.parametrize("kind", DOCUMENTS)
def test_future_documents_refuse_without_rewrite_or_backup(tmp_path, kind):
    path = tmp_path / "future.json"
    original = json.dumps({**DOCUMENTS[kind], "_format_version": 999}).encode()
    path.write_bytes(original)
    with pytest.raises(FormatRefused, match="newer Zoro"):
        upgrade(kind, path)
    with pytest.raises(FormatRefused, match="newer Zoro"):
        write_document(path, DOCUMENTS[kind], native=None if kind == "installation" else "version")
    assert path.read_bytes() == original
    assert not (tmp_path / ".upgrade-backups").exists()


@pytest.mark.parametrize("kind", ["journal", "ledger", "queue", "undo-journal"])
def test_record_streams_keep_every_byte_of_torn_tail_and_every_field(tmp_path, kind):
    path = tmp_path / "old.jsonl"
    head = {"e": "begin", "v": 1, "run": "a" * 32, "goal": "old goal"}
    if kind == "ledger":
        head = {"e": "mark", "s": "old", "until": "2026-01-01T00:00:00+00:00"}
    elif kind == "queue":
        head = {"e": "settle", "id": "a" * 32}
    elif kind == "undo-journal":
        head = {"event": "begin", "operation_id": "a" * 32, "sequence": 1}
    tail = b'{"crash":'
    original = json.dumps(head).encode() + b"\n" + tail
    path.write_bytes(original)
    backup = upgrade(kind, path)
    assert backup.read_bytes() == original
    first, after = path.read_bytes().split(b"\n", 1)
    assert json.loads(first) == {**head, "_format_version": 1}
    assert after == tail
    assert upgrade(kind, path) is None
    future = json.dumps({**head, "_format_version": 2}).encode() + b"\n"
    path.write_bytes(future)
    with pytest.raises(FormatRefused, match="newer Zoro"):
        upgrade(kind, path)
    assert path.read_bytes() == future


def test_backup_failure_leaves_original_unchanged(tmp_path, monkeypatch):
    import zoro.storage as storage

    path = tmp_path / "voice.json"
    path.write_text('{"speed":1.1}')
    original = path.read_bytes()
    monkeypatch.setattr(storage, "backup", lambda path: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError):
        upgrade("voice", path)
    assert path.read_bytes() == original


@pytest.mark.parametrize("version", [True, -1, "1", None, 1.0])
def test_invalid_markers_refuse_instead_of_becoming_legacy(tmp_path, version):
    path = tmp_path / "voice.json"
    path.write_text(json.dumps({"_format_version": version}))
    with pytest.raises(FormatRefused):
        upgrade("voice", path)


async def test_memory_upgrade_backup_contains_committed_wal_and_old_schema(tmp_path):
    from test_memory_migrations import RUN, build

    from zoro.memory.db import Database
    from zoro.memory.schema import SCHEMA_VERSION

    path = tmp_path / "memory.sqlite3"
    await build(path, 1)
    writer = sqlite3.connect(path)
    try:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("UPDATE runs SET goal='committed WAL row' WHERE id=?", (RUN,))
        writer.commit()
        db = await Database.open(path)
        await db.close()
        backups = list((tmp_path / ".upgrade-backups").glob("*.bak"))
        assert len(backups) == 1
        with sqlite3.connect(backups[0]) as old:
            assert old.execute("PRAGMA user_version").fetchone()[0] == 1
            assert (
                old.execute("SELECT goal FROM runs WHERE id=?", (RUN,)).fetchone()[0]
                == "committed WAL row"
            )
        with sqlite3.connect(path) as new:
            assert new.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
            assert (
                new.execute("SELECT goal FROM runs WHERE id=?", (RUN,)).fetchone()[0]
                == "committed WAL row"
            )
    finally:
        writer.close()


@pytest.mark.parametrize(
    "kind",
    ["companion", "voice", "routing", "phase8", "verified", "autonomy", "schedules", "desktop"],
)
async def test_real_loaders_refuse_future_before_defaulting(tmp_path, kind):
    from zoro.autonomy.config import load_config as autonomy
    from zoro.autonomy.schedules import ScheduleDamaged, ScheduleStore
    from zoro.desktop.apps import AllowList
    from zoro.execution.config import load_config as phase8
    from zoro.intelligence.generative.verified import VerifiedModels
    from zoro.persona.settings import load as companion
    from zoro.routing.settings import load as routing
    from zoro.voice.settings import load as voice

    path = tmp_path / "future.json"
    path.write_text(json.dumps({**DOCUMENTS[kind], "_format_version": 9}))
    loaders = {
        "companion": companion,
        "voice": voice,
        "routing": routing,
        "phase8": phase8,
        "verified": VerifiedModels,
        "autonomy": autonomy,
        "desktop": AllowList.load,
    }
    store = ScheduleStore(path)
    try:
        with pytest.raises((ValueError, ScheduleDamaged), match="newer Zoro"):
            if kind == "schedules":
                await store.load()
            else:
                loaders[kind](path)
    finally:
        await store.close()


def test_operator_upgrade_command_is_replayed(tmp_path):
    path = tmp_path / "voice.json"
    path.write_text('{"speed":1.1}')
    done = subprocess.run(
        [sys.executable, "-m", "zoro.upgrade", "voice", str(path)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert "Backed up" in done.stdout
    path.write_text('{"_format_version":9}')
    done = subprocess.run(
        [sys.executable, "-m", "zoro.upgrade", "voice", str(path)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 2 and "newer Zoro" in done.stderr


async def test_real_stream_readers_refuse_newer_native_and_envelope_versions(tmp_path):
    from zoro.autonomy.files import read_lines
    from zoro.autonomy.journal import read_records

    for field in ("v", "_format_version"):
        path = tmp_path / "journal.jsonl"
        original = json.dumps({"e": "begin", field: 8}).encode() + b"\n"
        path.write_bytes(original)
        with pytest.raises(ValueError, match="newer Zoro"):
            read_records(path)
        if field == "_format_version":
            with pytest.raises(ValueError, match="newer Zoro"):
                read_lines(path, 4096)
        assert path.read_bytes() == original


async def test_archive_migration_keeps_old_state_bytes_and_refuses_future_marker(tmp_path):
    from zoro.agent.state import AgentState, Status
    from zoro.session import write_state
    from zoro.storage import read_state

    state = AgentState(goal="old pending task", status=Status.WAITING_APPROVAL)
    folder = tmp_path / state.task_id
    folder.mkdir()
    path = folder / "state.json"
    original = state.model_dump_json().encode()
    path.write_bytes(original)
    saved = upgrade("state", path)
    assert saved.read_bytes() == path.read_bytes() == original
    assert read_state(path)["status"] == "waiting_approval"
    marker = folder / "state.json.format.json"
    marker.write_text('{"kind":"state","_format_version":4}')
    with pytest.raises(FormatRefused, match="newer Zoro"):
        read_state(path)
    with pytest.raises(FormatRefused, match="newer Zoro"):
        write_state(state, tmp_path)
    assert path.read_bytes() == original


async def test_newer_undo_index_never_rebuilds_or_changes_files(tmp_path):
    import asyncio

    from zoro.tools.base import ToolError
    from zoro.tools.workspace.backend import journal_class

    Journal = journal_class()  # noqa: N806 - D127: Journal on Windows, PosixJournal on Linux
    from zoro.tools.workspace.write_capability import WorkspaceWriteCapability

    root, data = tmp_path / "grant", tmp_path / "undo"
    root.mkdir()
    data.mkdir()
    index = data / "index.json"
    index.write_text(json.dumps({**DOCUMENTS["undo-index"], "version": 2}))
    original = index.read_bytes()
    async with await WorkspaceWriteCapability.open(root) as writer:
        journal = Journal(data, writer._read._owner.root)

        def read():
            with journal.locked():
                journal.rows()

        with pytest.raises(ToolError, match="newer Zoro"):
            await asyncio.to_thread(read)
    assert index.read_bytes() == original
    assert list(root.iterdir()) == []


async def test_unknown_undo_journal_record_never_executes_undo(tmp_path):
    import asyncio

    from zoro.tools.base import ToolError
    from zoro.tools.workspace.backend import journal_class

    Journal = journal_class()  # noqa: N806 - D127: Journal on Windows, PosixJournal on Linux
    from zoro.tools.workspace.write_capability import WorkspaceWriteCapability

    root, data = tmp_path / "grant", tmp_path / "undo"
    root.mkdir()
    data.mkdir()
    path = data / ("a" * 32 + ".jsonl")
    path.write_text(
        json.dumps(
            {"event": "begin", "operation_id": "a" * 32, "sequence": 1, "_format_version": 2}
        )
        + "\n"
    )
    original = path.read_bytes()
    async with await WorkspaceWriteCapability.open(root) as writer:
        journal = Journal(data, writer._read._owner.root)

        def read():
            with journal.locked():
                journal.records(path)

        with pytest.raises(ToolError, match="newer Zoro"):
            await asyncio.to_thread(read)
    assert path.read_bytes() == original


def test_voice_refusal_keeps_the_domain_error_for_the_visible_loader(tmp_path):
    from zoro.voice.settings import SettingsRefused, load

    path = tmp_path / "voice.json"
    path.write_text('{"_format_version":2}')
    with pytest.raises(SettingsRefused, match="newer Zoro"):
        load(path)


def test_torn_current_stream_is_backed_up_before_existing_crash_repair(tmp_path):
    from zoro.autonomy.files import append_line

    path = tmp_path / "queue.jsonl"
    original = b'{"e":"settle","id":"old","_format_version":1}\n{"torn":'
    path.write_bytes(original)
    append_line(path, {"e": "settle", "id": "new"}, 4096)
    assert any(p.read_bytes() == original for p in (tmp_path / ".upgrade-backups").glob("*.bak"))


def test_upgrade_cli_validation_never_echoes_stored_values(tmp_path):
    path = tmp_path / "routing.json"
    original = b'{"api_key":"SYNTHETIC_SECRET_IN_BAD_FIELD"}'
    path.write_bytes(original)
    done = subprocess.run(
        [sys.executable, "-m", "zoro.upgrade", "routing", str(path)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 2
    assert "SYNTHETIC_SECRET_IN_BAD_FIELD" not in done.stdout + done.stderr
    assert path.read_bytes() == original


async def test_unknown_journal_format_is_a_visible_unfinished_record(tmp_path):
    from zoro.autonomy.journal import ActionJournal

    run_id = "a" * 32
    path = tmp_path / f"{run_id}.jsonl"
    original = json.dumps({"e": "begin", "run": run_id, "v": 2}).encode() + b"\n"
    path.write_bytes(original)
    store = ActionJournal(tmp_path)
    try:
        rows = await store.list_unfinished()
        assert len(rows) == 1 and "newer Zoro" in rows[0].damaged
        assert path.read_bytes() == original
    finally:
        await store.close()


def test_upgrade_refuses_before_producing_a_store_its_reader_cannot_open(tmp_path):
    from zoro.intelligence.generative.verified import MAX_RECORD_BYTES, VerifiedModels

    path = tmp_path / "verified.json"
    data = {"version": 1, "models": {"old": {"note": ""}}}
    overhead = len(json.dumps(data).encode())
    data["models"]["old"]["note"] = "x" * (MAX_RECORD_BYTES - overhead)
    original = json.dumps(data).encode()
    path.write_bytes(original)
    assert "old" in VerifiedModels(path).models
    with pytest.raises(FormatRefused, match="too large"):
        upgrade("verified", path)
    assert path.read_bytes() == original


async def test_undo_migration_keeps_the_real_cached_disk_budget_correct(tmp_path):
    import asyncio

    from zoro.tools.workspace.backend import journal_class

    Journal = journal_class()  # noqa: N806 - D127: Journal on Windows, PosixJournal on Linux
    from zoro.tools.workspace.write_capability import WorkspaceWriteCapability

    root, data = tmp_path / "grant", tmp_path / "undo"
    root.mkdir()
    data.mkdir()
    operation = "a" * 32
    path = data / f"{operation}.jsonl"
    original = (
        json.dumps({"event": "begin", "operation_id": operation, "sequence": 1})
        + '\n{"event":"complete"}\n'
    ).encode()
    path.write_bytes(original)
    index = {
        "version": 1,
        "next_sequence": 2,
        "pruned_undoable": 7,
        "pending_delete": [],
        "operations": {operation: {"sequence": 1, "status": "applied", "size": len(original)}},
    }
    (data / "index.json").write_text(json.dumps(index))
    saved = upgrade("undo-journal", path)
    assert saved.read_bytes() == original
    async with await WorkspaceWriteCapability.open(root) as writer:
        journal = Journal(data, writer._read._owner.root)

        def measure():
            with journal.locked():
                rows = journal.rows()
                return journal._size(), rows

        size, rows = await asyncio.to_thread(measure)
    assert size == path.stat().st_size
    assert rows[0]["status"] == "applied"
    assert json.loads((data / "index.json").read_bytes())["pruned_undoable"] == 7


async def test_wipe_removes_real_memory_migration_backup_without_artifact_root(tmp_path):
    from test_memory_migrations import build

    from zoro.memory.service import MemoryService

    path = tmp_path / "memory" / "m.db"
    await build(path, 2)
    service = await MemoryService.open(path)
    try:
        backups = path.parent / ".upgrade-backups"
        saved = list(backups.glob("*.bak"))
        assert len(saved) == 1
        old = sqlite3.connect(saved[0])
        try:
            assert "zqmigrated" in old.execute("SELECT content FROM memories").fetchone()[0]
        finally:
            old.close()
        result = await service.wipe()
        assert result["artifact_items_left"] == 0
        assert not backups.exists()
        assert not any((await service.counts()).values())
        assert (await service.wipe())["artifact_items_left"] == 0
    finally:
        await service.close()


def _run_upgrade_backup(root):
    from memory_fixtures import make_state

    folder = root / ("a" * 32)
    folder.mkdir(parents=True)
    state = folder / "state.json"
    state.write_text(make_state("old private run text").model_dump_json(), encoding="utf-8")
    saved = upgrade("state", state)
    assert saved is not None and saved.exists()
    return folder, saved


def test_artifact_purge_owns_run_upgrade_backup_folder(tmp_path):
    from zoro.memory import artifacts

    root = tmp_path / "artifacts"
    folder, saved = _run_upgrade_backup(root)
    result = artifacts.purge(root)
    assert result.left == 0 and result.folders == 1
    assert not folder.exists() and not saved.exists()


@pytest.mark.parametrize("scope", ["memory", "run"])
@pytest.mark.parametrize(
    "obstruction", ["locked", "folder_link", "file_reparse", "nested", "unreadable"]
)
async def test_wipe_backup_refusals_are_counted_and_never_follow_links(
    tmp_path, monkeypatch, scope, obstruction
):
    from types import SimpleNamespace

    from test_memory_review_store import make_link

    from zoro.memory import artifacts
    from zoro.memory.service import MemoryService

    service = await MemoryService.open(tmp_path / "memory" / "m.db")
    root = tmp_path / "artifacts"
    root.mkdir()
    parent = service.path.parent if scope == "memory" else root / ("b" * 32)
    parent.mkdir(exist_ok=True)
    backups = parent / ".upgrade-backups"
    outside = tmp_path / "outside"
    outside.mkdir()
    precious = outside / "private.bak"
    precious.write_bytes(b"outside private bytes")
    if obstruction == "folder_link":
        make_link(backups, outside)
        saved = backups / precious.name
    else:
        backups.mkdir()
        saved = backups / "private.bak"
        saved.write_bytes(b"private backup bytes")
        if obstruction == "locked":
            real_remove = artifacts._remove
            monkeypatch.setattr(
                artifacts, "_remove", lambda p: False if Path(p) == saved else real_remove(p)
            )
        elif obstruction == "file_reparse":
            import stat

            real_lstat = artifacts.os.lstat

            def reparse(p, *args, **kwargs):
                if Path(p) == saved:
                    return SimpleNamespace(st_mode=stat.S_IFREG, st_file_attributes=0x400)
                return real_lstat(p, *args, **kwargs)

            monkeypatch.setattr(artifacts.os, "lstat", reparse)
        elif obstruction == "nested":
            saved.unlink()
            saved.mkdir()
            (saved / "nested.bak").write_bytes(b"do not recurse")
        elif obstruction == "unreadable":
            real_listdir = artifacts.os.listdir

            def inaccessible(p):
                if Path(p) == backups:
                    raise PermissionError("backup directory inaccessible")
                return real_listdir(p)

            monkeypatch.setattr(artifacts.os, "listdir", inaccessible)
    try:
        result = await service.wipe(root)
        assert result["artifact_items_left"] >= 1
        assert saved.exists()
        assert precious.read_bytes() == b"outside private bytes"
    finally:
        await service.close()


async def test_wipe_backup_deletion_is_off_loop(tmp_path, monkeypatch):
    import threading

    from zoro.memory import artifacts
    from zoro.memory.service import MemoryService

    service = await MemoryService.open(tmp_path / "memory" / "m.db")
    backups = service.path.parent / ".upgrade-backups"
    backups.mkdir()
    (backups / "old.bak").write_bytes(b"old memory")
    seen = []
    real_remove = artifacts._remove

    def observed(path):
        seen.append(threading.current_thread() is threading.main_thread())
        return real_remove(path)

    monkeypatch.setattr(artifacts, "_remove", observed)
    try:
        await service.wipe()
        assert seen == [False]
    finally:
        await service.close()


def test_installer_manifest_tests_are_skipped_on_non_windows():
    import builtins
    from types import SimpleNamespace

    target = Path(__file__).with_name("test_install_manifest_format.py")
    original_import = builtins.__import__

    def platform_import(name, *args, **kwargs):
        return (
            SimpleNamespace(name="posix")
            if name == "os"
            else original_import(name, *args, **kwargs)
        )

    namespace = {
        "__file__": str(target),
        "__name__": "manifest_tests_on_posix",
        "__builtins__": {**vars(builtins), "__import__": platform_import},
    }
    exec(compile(target.read_text(encoding="utf-8"), str(target), "exec"), namespace)
    marks = namespace.get("pytestmark", [])
    if not isinstance(marks, list):
        marks = [marks]
    assert any(
        mark.name == "skipif" and mark.args[0] is True and mark.kwargs.get("reason")
        for mark in marks
    ), "PowerShell manifest tests must skip with a reason on non-Windows hosts"


@pytest.mark.parametrize("obstruction", ["linked_root", "unreadable_root"])
async def test_wipe_never_claims_completion_for_inaccessible_artifact_backups(
    tmp_path, monkeypatch, obstruction
):
    from test_memory_review_store import make_link

    from zoro.memory import artifacts
    from zoro.memory.service import MemoryService

    service = await MemoryService.open(tmp_path / "memory" / "m.db")
    outside = tmp_path / "outside"
    folder, saved = _run_upgrade_backup(outside)
    original_state = (folder / "state.json").read_bytes()
    if obstruction == "linked_root":
        root = tmp_path / "artifacts"
        make_link(root, outside)
    else:
        root = outside
        real_listdir = artifacts.os.listdir

        def inaccessible(path):
            if Path(path) == root:
                raise PermissionError("root inaccessible")
            return real_listdir(path)

        monkeypatch.setattr(artifacts.os, "listdir", inaccessible)
    try:
        result = await service.wipe(root)
        assert result["artifact_items_left"] >= 1
        assert folder.exists() and saved.exists()
        assert (folder / "state.json").read_bytes() == original_state
    finally:
        await service.close()
