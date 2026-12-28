"""Phase 7.2: the action journal. A write is never run unless its intent is already on disk, and a
state that cannot be known (an effect that may or may not have happened) is never guessed (D100)."""

import json
import os

import pytest
from autonomy_fakes import Approvals, ScriptedBrain, World, create, finish, record_lines
from replay_fakes import CART, FakeBrowser

from zoro.agent.runtime import AgentRuntime
from zoro.agent.state import AgentState
from zoro.autonomy import journal as journal_module
from zoro.autonomy.journal import (
    MAX_FILES,
    ActionJournal,
    JournalCorrupt,
    JournaledRegistry,
    fold,
)
from zoro.evals.scripted import Click, Go, ScriptedAgent, Type
from zoro.tools.browser.tools import register_browser_tools
from zoro.tools.registry import ToolRegistry


async def journaled(
    tmp_path, world, brain, approval=None, goal="make files", hook=None, inner=None
):
    store = ActionJournal(tmp_path / "actions", hook=hook)
    state = AgentState(goal=goal)
    run = await store.open_run(state)
    registry = JournaledRegistry(inner or world.registry(), run, state)
    await AgentRuntime(brain, registry, approval=approval).run(state)
    return store, run, state


def only_file(tmp_path):
    files = sorted((tmp_path / "actions").glob("*.jsonl"))
    assert len(files) == 1, files
    return files[0]


async def test_a_run_that_writes_nothing_leaves_no_file(tmp_path):
    world = World()
    store, run, state = await journaled(tmp_path, world, ScriptedBrain(finish()))
    await run.end(state.status)
    assert not (tmp_path / "actions").exists() or list((tmp_path / "actions").iterdir()) == []
    await store.close()


async def test_a_write_is_recorded_in_order_and_the_file_goes_when_the_run_ends(tmp_path):
    world = World()
    brain = ScriptedBrain(create("a.txt", "hi"), finish())
    store, run, state = await journaled(tmp_path, world, brain, Approvals())
    records = record_lines(only_file(tmp_path))
    assert [r["e"] for r in records] == ["begin", "prepared", "intent", "done"]
    assert records[0]["run"] == state.task_id and records[0]["goal"] == "make files"
    prepared = records[1]
    assert prepared["tool"] == "workspace.create" and prepared["resumable"] is True
    assert prepared["args"] == {"path": "a.txt", "content": "hi"}
    assert prepared["a"] == prepared["c"] == records[2]["c"] == records[3]["c"]
    await run.end(state.status)
    assert list((tmp_path / "actions").glob("*.jsonl")) == []
    await store.close()


async def test_the_intent_is_on_disk_before_the_effect_happens(tmp_path):
    world = World()
    seen = []
    original = world.create_tool

    store = ActionJournal(tmp_path / "actions")
    state = AgentState(goal="g")
    run = await store.open_run(state)
    inner = ToolRegistry()
    real = original()

    async def handler(args):
        path = next((tmp_path / "actions").glob("*.jsonl"))
        seen.append([r["e"] for r in record_lines(path)])
        return await real.handler(args)

    from dataclasses import replace

    inner.register(replace(real, handler=handler))
    await AgentRuntime(
        ScriptedBrain(create("a.txt"), finish()),
        JournaledRegistry(inner, run, state),
        approval=Approvals(),
    ).run(state)
    assert seen == [["begin", "prepared", "intent"]]
    await store.close()


async def test_if_the_intent_cannot_be_saved_the_write_does_not_run(tmp_path, monkeypatch):
    world = World()

    def broken(fd):
        raise OSError("disk full")

    monkeypatch.setattr(journal_module.os, "fsync", broken)
    store, run, state = await journaled(
        tmp_path, world, ScriptedBrain(create("a.txt"), finish()), Approvals()
    )
    assert world.effects == []
    errors = [o.error.code for o in state.observations if o.error]
    assert errors == ["journal_unavailable"]
    await store.close()


async def test_a_full_journal_folder_stops_new_writes_before_they_run(tmp_path):
    directory = tmp_path / "actions"
    directory.mkdir()
    for index in range(MAX_FILES):
        (directory / f"{index:032x}.jsonl").write_text("", encoding="utf-8")
    world = World()
    store, run, state = await journaled(
        tmp_path, world, ScriptedBrain(create("a.txt"), finish()), Approvals()
    )
    assert world.effects == []
    assert [o.error.code for o in state.observations if o.error] == ["journal_unavailable"]
    await store.close()


async def test_secrets_are_never_kept_and_make_the_step_unredoable(tmp_path):
    world = World()
    secret = "password is hunter2abc"
    brain = ScriptedBrain(create("a.txt", f"my {secret}"), finish())
    store, run, state = await journaled(
        tmp_path, world, brain, Approvals(), goal=f"save a note, my {secret}"
    )
    path = only_file(tmp_path)
    assert b"hunter2abc" not in path.read_bytes()
    prepared = [r for r in record_lines(path) if r["e"] == "prepared"][0]
    assert prepared["args"] is None and prepared["resumable"] is False
    assert "password" in prepared["why"] or "keep" in prepared["why"]
    assert record_lines(path)[0]["goal"].count("[redacted]") == 1
    await store.close()


async def test_typed_text_is_never_kept(tmp_path):
    browser = FakeBrowser()
    inner = ToolRegistry()
    register_browser_tools(inner, browser)
    agent = ScriptedAgent([Go(CART), Type("Gift note", "TYPED-SENTINEL"), Click("Send order")])
    store, run, state = await journaled(
        tmp_path, World(), agent, Approvals(), goal="order", inner=inner
    )
    path = only_file(tmp_path)
    assert b"TYPED-SENTINEL" not in path.read_bytes()
    prepared = [r for r in record_lines(path) if r["e"] == "prepared"]
    typed = [r for r in prepared if r["tool"] == "browser.type"][0]
    assert typed["resumable"] is False and typed["args"] is None
    click = [r for r in prepared if r["tool"] == "browser.click"][0]
    assert click["resumable"] is True and click["target"] == {
        "role": "button",
        "name": "Send order",
    }
    assert click["args"] == {} and "element_id" not in json.dumps(click)  # an ID is not a target
    assert click["page"] == "https://shop.example.com/cart"
    await store.close()


async def test_a_denied_card_is_a_pending_step_and_a_cancelled_effect_is_uncertain(tmp_path):
    world = World()
    store, run, state = await journaled(
        tmp_path, world, ScriptedBrain(create("a.txt"), finish()), Approvals(False)
    )
    view = await store.load(state.task_id)
    assert [(a.tool, a.state) for a in view.actions] == [("workspace.create", "pending")]
    await store.close()


# ------------------------------------------------------------------ the fold, record by record


def begin(run="a" * 32):
    return {"e": "begin", "run": run, "goal": "g", "project": None, "origin": "task", "v": 1}


def prepared(a="a1", c=None, tool="workspace.create", resumable=True):
    return {
        "e": "prepared",
        "a": a,
        "c": c or a,
        "tool": tool,
        "risk": "local_write",
        "args": {"path": "p", "content": "c"} if resumable else None,
        "resumable": resumable,
        "why": None if resumable else "no",
        "target": None,
        "page": None,
        "summary": "{}",
    }


@pytest.mark.parametrize(
    "events,state",
    [
        ([prepared()], "pending"),
        ([prepared(), {"e": "intent", "a": "a1", "c": "a1"}], "uncertain"),
        (
            [
                prepared(),
                {"e": "intent", "a": "a1", "c": "a1"},
                {"e": "done", "a": "a1", "c": "a1"},
            ],
            "done",
        ),
        (
            [
                prepared(),
                {"e": "intent", "a": "a1", "c": "a1"},
                {"e": "failed", "a": "a1", "c": "a1", "code": "x"},
            ],
            "uncertain",
        ),
        (
            [
                prepared(),
                {"e": "intent", "a": "a1", "c": "a1"},
                {"e": "cancelled", "a": "a1", "c": "a1"},
            ],
            "uncertain",
        ),
        (
            [
                prepared(),
                {"e": "intent", "a": "a1", "c": "a1"},
                {"e": "resolved", "a": "a1", "choice": "done"},
            ],
            "done",
        ),
        (
            [
                prepared(),
                {"e": "intent", "a": "a1", "c": "a1"},
                {"e": "resolved", "a": "a1", "choice": "not_done"},
            ],
            "pending",
        ),
        ([prepared(), {"e": "dropped", "a": "a1"}], "dropped"),
        (
            [
                prepared(),
                {"e": "intent", "a": "a1", "c": "a1"},
                {"e": "resolved", "a": "a1", "choice": "not_done"},
                prepared("a1", "c2"),
            ],
            "pending",
        ),
        (
            [
                prepared(),
                {"e": "intent", "a": "a1", "c": "a1"},
                {"e": "resolved", "a": "a1", "choice": "not_done"},
                prepared("a1", "c2"),
                {"e": "intent", "a": "a1", "c": "c2"},
            ],
            "uncertain",
        ),
    ],
)
def test_every_record_sequence_has_exactly_one_meaning(events, state):
    view = fold([begin(), *events])
    assert view.actions[0].state == state


def test_done_is_never_reopened_by_a_later_prepare_alone():
    view = fold(
        [
            begin(),
            prepared(),
            {"e": "intent", "a": "a1", "c": "a1"},
            {"e": "done", "a": "a1", "c": "a1"},
            prepared("a1", "c2"),
        ]
    )
    assert view.actions[0].state == "done"  # only the person's "it did not happen" reopens


@pytest.mark.parametrize(
    "records",
    [
        [],
        [prepared()],  # does not start with begin
        [begin(), {"e": "intent", "a": "nobody", "c": "x"}],
        [begin(), {"e": "mystery"}],
        [begin(), {"e": "done", "a": "a1", "c": "a1"}],
        [begin(), begin()],
        [begin(), {"e": "resolved", "a": "a1", "choice": "maybe"}],
    ],
)
def test_a_record_stream_that_makes_no_sense_is_refused_not_guessed(records):
    with pytest.raises(JournalCorrupt):
        fold(records)


# ------------------------------------------------------------------ torn tails and damage


def write_lines(path, records, tail=b""):
    path.parent.mkdir(parents=True, exist_ok=True)
    body = "".join(json.dumps(r) + "\n" for r in records).encode() + tail
    path.write_bytes(body)


async def test_a_torn_last_line_is_ignored_because_its_step_never_started(tmp_path):
    run_id = "a" * 32
    path = tmp_path / "actions" / f"{run_id}.jsonl"
    write_lines(path, [begin(run_id), prepared()], tail=b'{"e":"intent","a":"a1","c":"a')
    store = ActionJournal(tmp_path / "actions")
    view = await store.load(run_id)
    assert view.actions[0].state == "pending" and view.damaged is None
    await store.close()


async def test_a_torn_done_leaves_the_step_uncertain(tmp_path):
    run_id = "b" * 32
    path = tmp_path / "actions" / f"{run_id}.jsonl"
    write_lines(
        path,
        [begin(run_id), prepared(), {"e": "intent", "a": "a1", "c": "a1"}],
        tail=b'{"e":"done","a":"a1"',
    )
    store = ActionJournal(tmp_path / "actions")
    assert (await store.load(run_id)).actions[0].state == "uncertain"
    await store.close()


async def test_damage_in_the_middle_is_reported_and_never_repaired(tmp_path):
    run_id = "c" * 32
    path = tmp_path / "actions" / f"{run_id}.jsonl"
    good = json.dumps(begin(run_id)) + "\n" + "{not json}\n" + json.dumps(prepared()) + "\n"
    path.parent.mkdir(parents=True)
    path.write_bytes(good.encode())
    store = ActionJournal(tmp_path / "actions")
    with pytest.raises(JournalCorrupt):
        await store.load(run_id)
    rows = await store.list_unfinished()
    assert [r.run_id for r in rows] == [run_id] and rows[0].damaged
    assert path.read_bytes() == good.encode()  # untouched
    await store.close()


async def test_an_oversized_file_is_damage_not_a_memory_problem(tmp_path):
    run_id = "d" * 32
    path = tmp_path / "actions" / f"{run_id}.jsonl"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"x" * (journal_module.MAX_BYTES + 10))
    store = ActionJournal(tmp_path / "actions")
    rows = await store.list_unfinished()
    assert rows[0].damaged
    await store.close()


async def test_a_foreign_file_name_is_ignored_and_never_followed(tmp_path):
    directory = tmp_path / "actions"
    directory.mkdir()
    (directory / "notes.txt").write_text("x", encoding="utf-8")
    (directory / "..evil.jsonl").write_text("x", encoding="utf-8")
    store = ActionJournal(directory)
    assert await store.list_unfinished() == []
    await store.close()


# ------------------------------------------------------------------ listing, resolving, discarding


async def test_only_unfinished_runs_are_listed_and_a_finished_one_is_removed(tmp_path):
    world = World()
    store, run, state = await journaled(
        tmp_path, world, ScriptedBrain(create("a.txt"), finish()), Approvals()
    )
    assert [v.run_id for v in await store.list_unfinished()] == [state.task_id]  # no end yet
    await run.end(state.status)
    assert await store.list_unfinished() == []
    await store.close()


async def test_resolve_discard_and_drop_change_only_the_named_step(tmp_path):
    run_id = "e" * 32
    path = tmp_path / "actions" / f"{run_id}.jsonl"
    write_lines(
        path, [begin(run_id), prepared("a1"), {"e": "intent", "a": "a1", "c": "a1"}, prepared("a2")]
    )
    store = ActionJournal(tmp_path / "actions")
    view = await store.load(run_id)
    assert [a.state for a in view.actions] == ["uncertain", "pending"]
    await store.resolve(run_id, "a1", "done")
    await store.drop(run_id, "a2")
    view = await store.load(run_id)
    assert [a.state for a in view.actions] == ["done", "dropped"] and not view.attention
    with pytest.raises(JournalCorrupt):
        await store.resolve(run_id, "nobody", "done")
    await store.discard(run_id)
    assert not path.exists()
    await store.close()


async def test_resolve_refuses_a_step_that_is_not_uncertain(tmp_path):
    run_id = "f" * 32
    path = tmp_path / "actions" / f"{run_id}.jsonl"
    write_lines(path, [begin(run_id), prepared("a1")])
    store = ActionJournal(tmp_path / "actions")
    with pytest.raises(journal_module.JournalRefused):
        await store.resolve(run_id, "a1", "done")
    await store.close()


async def test_a_bad_run_id_never_becomes_a_path(tmp_path):
    store = ActionJournal(tmp_path / "actions")
    for bad in ("../x", "a" * 31, "A" * 32, "a" * 32 + "/..", ""):
        with pytest.raises(journal_module.JournalRefused):
            await store.load(bad)
        with pytest.raises(journal_module.JournalRefused):
            await store.discard(bad)
    await store.close()


async def test_the_status_of_a_run_names_what_the_person_must_do(tmp_path):
    run_id = "1" * 32
    path = tmp_path / "actions" / f"{run_id}.jsonl"
    store = ActionJournal(tmp_path / "actions")
    write_lines(path, [begin(run_id), prepared("a1"), {"e": "intent", "a": "a1", "c": "a1"}])
    assert (await store.load(run_id)).status == "needs_decision"
    write_lines(path, [begin(run_id), prepared("a1")])
    assert (await store.load(run_id)).status == "ready"
    write_lines(path, [begin(run_id), prepared("a1", resumable=False)])
    assert (await store.load(run_id)).status == "cannot_redo"
    write_lines(
        path,
        [
            begin(run_id),
            prepared("a1"),
            {"e": "intent", "a": "a1", "c": "a1"},
            {"e": "done", "a": "a1", "c": "a1"},
        ],
    )
    assert (await store.load(run_id)).status == "nothing_left"
    await store.close()


async def test_the_worker_is_released_on_close_and_a_closed_journal_refuses(tmp_path):
    store = ActionJournal(tmp_path / "actions")
    await store.list_unfinished()
    await store.close()
    assert store.closed and not store.worker_alive
    with pytest.raises(journal_module.JournalRefused):
        await store.list_unfinished()


async def test_the_journal_does_not_use_the_event_loop_thread_for_disk_work(tmp_path):
    import threading

    names = []
    original = journal_module.os.fsync

    def spy(fd):
        names.append(threading.current_thread().name)
        return original(fd)

    journal_module.os.fsync = spy
    try:
        store, run, state = await journaled(
            tmp_path, World(), ScriptedBrain(create("a.txt"), finish()), Approvals()
        )
    finally:
        journal_module.os.fsync = original
    assert names and all(n != threading.main_thread().name and "journal" in n for n in names)
    await store.close()


def test_file_names_are_lowercase_hex_only(tmp_path):
    assert journal_module.RUN_ID.fullmatch("a" * 32)
    assert not journal_module.RUN_ID.fullmatch("g" * 32)
    assert os.sep not in journal_module.RUN_ID.pattern


async def test_a_file_that_has_an_end_record_is_not_listed_and_is_cleaned_up(tmp_path):
    run_id = "2" * 32
    path = tmp_path / "actions" / f"{run_id}.jsonl"
    write_lines(path, [begin(run_id), prepared("a1"), {"e": "end", "status": "completed"}])
    store = ActionJournal(tmp_path / "actions")
    assert await store.list_unfinished() == []
    assert not path.exists()
    await store.close()


async def test_a_torn_tail_is_cut_before_anything_new_is_added(tmp_path):
    run_id = "3" * 32
    path = tmp_path / "actions" / f"{run_id}.jsonl"
    write_lines(path, [begin(run_id), prepared("a1")], tail=b'{"e":"intent","a":"a1"')
    store = ActionJournal(tmp_path / "actions")
    await store.drop(run_id, "a1")
    records = record_lines(path)  # every line parses: nothing broken sits in the middle
    assert [r["e"] for r in records] == ["begin", "prepared", "dropped"]
    await store.close()
