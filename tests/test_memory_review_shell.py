"""Independent review of Phase 6 (shell side): project switching versus task admission, the
skill-save card, wipe through the window and revision paging through the bridge. Each test was
written red first against the reviewed build."""

import asyncio
import json
import os
import threading

import pytest_asyncio
from memory_fixtures import Step, make_state
from test_memory_shell import FINISH, Rig
from test_memory_shell_profile import Spy

from zoro.intelligence.generative.base import Generation
from zoro.memory import schema, skills


class Echo(Spy):
    """Finishes with the first remembered sentence it was shown, so the answer proves the scope."""

    async def generate(self, request):
        await super().generate(request)
        seen = [o for o in request.context["observations"] if o.get("tool") == "memory.recall"]
        text = seen[0]["data"]["items"][0]["text"] if seen else "no memory"
        return Generation(data={"kind": "finish", "result": text})


@pytest_asyncio.fixture
async def rig(tmp_path):
    r = await Rig(tmp_path, Spy()).start()
    yield r
    await r.stop()


def toast(r) -> str:
    return (r.h.view()["toast"] or {}).get("text", "")


# ------------------------------------------------------------------ 2. project switch race


async def test_a_task_submitted_while_the_project_switches_is_refused_not_run_in_either(tmp_path):
    r = await Rig(tmp_path, Echo()).start()
    latch, entered = threading.Event(), threading.Event()
    blocker = None
    try:
        a = await r.service.create_project("Project A")
        b = await r.service.create_project("Project B")
        await r.service.add_memory("A confidential marker", "fact", a["id"])
        await r.ask("project.switch", id=a["id"])

        def slow(conn):
            entered.set()
            latch.wait(3)

        blocker = asyncio.create_task(r.service._db.run(slow))  # The real DB queue.
        await r.h.until(entered.is_set)
        switch = asyncio.create_task(r.ask("project.switch", id=b["id"]))
        await r.h.until(lambda: r.service._db._waiting >= 1)
        r.h.core.submit("Summarize this project")
        assert not r.h.core.running
        assert "switch" in toast(r).lower()
        latch.set()
        await blocker
        assert (await switch)["ok"]
        assert r.h.session.model.contexts == []  # The model never saw A's memory ...
        assert (await r.service.list_runs(a["id"]))["runs"] == []
        assert (await r.service.list_runs(b["id"]))["runs"] == []  # ... and nothing was filed in B.
        await r.run("after the switch")  # Once the switch is over a task runs, in B only.
        assert "A confidential marker" not in json.dumps(r.h.session.model.contexts)
        assert len((await r.service.list_runs(b["id"]))["runs"]) == 1
    finally:
        latch.set()
        if blocker is not None:
            await blocker
        await r.stop()


async def test_a_task_keeps_the_project_it_started_in_whatever_the_panel_says_later(tmp_path):
    r = await Rig(tmp_path, Echo()).start()
    try:
        a = await r.service.create_project("Project A")
        b = await r.service.create_project("Project B")
        await r.service.add_memory("A confidential marker", "fact", a["id"])
        await r.ask("project.switch", id=a["id"])
        waiting, release = asyncio.Event(), asyncio.Event()
        original = r.service.recall

        async def delayed(*args, **kwargs):
            result = await original(*args, **kwargs)
            waiting.set()
            await release.wait()
            return result

        r.service.recall = delayed
        r.h.core.submit("summarize the marker")
        await asyncio.wait_for(waiting.wait(), 2)
        r.h.core.memory.scope = b["id"]  # Whatever else changes the panel's scope mid-task.
        release.set()
        await r.h.finished()
        assert len((await r.service.list_runs(a["id"]))["runs"]) == 1
        assert (await r.service.list_runs(b["id"]))["runs"] == []
    finally:
        await r.stop()


async def test_a_switch_is_refused_once_a_task_has_been_admitted(tmp_path):
    r = await Rig(tmp_path, Echo()).start()
    try:
        a = await r.service.create_project("Project A")
        waiting, release = asyncio.Event(), asyncio.Event()
        original = r.service.recall

        async def delayed(*args, **kwargs):
            waiting.set()
            await release.wait()
            return await original(*args, **kwargs)

        r.service.recall = delayed
        r.h.core.submit("a task")
        await asyncio.wait_for(waiting.wait(), 2)
        refused = await r.ask("project.switch", id=a["id"])
        assert refused["ok"] is False and "between tasks" in refused["error"]
        release.set()
        await r.h.finished()
    finally:
        await r.stop()


async def test_a_correction_after_a_switch_is_not_filed_in_the_new_project(tmp_path):
    r = await Rig(tmp_path, Spy()).start()
    try:
        a = await r.service.create_project("Project A")
        b = await r.service.create_project("Project B")
        await r.ask("project.switch", id=a["id"])
        await r.run("file the invoices")
        await r.ask("project.switch", id=b["id"])
        refused = await r.ask("correct", text="No, put invoices in Finance.")
        assert refused["ok"] is False
        assert (await r.service.list_memories(b["id"]))["memories"] == []
        assert (await r.service.list_memories(a["id"]))["memories"] == []
    finally:
        await r.stop()


async def test_a_cancelled_switch_leaves_the_panel_and_the_store_agreeing(tmp_path):
    r = await Rig(tmp_path, Spy()).start()
    try:
        b = await r.service.create_project("Project B")
        original = r.service.set_active_project

        async def late(target):
            await original(target)
            await asyncio.sleep(5)

        r.service.set_active_project = late
        switching = asyncio.create_task(r.ask("project.switch", id=b["id"]))
        await asyncio.sleep(0.1)
        switching.cancel()
        await asyncio.gather(switching, return_exceptions=True)
        r.service.set_active_project = original
        await r.h.until(lambda: not r.h.core.memory.switching)
        assert r.h.core.memory.scope == await r.service.active_project()
    finally:
        await r.stop()


# ------------------------------------------------------------------ 7. the skill-save card


def a_draft(count=10, pad=100):
    source = make_state(
        "Read the long procedure",
        [
            Step("workspace.read", {"path": f"folder{i}/" + "x" * pad + ".txt"}, data={"text": "x"})
            for i in range(count)
        ],
    )
    return skills.draft_from_run(source)


async def test_the_card_lists_every_step_that_will_be_saved(rig):
    draft = a_draft()
    rig.h.core.memory._offer = draft
    await rig.ask("skill.propose")
    shown = json.loads(dict(rig.decision()["facts"])["Steps"])
    assert shown == "\n".join(draft.summary) and not shown.endswith("…")
    assert all(line in shown for line in draft.summary)
    await rig.decided(True)
    saved = (await rig.service.list_skills())["skills"][0]
    stored = (await rig.service.get_skill(saved["id"]))["plan"]["steps"]
    assert [s["line"] for s in stored] == list(draft.summary)


async def test_a_plan_too_long_to_show_in_full_is_refused_not_shown_cut_short(rig):
    draft = a_draft(count=30, pad=300)
    assert len("\n".join(draft.summary)) > 0
    rig.h.core.memory._offer = draft
    answer = await rig.ask("skill.propose")
    assert answer["ok"] is False and "in full" in answer["error"]
    assert (await rig.service.list_skills())["skills"] == []


async def test_a_name_collision_is_refused_and_nothing_is_saved_under_another_name(rig):
    draft = a_draft(count=2, pad=5)
    await rig.service.save_skill(draft, draft.name, "")
    rig.h.core.memory._offer = draft
    answer = await rig.ask("skill.propose")
    assert answer["ok"] is False and "already" in answer["error"]
    assert [s["name"] for s in (await rig.service.list_skills())["skills"]] == [draft.name]


async def test_a_name_taken_after_the_card_was_shown_saves_nothing_and_says_so(rig):
    draft = a_draft(count=2, pad=5)
    rig.h.core.memory._offer = draft
    await rig.ask("skill.propose")
    await rig.service.save_skill(draft, draft.name, "")  # Taken between the card and the click.
    await rig.decided(True)
    assert [s["name"] for s in (await rig.service.list_skills())["skills"]] == [draft.name]
    assert "already" in toast(rig) and "Saved" not in toast(rig)


# ------------------------------------------------------------------ 1. wipe through the window


def plant_run(root, text="zqshellold"):
    folder = root / os.urandom(16).hex()
    folder.mkdir(parents=True)
    (folder / "state.json").write_text(json.dumps({"goal": text, "page": text}), encoding="utf-8")
    return folder


async def test_wiping_through_the_window_also_deletes_old_and_current_run_folders(rig):
    old = plant_run(rig.tmp)  # No row: pruned or deleted long ago.
    await rig.run("zqshellcurrent goal")
    current = [p for p in rig.tmp.iterdir() if p.name != "m" and p != old and p.is_dir()]
    assert len(current) == 1
    await rig.ask("data.wipe")
    await rig.decided(True)
    assert not old.exists() and not current[0].exists()
    assert "Everything I kept has been deleted" in toast(rig)


async def test_a_wipe_that_cannot_delete_everything_does_not_claim_it_did(rig):
    folder = plant_run(rig.tmp)
    (folder / "owner-file.txt").write_text("not zoro's", encoding="utf-8")
    await rig.ask("data.wipe")
    await rig.decided(True)
    text = toast(rig)
    assert "Everything I kept has been deleted" not in text
    assert "could not" in text.lower() or "couldn't" in text.lower()
    assert (folder / "owner-file.txt").exists()
    assert (await rig.service.counts())["runs"] == 0  # The database part did happen.


async def test_a_delete_whose_wal_could_not_be_cleared_is_not_reported_as_deleted(rig):
    await rig.run("zqwalshell goal")
    run_id = (await rig.ask("runs.list"))["data"]["runs"][0]["id"]
    import sqlite3

    reader = sqlite3.connect(rig.service.path)
    reader.execute("BEGIN")
    reader.execute("SELECT COUNT(*) FROM runs").fetchone()
    await rig.service.add_memory("zqmove on", "fact")
    try:
        await rig.ask("runs.delete", id=run_id)
        await rig.decided(True)
        assert "Deleted that run" not in toast(rig) and "recovery log" in toast(rig)
    finally:
        reader.rollback()
        reader.close()


# ------------------------------------------------------------------ 8. revisions through the bridge


async def test_the_viewer_request_pages_earlier_wordings_and_is_bounded(rig):
    made = (await rig.ask("mem.add", content="v0", kind="fact"))["data"]
    for i in range(schema.MAX_REVISIONS):
        assert (await rig.ask("mem.edit", id=made["id"], content=f"v{i + 1}"))["ok"]
    refused = await rig.ask("mem.edit", id=made["id"], content="too many")
    assert refused["ok"] is False and str(schema.MAX_REVISIONS) in refused["error"]
    first = (await rig.ask("mem.get", id=made["id"]))["data"]
    second = (await rig.ask("mem.get", id=made["id"], rev_offset=schema.REVISION_PAGE))["data"]
    assert len(first["revisions"]) == schema.REVISION_PAGE and first["revisions_more"]
    assert second["revisions"][0]["revision"] == schema.REVISION_PAGE + 1
    assert not second["revisions_more"]
    bad = await rig.ask("mem.get", id=made["id"], rev_offset=-1)
    assert bad["ok"] is False


def test_finish_is_still_the_scripted_default():
    assert FINISH["kind"] == "finish"
