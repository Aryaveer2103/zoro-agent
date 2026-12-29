"""J: undo journal retention (D71). Real NTFS; oldest-first pruning of final operations only."""

import asyncio
import json
import os
import statistics
import subprocess
import sys
import time

import pytest
from workspace_platform import REAL_WORKSPACE

from zoro import approval_view
from zoro.policy.approvals import PendingApproval
from zoro.tools.base import ToolCall, ToolError
from zoro.tools.registry import ToolRegistry
from zoro.tools.workspace.backend import journal_class
from zoro.tools.workspace.journal import DEFAULT_HISTORY
from zoro.tools.workspace.mutation_tools import register_workspace_mutations
from zoro.tools.workspace.mutations import WorkspaceMutations
from zoro.tools.workspace.write_capability import WorkspaceWriteCapability

Journal = journal_class()  # D127: Journal on Windows (unchanged), PosixJournal on Linux
pytestmark = REAL_WORKSPACE


def service_env(writer, root, data, history=DEFAULT_HISTORY):
    service = WorkspaceMutations(writer, data, undo_history=history)
    registry = ToolRegistry()
    register_workspace_mutations(registry, service)
    return root, data, service, registry


@pytest.fixture
async def opened(tmp_path):
    root, data = tmp_path / "files", tmp_path / "zoro-data"
    root.mkdir()
    async with await WorkspaceWriteCapability.open(root) as writer:
        yield writer, root, data


async def prepared(env, name, **arguments):
    call = ToolCall(name="workspace." + name, arguments=arguments)
    action = env[3].prepare(call)
    pending = PendingApproval(call=call, risk=action.spec.risk, display=action.approval_display)
    view = await approval_view.resolve(pending)
    return action, view


async def edit(env, old, new, path="a.txt"):
    action, _ = await prepared(env, "edit", path=path, replacements=[{"old": old, "new": new}])
    return await action.execute()


async def undo(env):
    action, view = await prepared(env, "undo")
    return await action.execute(), view


def journal_files(data):
    return sorted(p for p in data.glob("*.jsonl"))


def small_operation(journal: Journal) -> None:
    """One complete journal-level operation, as _forward writes it (one locked session)."""
    with journal.locked():
        step = {"kind": "mkdir", "before": None, "after": None}
        journal.reserve([step])
        operation = journal.begin("organise")
        journal.append(operation, {"event": "complete"})


async def test_default_history_is_64():
    assert DEFAULT_HISTORY == 64


async def test_history_size_is_bounded(opened):
    writer, root, data = opened
    for bad in (0, 1001, -1):
        with pytest.raises(ValueError):
            WorkspaceMutations(writer, data, undo_history=bad)


async def test_1100_small_operations_never_block(opened):
    writer, _, data = opened
    journal = Journal(data, writer._read._owner.root)

    def run() -> None:
        for _ in range(1100):
            small_operation(journal)

    await asyncio.to_thread(run)
    assert len(journal_files(data)) == DEFAULT_HISTORY


async def test_30_one_mib_edits_never_block(opened):
    writer, root, data = opened
    env = service_env(writer, root, data)
    body = b"x" * (1024 * 1024 - 16)
    (root / "a.txt").write_bytes(b"v0 " + body)
    for index in range(30):
        result = await edit(env, f"v{index} ", f"v{index + 1} ")
        assert result.status == "applied"
    assert (root / "a.txt").read_bytes() == b"v30 " + body
    total = sum(p.stat().st_size for p in journal_files(data))
    assert total <= 32 * 1024 * 1024  # Pruned to 24 MiB before begin, plus the newest.
    # The newest is still undoable after byte-budget pruning.
    result, _ = await undo(env)
    assert result.status == "undone"
    assert (root / "a.txt").read_bytes() == b"v29 " + body


async def test_undo_newest_after_pruning_and_pruned_is_no_longer_in_history(opened):
    writer, root, data = opened
    env = service_env(writer, root, data, history=3)
    (root / "a.txt").write_bytes(b"v0")
    for index in range(6):
        await edit(env, f"v{index}", f"v{index + 1}")
    assert len(journal_files(data)) == 3
    for expected in (b"v5", b"v4", b"v3"):
        result, view = await undo(env)
        assert result.status == "undone"
        assert (root / "a.txt").read_bytes() == expected
        assert "Undo history: last 3 operations" in view.notice
    with pytest.raises(ToolError, match="no longer in history"):
        await prepared(env, "undo")
    assert (root / "a.txt").read_bytes() == b"v3"


async def test_nothing_pruned_and_nothing_to_undo_keeps_old_message(opened):
    writer, root, data = opened
    env = service_env(writer, root, data, history=3)
    (root / "a.txt").write_bytes(b"v0")
    await edit(env, "v0", "v1")
    await undo(env)
    with pytest.raises(ToolError, match="No un-undone"):
        await prepared(env, "undo")


async def test_uncertain_operation_never_pruned_and_still_blocks(opened, monkeypatch):
    from zoro.tools.workspace.mutations import io as mutation_io  # D127: the in-use module

    writer, root, data = opened
    env = service_env(writer, root, data, history=3)
    (root / "a.txt").write_bytes(b"v0")
    (root / "b.txt").write_bytes(b"b0")
    actual = mutation_io._replace

    def fail(*args):
        raise OSError("simulated failure after intent")

    monkeypatch.setattr(mutation_io, "_replace", fail)
    result = await edit(env, "b0", "b1", path="b.txt")
    assert result.status == "partial"
    uncertain = result.operation_id
    monkeypatch.setattr(mutation_io, "_replace", actual)
    await edit(env, "v0", "v1")
    await edit(env, "v1", "v2")
    with pytest.raises(ToolError, match="unfinished"):
        await edit(env, "v2", "v3")
    assert (root / "a.txt").read_bytes() == b"v2"
    assert (data / (uncertain + ".jsonl")).exists()
    assert len(journal_files(data)) == 3


async def test_in_progress_after_process_crash_is_never_pruned(opened):
    writer, root, data = opened
    (root / "a.txt").write_bytes(b"old")
    done = await asyncio.to_thread(
        subprocess.run,
        [sys.executable, "tests/p22cd_crash_probe.py", str(root), str(data)],
        capture_output=True,
        timeout=30,
    )
    assert done.returncode == 71, done.stderr
    [crashed] = journal_files(data)
    env = service_env(writer, root, data, history=2)
    (root / "b.txt").write_bytes(b"b0")
    await edit(env, "b0", "b1", path="b.txt")
    with pytest.raises(ToolError, match="unfinished"):
        await edit(env, "b1", "b2", path="b.txt")
    assert crashed.exists()
    assert (root / "b.txt").read_bytes() == b"b1"


async def test_index_lost_or_corrupt_is_rebuilt_from_verified_files(opened):
    writer, root, data = opened
    env = service_env(writer, root, data, history=3)
    (root / "a.txt").write_bytes(b"v0")
    for index in range(3):
        await edit(env, f"v{index}", f"v{index + 1}")
    (data / "index.json").write_bytes(b'{"broken":')
    await edit(env, "v3", "v4")
    assert len(journal_files(data)) == 3
    result, _ = await undo(env)
    assert (root / "a.txt").read_bytes() == b"v3"
    (data / "index.json").unlink()
    result, _ = await undo(env)
    assert result.status == "undone" and (root / "a.txt").read_bytes() == b"v2"


async def test_index_records_sequence_status_and_size(opened):
    writer, root, data = opened
    env = service_env(writer, root, data, history=3)
    (root / "a.txt").write_bytes(b"v0")
    await edit(env, "v0", "v1")
    await edit(env, "v1", "v2")
    await undo(env)
    index = json.loads((data / "index.json").read_text())
    entries = sorted(index["operations"].items(), key=lambda item: item[1]["sequence"])
    assert [entry["status"] for _, entry in entries] == ["applied", "undone"]
    for operation, entry in entries:
        assert entry["size"] == (data / (operation + ".jsonl")).stat().st_size


async def test_unexpected_entry_in_journal_directory_still_refuses(opened):
    writer, root, data = opened
    env = service_env(writer, root, data)
    (root / "a.txt").write_bytes(b"v0")
    await edit(env, "v0", "v1")
    (data / "notes.txt").write_bytes(b"x")
    (data / "index.json").unlink()
    with pytest.raises(ToolError):
        await edit(env, "v1", "v2")
    assert (root / "a.txt").read_bytes() == b"v1"


async def test_pruning_never_follows_a_hard_link(opened):
    writer, root, data = opened
    env = service_env(writer, root, data, history=2)
    (root / "a.txt").write_bytes(b"v0")
    await edit(env, "v0", "v1")
    [oldest] = journal_files(data)
    outside = data.parent / "outside.txt"
    os.link(oldest, outside)
    await edit(env, "v1", "v2")
    with pytest.raises(ToolError):
        await edit(env, "v2", "v3")
    assert outside.exists() and oldest.exists()


async def test_begin_latency_flat_at_10_and_1000_operations(opened):
    writer, _, data = opened
    journal = Journal(data, writer._read._owner.root, history=1000)

    def fill(count: int) -> None:
        for _ in range(count):
            small_operation(journal)

    def timed(samples: int = 15) -> float:
        values = []
        for _ in range(samples):
            started = time.perf_counter()
            small_operation(journal)
            values.append(time.perf_counter() - started)
        return statistics.median(values)

    await asyncio.to_thread(fill, 10)
    at_10 = await asyncio.to_thread(timed)
    await asyncio.to_thread(fill, 1000 - 10 - 15 - 45)
    # The best of three medians: a slow fsync elsewhere on the machine must not look like growth.
    at_1000 = min([await asyncio.to_thread(timed) for _ in range(3)])
    assert len(journal_files(data)) == 1000
    # Flat: index-based begin; the old per-file verification grew linearly (D71).
    assert at_1000 < 3 * at_10 + 0.005, (at_10, at_1000)


async def test_prune_runs_under_lock_only(opened):
    writer, _, data = opened
    journal = Journal(data, writer._read._owner.root)
    with pytest.raises(ToolError, match="not locked"):
        journal.prune()


def test_cli_help_names_every_write_tool_and_undo_history():
    import argparse

    from zoro.cli import add_run_options

    parser = argparse.ArgumentParser()
    add_run_options(parser)
    text = " ".join(parser.format_help().split())
    assert "create, edit, organise and undo files in; it asks before each change" in text
    assert "Undo history: last N operations (default 64)" in text
    assert parser.parse_args(["--undo-history", "5"]).undo_history == 5
    assert parser.parse_args([]).undo_history == DEFAULT_HISTORY
    for bad in ("0", "1001", "x"):
        with pytest.raises(SystemExit):
            parser.parse_args(["--undo-history", bad])


def test_session_passes_undo_history_to_the_journal():
    import inspect

    from zoro import session

    assert inspect.signature(session.open_session).parameters["undo_history"].default == 64
    source = inspect.getsource(session)
    assert "WorkspaceMutations(writer, undo_folder, undo_history=undo_history)" in source
