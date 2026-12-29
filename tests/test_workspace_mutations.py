"""g22-a: scripted owner, real NTFS effects; no model service."""

import asyncio
import codecs
import json
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest
from workspace_platform import REAL_WORKSPACE, WINDOWS_ONLY

from zoro import approval_view
from zoro.policy.approvals import Outcome, PendingApproval, PolicyEngine
from zoro.policy.risk import ActionRisk
from zoro.tools.base import ToolCall, ToolError
from zoro.tools.registry import ToolRegistry
from zoro.tools.workspace.mutation_tools import register_workspace_mutations
from zoro.tools.workspace.mutations import WorkspaceMutations
from zoro.tools.workspace.write_capability import WorkspaceWriteCapability

pytestmark = REAL_WORKSPACE


@pytest.fixture
async def env(tmp_path):
    root, data = tmp_path / "files", tmp_path / "zoro-data"
    root.mkdir()
    async with await WorkspaceWriteCapability.open(root) as writer:
        service = WorkspaceMutations(writer, data)
        registry = ToolRegistry()
        register_workspace_mutations(registry, service)
        yield root, data, service, registry


async def prepared(env, name, **arguments):
    registry = env[3]
    call = ToolCall(name="workspace." + name, arguments=arguments)
    action = registry.prepare(call)
    pending = PendingApproval(call=call, risk=action.spec.risk, display=action.approval_display)
    view = await approval_view.resolve(pending)
    return action, view


async def edit(env, old="old", new="new", path="a.txt"):
    action, _ = await prepared(env, "edit", path=path, replacements=[{"old": old, "new": new}])
    return await action.execute()


async def organise(env, pairs):
    action, _ = await prepared(env, "organise", moves=[{"from": a, "to": b} for a, b in pairs])
    return await action.execute()


async def undo(env):
    action, _ = await prepared(env, "undo")
    return await action.execute()


@pytest.mark.parametrize("path", ["../outside", "a.txt:stream", "NUL.txt", "CON", "COM1", "a."])
@pytest.mark.parametrize("tool", ["edit", "organise"])
async def test_path_negative_controls(env, path, tool):
    root = env[0]
    (root / "a.txt").write_bytes(b"old")
    args = (
        {"path": path, "replacements": [{"old": "old", "new": "new"}]}
        if tool == "edit"
        else {"moves": [{"from": "a.txt", "to": path}]}
    )
    with pytest.raises((ToolError, ValueError)):
        await prepared(env, tool, **args)
    assert (root / "a.txt").read_bytes() == b"old"


@pytest.mark.parametrize(
    "content,old",
    [
        (b"old old", "old"),
        (b"old", "absent"),
        (b"old\x00", "old"),
        (b"\xff\xfeo\x00", "o"),
        (b"\xffold", "old"),
    ],
)
async def test_edit_refusals_leave_disk_unchanged(env, content, old):
    (env[0] / "a.txt").write_bytes(content)
    with pytest.raises(ToolError):
        await prepared(env, "edit", path="a.txt", replacements=[{"old": old, "new": "x"}])
    assert (env[0] / "a.txt").read_bytes() == content


async def test_all_replacements_validate_before_any_edit(env):
    (env[0] / "a.txt").write_bytes(b"old other")
    with pytest.raises(ToolError):
        await prepared(
            env,
            "edit",
            path="a.txt",
            replacements=[{"old": "old", "new": "new"}, {"old": "missing", "new": "x"}],
        )
    assert (env[0] / "a.txt").read_bytes() == b"old other"


@pytest.mark.parametrize("old,new", [("\n", "\n"), ("old", "new\x01")])
async def test_edit_cannot_split_crlf_or_insert_binary(env, old, new):
    (env[0] / "a.txt").write_bytes(b"old\r\n")
    with pytest.raises(ToolError):
        await edit(env, old, new)
    assert (env[0] / "a.txt").read_bytes() == b"old\r\n"


async def test_edit_cannot_introduce_a_bom(env):
    (env[0] / "a.txt").write_bytes(b"old")
    with pytest.raises(ToolError):
        await edit(env, new="\ufeffnew")
    assert (env[0] / "a.txt").read_bytes() == b"old"


async def test_edit_stale_prepare_and_single_use(env):
    target = env[0] / "a.txt"
    target.write_bytes(b"old")
    action, _ = await prepared(
        env, "edit", path="a.txt", replacements=[{"old": "old", "new": "new"}]
    )
    target.write_bytes(b"changed")
    with pytest.raises(ToolError, match="changed"):
        await action.execute()
    with pytest.raises(ToolError, match="single-use"):
        await action.execute()
    assert target.read_bytes() == b"changed"


async def test_unresolved_preview_cannot_execute_or_render(env):
    call = ToolCall(
        name="workspace.edit",
        arguments={"path": "a.txt", "replacements": [{"old": "x", "new": "y"}]},
    )
    action = env[3].prepare(call)
    with pytest.raises(ValueError):
        approval_view.build(
            PendingApproval(call=call, risk=action.spec.risk, display=action.approval_display)
        )
    with pytest.raises(ToolError, match="prepar"):
        await action.execute()


@pytest.mark.parametrize("bom", [b"", codecs.BOM_UTF8])
@pytest.mark.parametrize("newline", [b"\n", b"\r\n", b"\r"])
async def test_edit_success_bom_newlines_diff_and_exact_undo(env, bom, newline):
    target = env[0] / "a.txt"
    original = bom + b"old" + newline + b"tail" + newline
    target.write_bytes(original)
    action, view = await prepared(
        env, "edit", path="a.txt", replacements=[{"old": "old", "new": "new\nline"}]
    )
    assert "-old" in "\n".join(view.details) and "+new" in "\n".join(view.details)
    result = await action.execute()
    assert result.status == "applied"
    assert target.read_bytes() == bom + b"new" + newline + b"line" + newline + b"tail" + newline
    assert await undo(env)
    assert target.read_bytes() == original
    with pytest.raises(ToolError):
        await prepared(env, "undo")


async def test_edit_changed_afterwards_refuses_undo(env):
    (env[0] / "a.txt").write_bytes(b"old")
    await edit(env)
    (env[0] / "a.txt").write_bytes(b"owner edit")
    with pytest.raises(ToolError, match="step"):
        await prepared(env, "undo")
    assert (env[0] / "a.txt").read_bytes() == b"owner edit"


async def test_edit_crash_after_temp_flush_before_replace(env, monkeypatch):
    from zoro.tools.workspace.mutations import io as mutation_io  # D127: the in-use module

    target = env[0] / "a.txt"
    target.write_bytes(b"old")

    def crash(*args):
        raise OSError("injected crash before replace")

    monkeypatch.setattr(mutation_io, "_replace", crash)
    result = await edit(env)
    assert result.status == "partial"
    assert target.read_bytes() == b"old"
    assert sorted(p.name for p in env[0].iterdir()) == ["a.txt"]


async def test_staging_cleanup_failure_closes_handles_and_retires_grant(env, monkeypatch):
    from zoro.tools.workspace import backend
    from zoro.tools.workspace.mutations import io as mutation_io  # D127: the in-use module

    windows_create = backend.creator()  # D127: windows_create on Windows, posix_create on Linux

    (env[0] / "a.txt").write_bytes(b"old")
    monkeypatch.setattr(
        mutation_io, "_replace", lambda *a: (_ for _ in ()).throw(OSError("replace"))
    )
    monkeypatch.setattr(
        windows_create,
        "_delete",
        lambda *a: (_ for _ in ()).throw(ToolError("workspace_limit", "delete failed")),
    )
    result = await edit(env)
    assert result.status == "partial"
    assert "cleanup" in result.message.lower()
    assert (env[0] / "a.txt").read_bytes() == b"old"
    with pytest.raises(ToolError, match="closed"):
        await prepared(env, "undo")


@pytest.mark.parametrize(
    "pairs",
    [
        [("missing", "b")],
        [("a", "b"), ("a", "c")],
        pytest.param(
            [("a", "c"), ("b", "C")],
            marks=WINDOWS_ONLY("test_workspace_posix.py::test_case_distinct_plan_is_two_names"),
        ),
        [("a", "b")],
        [("a", "a")],
        [("dir", "dir/child")],
        [("a", "b"), ("b", "a")],
        [("a", "z"), ("missing", "other")],
    ],
)
async def test_whole_plan_refusals(env, pairs):
    root = env[0]
    (root / "a").write_bytes(b"A")
    (root / "b").write_bytes(b"B")
    (root / "dir").mkdir()
    with pytest.raises(ToolError):
        await prepared(env, "organise", moves=[{"from": a, "to": b} for a, b in pairs])
    assert (root / "a").read_bytes() == b"A" and (root / "b").read_bytes() == b"B"
    assert sorted(p.name for p in root.iterdir()) == ["a", "b", "dir"]


async def test_organise_plan_cap(env):
    with pytest.raises(ToolError):
        await prepared(
            env, "organise", moves=[{"from": str(i), "to": str(i + 1000)} for i in range(501)]
        )


async def test_organise_success_full_plan_and_undo_created_dirs(env):
    root = env[0]
    (root / "a").write_bytes(b"A")
    (root / "dir").mkdir()
    (root / "dir" / "child").write_bytes(b"B")
    root_mtime = root.stat().st_mtime_ns
    result = await organise(env, [("a", "new/deep/a"), ("dir", "renamed")])
    assert result.applied_steps >= 2 and result.status == "applied"
    assert (root / "new/deep/a").read_bytes() == b"A"
    assert (root / "renamed/child").read_bytes() == b"B"
    await undo(env)
    assert sorted(p.name for p in root.iterdir()) == ["a", "dir"]
    assert (root / "dir/child").read_bytes() == b"B"
    assert root.stat().st_mtime_ns == root_mtime


async def test_plan_order_resolves_file_chain(env):
    (env[0] / "a").write_bytes(b"A")
    await organise(env, [("a", "b"), ("b", "c")])
    assert (env[0] / "c").read_bytes() == b"A"
    await undo(env)
    assert (env[0] / "a").read_bytes() == b"A" and not (env[0] / "c").exists()


@pytest.mark.parametrize(
    "pairs",
    [
        [("dir", "renamed"), ("renamed/child", "child")],
        [("dir/child", "child"), ("dir", "renamed")],
        [("a", "dir/a"), ("dir", "renamed")],
    ],
)
async def test_order_resolves_nested_directory_moves(env, pairs):
    root = env[0]
    (root / "dir").mkdir()
    (root / "dir/child").write_bytes(b"CHILD")
    (root / "a").write_bytes(b"A")
    before = {p.relative_to(root).as_posix(): p.stat().st_mtime_ns for p in root.rglob("*")}
    assert (await organise(env, pairs)).status == "applied"
    await undo(env)
    assert (root / "dir/child").read_bytes() == b"CHILD"
    assert (root / "a").read_bytes() == b"A"
    assert sorted(p.name for p in root.iterdir()) == ["a", "dir"]
    assert {p.relative_to(root).as_posix(): p.stat().st_mtime_ns for p in root.rglob("*")} == before


async def test_ordered_directory_moves_preserve_long_child_names(env):
    root = env[0]
    (root / "longdirectory").mkdir()
    (root / "longdirectory/Child.txt").write_bytes(b"CHILD")
    result = await organise(env, [("longdirectory", "x"), ("x/Child.txt", "Child.txt")])
    assert result.status == "applied"
    await undo(env)
    assert (root / "longdirectory/Child.txt").read_bytes() == b"CHILD"


async def test_directory_snapshot_mtime_is_not_wildcard_for_unrelated_cached_reads(env):
    root = env[0]
    (root / "dir").mkdir()
    (root / "dir/a").write_bytes(b"A")
    (root / "dir/b").write_bytes(b"B")
    action, _ = await prepared(
        env, "organise", moves=[{"from": "dir/a", "to": "a"}, {"from": "dir", "to": "renamed"}]
    )
    (root / "dir/b").write_bytes(b"OWNER")
    result = await action.execute()
    assert result.status == "partial" and not (root / "renamed").exists()
    await undo(env)
    assert (root / "dir/a").read_bytes() == b"A" and (root / "dir/b").read_bytes() == b"OWNER"


async def test_plan_can_move_its_new_parent_folder(env):
    (env[0] / "a").write_bytes(b"A")
    assert (await organise(env, [("a", "new/a"), ("new", "renamed")])).status == "applied"
    assert (env[0] / "renamed/a").read_bytes() == b"A"
    await undo(env)
    assert (env[0] / "a").read_bytes() == b"A"
    assert sorted(p.name for p in env[0].iterdir()) == ["a"]


async def test_interrupted_undo_finishes_parent_metadata_without_second_move(env, monkeypatch):
    from zoro.tools.workspace.mutations import io as mutation_io  # D127: the in-use module

    root = env[0]
    (root / "dir").mkdir()
    (root / "dir/a").write_bytes(b"A")
    before = (root / "dir").stat().st_mtime_ns
    await organise(env, [("dir/a", "a")])
    restore = mutation_io.restore_parent_times
    monkeypatch.setattr(
        mutation_io,
        "restore_parent_times",
        lambda *a: (_ for _ in ()).throw(OSError("interrupted metadata")),
    )
    with pytest.raises(OSError):
        await undo(env)
    assert (root / "dir/a").read_bytes() == b"A"
    monkeypatch.setattr(mutation_io, "restore_parent_times", restore)
    await undo(env)
    assert (root / "dir").stat().st_mtime_ns == before


async def test_apply_time_clash_partial_then_undo(env):
    root = env[0]
    (root / "a").write_bytes(b"A")
    (root / "b").write_bytes(b"B")
    action, _ = await prepared(
        env, "organise", moves=[{"from": "a", "to": "x"}, {"from": "b", "to": "y"}]
    )
    (root / "y").write_bytes(b"OWNER")
    result = await action.execute()
    assert result.status == "partial" and result.applied_steps == 1
    assert result.undo_available and "clash" in result.message.lower()
    assert (root / "y").read_bytes() == b"OWNER" and (root / "b").read_bytes() == b"B"
    await undo(env)
    assert (root / "a").read_bytes() == b"A" and not (root / "x").exists()


async def test_undo_preflights_all_steps_and_created_folder_contents(env):
    root = env[0]
    for name in ("a", "b"):
        (root / name).write_bytes(name.encode())
    await organise(env, [("a", "new/a"), ("b", "new/b")])
    (root / "new/a").write_bytes(b"changed")
    with pytest.raises(ToolError, match="step"):
        await prepared(env, "undo")
    assert (root / "new/b").read_bytes() == b"b" and not (root / "b").exists()


async def test_created_folder_with_owner_file_is_retained(env):
    root = env[0]
    (root / "a").write_bytes(b"A")
    await organise(env, [("a", "new/a")])
    (root / "new/owner").write_bytes(b"OWNER")
    await undo(env)
    assert (root / "a").read_bytes() == b"A" and (root / "new/owner").read_bytes() == b"OWNER"


async def test_journal_restart_and_write_ahead(env, monkeypatch):
    from zoro.tools.workspace.mutations import io as mutation_io  # D127: the in-use module

    root, data = env[:2]
    (root / "a.txt").write_bytes(b"old")
    actual = mutation_io._replace

    def check(*args):
        records = [
            json.loads(line) for p in data.glob("*.jsonl") for line in p.read_text().splitlines()
        ]
        assert any(r["event"] == "intent" and r["step"]["kind"] == "edit" for r in records)
        actual(*args)

    monkeypatch.setattr(mutation_io, "_replace", check)
    await edit(env)
    await env[2].writer.aclose()
    async with await WorkspaceWriteCapability.open(root) as writer:
        registry = ToolRegistry()
        register_workspace_mutations(registry, WorkspaceMutations(writer, data))
        reopened = (root, data, None, registry)
        await undo(reopened)
        assert (root / "a.txt").read_bytes() == b"old"
        with pytest.raises(ToolError):
            await prepared(reopened, "undo")


async def test_latest_operation_ignores_backward_wall_clock(env, monkeypatch):
    from datetime import UTC, datetime

    from zoro.tools.workspace import journal

    stamps = iter([datetime(2026, 10, 15, tzinfo=UTC), datetime(2026, 10, 14, tzinfo=UTC)])

    class Clock:
        @staticmethod
        def now(zone):
            return next(stamps)

    monkeypatch.setattr(journal, "datetime", Clock)
    (env[0] / "a.txt").write_bytes(b"old")
    await edit(env)
    await edit(env, old="new", new="final")
    await undo(env)
    assert (env[0] / "a.txt").read_bytes() == b"new"


async def test_latest_operation_in_another_grant_is_not_skipped(env, tmp_path):
    (env[0] / "a.txt").write_bytes(b"old")
    await edit(env)
    root = tmp_path / "other-root"
    root.mkdir()
    (root / "a.txt").write_bytes(b"old")
    async with await WorkspaceWriteCapability.open(root) as writer:
        registry = ToolRegistry()
        service = WorkspaceMutations(writer, env[1])
        register_workspace_mutations(registry, service)
        await edit((root, env[1], service, registry))
    with pytest.raises(ToolError, match="grant"):
        await prepared(env, "undo")
    assert (env[0] / "a.txt").read_bytes() == b"new" and (root / "a.txt").read_bytes() == b"new"


@WINDOWS_ONLY(
    "test_workspace_posix.py::test_edit_through_symlink_is_refused, "
    "::test_organise_through_or_into_symlink_is_refused"
)
@pytest.mark.parametrize("tool", ["edit", "organise"])
async def test_junction_and_alias_negative_controls(env, tool):
    root = env[0]
    (root / "real").mkdir()
    (root / "real/a.txt").write_bytes(b"old")
    await asyncio.to_thread(
        subprocess.run,
        ["cmd", "/c", "mklink", "/J", str(root / "alias"), str(root / "real")],
        check=True,
        capture_output=True,
    )
    with pytest.raises(ToolError):
        if tool == "edit":
            await prepared(
                env, tool, path="alias/a.txt", replacements=[{"old": "old", "new": "new"}]
            )
        else:
            await prepared(env, tool, moves=[{"from": "real/a.txt", "to": "alias/new"}])
    assert (root / "real/a.txt").read_bytes() == b"old"


async def test_file_io_does_not_block_loop_and_cancel_joins(env, monkeypatch):
    from zoro.tools.workspace.mutations import io as mutation_io  # D127: the in-use module

    (env[0] / "a.txt").write_bytes(b"old")
    entered, release = asyncio.Event(), threading.Event()
    loop = asyncio.get_running_loop()
    original = mutation_io.read_file

    def held(*args):
        assert threading.get_ident() != env[2].loop_thread
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(10)
        return original(*args)

    monkeypatch.setattr(mutation_io, "read_file", held)
    task = asyncio.create_task(
        prepared(env, "edit", path="a.txt", replacements=[{"old": "old", "new": "new"}])
    )
    await asyncio.wait_for(entered.wait(), 5)
    task.cancel()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert env[2].writer._read._owner.active is None


async def test_all_three_tools_always_ask_and_missing_display_refused(env):
    for spec in env[3].specs():
        assert spec.risk == ActionRisk.LOCAL_WRITE
        assert PolicyEngine().evaluate(spec.risk) == Outcome.ASK_USER
        with pytest.raises(ValueError):
            approval_view.build(PendingApproval(call=ToolCall(name=spec.name), risk=spec.risk))


async def test_500_pair_preview_is_complete(env):
    root = env[0]
    for i in range(500):
        (root / str(i)).write_bytes(b"x")
    action, view = await prepared(
        env, "organise", moves=[{"from": str(i), "to": "new/" + str(i)} for i in range(500)]
    )
    assert len(view.details) == 500 and "499" in view.details[-1]
    assert (await action.execute()).status == "applied"
    await undo(env)
    assert len(list(root.iterdir())) == 500


@pytest.mark.parametrize("tool", ["edit", "organise", "undo"])
async def test_denial_and_policy_hold_mutations(env, tool):
    from zoro.agent.runtime import AgentRuntime
    from zoro.agent.state import AgentState
    from zoro.intelligence.generative.base import Generation
    from zoro.policy.approvals import ApprovalDecision

    root = env[0]
    (root / "a.txt").write_bytes(b"old")
    if tool == "undo":
        await edit(env)
    args = (
        {"path": "a.txt", "replacements": [{"old": "old", "new": "new"}]}
        if tool == "edit"
        else {"moves": [{"from": "a.txt", "to": "b"}]}
        if tool == "organise"
        else {}
    )

    class Script:
        calls = 0

        async def generate(self, request):
            self.calls += 1
            return Generation(
                data={"kind": "tool", "call": {"name": "workspace." + tool, "arguments": args}}
                if self.calls == 1
                else {"kind": "finish", "result": "done"}
            )

    async def deny(pending):
        await approval_view.resolve(pending)
        return ApprovalDecision(call_id=pending.call.id, approved=False)

    await AgentRuntime(Script(), env[3], approval=deny).run(AgentState(goal="test"))
    assert (root / "a.txt").read_bytes() == (b"new" if tool == "undo" else b"old")
    assert not (root / "b").exists()


async def test_overlap_even_when_python_count_would_miss_it(env):
    (env[0] / "a.txt").write_bytes(b"aaaaa")
    with pytest.raises(ToolError):
        await edit(env, "aaa", "x")
    assert (env[0] / "a.txt").read_bytes() == b"aaaaa"


async def test_input_and_output_caps(env):
    (env[0] / "a.txt").write_bytes(b"x" * (1048576 + 1))
    with pytest.raises(ToolError):
        await edit(env, "x", "y")
    (env[0] / "a.txt").write_bytes(b"old" + b"x" * (1048576 - 3))
    with pytest.raises(ToolError):
        await edit(env, "old", "longer")


async def test_a_change_of_a_very_long_line_is_shown_whole(env):
    (env[0] / "a.txt").write_bytes(b"old\n" + b"x" * 10000)
    _, view = await prepared(
        env, "edit", path="a.txt", replacements=[{"old": "x" * 10000, "new": "y" * 10000}]
    )
    shown = "".join(json.loads(line).removeprefix("… ") for line in view.details)
    assert "-" + "x" * 10000 in shown and "+" + "y" * 10000 in shown
    (env[0] / "b.txt").write_bytes(b"old " + b"x" * 900_000)  # Its line is too long for a card.
    _, view = await prepared(
        env, "edit", path="b.txt", replacements=[{"old": "old ", "new": "new\n++i "}]
    )
    shown = [json.loads(line) for line in view.details]
    assert shown == ["@@ at character 0 @@", "-old ", "+new", "+++i "]


async def test_move_source_changed_after_preview(env):
    (env[0] / "a").write_bytes(b"A")
    action, _ = await prepared(env, "organise", moves=[{"from": "a", "to": "b"}])
    (env[0] / "a").write_bytes(b"changed")
    assert (await action.execute()).status == "partial"
    assert (env[0] / "a").read_bytes() == b"changed" and not (env[0] / "b").exists()


async def test_directory_child_changed_refuses_undo(env):
    (env[0] / "dir").mkdir()
    (env[0] / "dir/child").write_bytes(b"A")
    await organise(env, [("dir", "other")])
    (env[0] / "other/child").write_bytes(b"changed")
    with pytest.raises(ToolError, match="step"):
        await prepared(env, "undo")
    assert not (env[0] / "dir").exists()


async def test_undo_rechecks_after_card(env):
    (env[0] / "a.txt").write_bytes(b"old")
    await edit(env)
    action, _ = await prepared(env, "undo")
    (env[0] / "a.txt").write_bytes(b"owner")
    with pytest.raises(ToolError, match="step"):
        await action.execute()
    assert (env[0] / "a.txt").read_bytes() == b"owner"


@pytest.mark.parametrize("during_undo", [False, True])
async def test_recovery_after_move_before_ack(env, monkeypatch, during_undo):
    root = env[0]
    (root / "a").write_bytes(b"A")
    if during_undo:
        await organise(env, [("a", "b")])
    original = env[2].journal.append

    def interrupted(operation, record):
        if record["event"] == ("undo_done" if during_undo else "done"):
            raise OSError("crash after move")
        original(operation, record)

    monkeypatch.setattr(env[2].journal, "append", interrupted)
    if during_undo:
        with pytest.raises(OSError):
            await undo(env)
    else:
        assert (await organise(env, [("a", "b")])).status == "partial"
    monkeypatch.setattr(env[2].journal, "append", original)
    await undo(env)
    assert (root / "a").read_bytes() == b"A" and not (root / "b").exists()
    with pytest.raises(ToolError):
        await prepared(env, "undo")


async def test_journal_fsync_failure_precedes_write(env, monkeypatch):
    from zoro.tools.workspace import journal

    (env[0] / "a.txt").write_bytes(b"old")
    monkeypatch.setattr(journal.os, "fsync", lambda _: (_ for _ in ()).throw(OSError("flush")))
    with pytest.raises(OSError):
        await edit(env)
    assert (env[0] / "a.txt").read_bytes() == b"old"


async def test_corrupt_journal_refuses_without_changes(env):
    (env[0] / "a.txt").write_bytes(b"old")
    await edit(env)
    path = next(env[1].glob("*.jsonl"))
    with path.open("ab") as stream:
        stream.write(b'{"event":')
    with pytest.raises(ToolError, match="corrupt"):
        await prepared(env, "undo")
    assert (env[0] / "a.txt").read_bytes() == b"new"


async def test_journal_capacity_stops_before_effect(env, monkeypatch):
    from zoro.tools.workspace import journal

    (env[0] / "a.txt").write_bytes(b"old")
    monkeypatch.setattr(journal, "MAX_JOURNAL_BYTES", 100)
    with pytest.raises(ToolError):
        await edit(env)
    assert (env[0] / "a.txt").read_bytes() == b"old"


async def test_journal_inside_grant_refused(env):
    service = WorkspaceMutations(env[2].writer, env[0] / "undo")
    reg = ToolRegistry()
    register_workspace_mutations(reg, service)
    (env[0] / "a.txt").write_bytes(b"old")
    with pytest.raises(ToolError):
        await edit((env[0], None, service, reg))
    assert (env[0] / "a.txt").read_bytes() == b"old"


async def test_real_process_crash_keeps_original(env):
    (env[0] / "a.txt").write_bytes(b"old")
    done = await asyncio.to_thread(
        subprocess.run,
        [sys.executable, "tests/p22cd_crash_probe.py", str(env[0]), str(env[1])],
        capture_output=True,
        timeout=30,
    )
    assert done.returncode == 71, done.stderr
    assert (env[0] / "a.txt").read_bytes() == b"old"
    await undo(env)
    assert (env[0] / "a.txt").read_bytes() == b"old"


async def test_parent_conflict_is_refused_before_any_move(env):
    for path in ("a", "b"):
        (env[0] / path).write_bytes(path.encode())
    with pytest.raises(ToolError):
        await prepared(
            env,
            "organise",
            moves=[{"from": "a", "to": "new/file"}, {"from": "b", "to": "new/file/child"}],
        )
    assert not (env[0] / "new").exists()


async def test_tree_snapshot_total_cap(env, monkeypatch):
    from zoro.tools.workspace import mutations

    for folder in ("a", "b"):
        (env[0] / folder).mkdir()
        for index in range(2):
            (env[0] / folder / str(index)).write_bytes(b"x")
    monkeypatch.setattr(mutations, "MAX_TREE_ENTRIES", 3)
    with pytest.raises(ToolError):
        await prepared(env, "organise", moves=[{"from": "a", "to": "x"}, {"from": "b", "to": "y"}])


async def test_cross_volume_refused(env, monkeypatch):
    from zoro.tools.workspace.mutations import io as mutation_io  # D127: the in-use module

    (env[0] / "a").write_bytes(b"A")
    original = mutation_io.object_fingerprint

    def other_volume(root, path, flag):
        result = original(root, path, flag)
        if path == "a":
            result["id"] = [root.identity[0] + 1, 0, 1]
        return result

    monkeypatch.setattr(mutation_io, "object_fingerprint", other_volume)
    with pytest.raises(ToolError, match="volume"):
        await prepared(env, "organise", moves=[{"from": "a", "to": "b"}])
    assert (env[0] / "a").read_bytes() == b"A"


@WINDOWS_ONLY(
    "test_workspace_posix.py::test_names_are_case_sensitive_and_never_alias, "
    "::test_long_root_is_supported"
)
async def test_short_alias_rejected_and_long_root_supported(env):
    import ctypes
    from ctypes import wintypes as w

    folder = env[0] / "long directory name"
    folder.mkdir()
    (folder / "a.txt").write_bytes(b"old")
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    api.GetShortPathNameW.argtypes = [w.LPCWSTR, w.LPWSTR, w.DWORD]
    buffer = ctypes.create_unicode_buffer(4096)
    assert api.GetShortPathNameW(str(folder), buffer, 4096)
    alias = Path(buffer.value).name
    if "~" in alias:
        with pytest.raises(ToolError):
            await edit(env, path=alias + "/a.txt")
    # The root, plus a short relative path, exceeds MAX_PATH without extending its grammar.
    deep = env[0]
    for _ in range(4):
        deep = deep / ("long" * 12)
    deep.mkdir(parents=True)
    (deep / "a.txt").write_bytes(b"old")
    async with await WorkspaceWriteCapability.open(deep) as writer:
        reg = ToolRegistry()
        service = WorkspaceMutations(writer, env[1])
        register_workspace_mutations(reg, service)
        await edit((deep, env[1], service, reg))
        assert (deep / "a.txt").read_bytes() == b"new"


async def test_journal_intent_reserve_includes_undo_before_write(env, monkeypatch):
    from zoro.tools.workspace import journal

    (env[0] / "a.txt").write_bytes(b"old" + b"x" * 1000)
    monkeypatch.setattr(journal, "MAX_OPERATION_BYTES", 1400)
    with pytest.raises(ToolError):
        await edit(env)
    assert (env[0] / "a.txt").read_bytes().startswith(b"old")


@WINDOWS_ONLY("test_workspace_posix.py::test_journal_symlink_parent_refused_before_creation")
async def test_journal_reparse_parent_refused_before_creation(env, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    alias = tmp_path / "alias"
    await asyncio.to_thread(
        subprocess.run,
        ["cmd", "/c", "mklink", "/J", str(alias), str(outside)],
        check=True,
        capture_output=True,
    )
    service = WorkspaceMutations(env[2].writer, alias / "undo")
    reg = ToolRegistry()
    register_workspace_mutations(reg, service)
    (env[0] / "a.txt").write_bytes(b"old")
    with pytest.raises(ToolError):
        await edit((env[0], None, service, reg))
    assert list(outside.iterdir()) == []


async def test_journal_hardlink_refused(env):
    (env[0] / "a.txt").write_bytes(b"old")
    await edit(env)
    journal = next(env[1].glob("*.jsonl"))
    os.link(journal, env[0] / "linked")
    with pytest.raises(ToolError):
        await prepared(env, "undo")
    assert (env[0] / "a.txt").read_bytes() == b"new"


@pytest.fixture(autouse=True)
def all_file_handles_released(monkeypatch):
    from zoro.tools.workspace import windows, windows_create

    active = set()
    opened, created, closed = windows.open_handle, windows_create._new_file, windows.Handle.close

    def track(function):
        def call(*args, **kw):
            handle = function(*args, **kw)
            active.add(handle.raw)
            return handle

        return call

    def close(handle):
        value = handle.value
        closed(handle)
        if value is not None:
            active.remove(value)

    monkeypatch.setattr(windows, "open_handle", track(opened))
    monkeypatch.setattr(windows_create, "_new_file", track(created))
    monkeypatch.setattr(windows.Handle, "close", close)
    yield
    assert not active


async def test_deleting_just_the_last_newline_has_a_visible_before_and_after(env):
    (env[0] / "a.txt").write_bytes(b"line\n")
    _, shown = await prepared(
        env, "edit", path="a.txt", replacements=[{"old": "line\n", "new": "line"}]
    )
    assert json.loads(dict(shown.fields)["Changes"]) == "+1 / -1"
    assert any("no final newline" in row for row in shown.details)
