"""Phase 6.5 in the shell: the active project scopes everything, and a project grants no access."""

import asyncio
import json

import pytest_asyncio
from test_memory_shell import Rig
from test_memory_shell_profile import Spy


@pytest_asyncio.fixture
async def rig(tmp_path):
    r = await Rig(tmp_path, Spy()).start()
    yield r
    await r.stop()


def spy(r):
    return r.h.session.model


async def projects(rig):
    a = (await rig.ask("project.create", name="Pramaan", description="the audit"))["data"]
    b = (await rig.ask("project.create", name="Atlas", description="the migration"))["data"]
    return a, b


async def facts_in(rig, project, *texts):
    for text in texts:
        await rig.service.add_memory(text, "fact", project["id"])


# ------------------------------------------------------------------ create, switch, inspect


async def test_creating_listing_inspecting_and_editing_projects_through_the_viewer(rig):
    a, b = await projects(rig)
    listed = await rig.ask("project.list")
    assert [p["name"] for p in listed["data"]["projects"]] == ["Atlas", "Pramaan"]
    assert listed["data"]["active"] is None
    got = await rig.ask("project.get", id=a["id"])
    assert got["data"]["description"] == "the audit" and got["data"]["counts"]["folders"] == 0
    edited = await rig.ask("project.edit", id=a["id"], name="Pramaan audit", description="renamed")
    assert edited["data"]["name"] == "Pramaan audit"
    dup = await rig.ask("project.create", name="atlas", description="")
    assert dup["ok"] is False and "already" in dup["error"]
    assert b


async def test_switching_changes_what_every_view_shows_and_is_remembered(rig):
    a, b = await projects(rig)
    await facts_in(rig, a, "The Pramaan deadline is Friday")
    await facts_in(rig, b, "The Atlas deadline is Monday")
    assert (await rig.ask("mem.list"))["data"]["memories"] == []  # no project: none of theirs
    assert (await rig.ask("project.switch", id=a["id"]))["ok"]
    assert rig.h.view()["memory"]["project"]["name"] == "Pramaan"
    assert [m["content"] for m in (await rig.ask("mem.list"))["data"]["memories"]] == [
        "The Pramaan deadline is Friday"
    ]
    assert [r["text"] for r in rig.h.view()["memory"]["remembered"]] == [
        "The Pramaan deadline is Friday"
    ]
    await rig.ask("project.switch", id=b["id"])
    assert [m["content"] for m in (await rig.ask("mem.list"))["data"]["memories"]] == [
        "The Atlas deadline is Monday"
    ]
    assert [r["text"] for r in rig.h.view()["memory"]["remembered"]] == [
        "The Atlas deadline is Monday"
    ]
    assert await rig.service.active_project() == b["id"]
    await rig.ask("project.switch", id=None)
    assert rig.h.view()["memory"]["project"] is None


async def test_a_task_gets_only_the_active_projects_memory_and_is_recorded_under_it(rig):
    a, b = await projects(rig)
    await facts_in(rig, a, "The Pramaan deadline is Friday")
    await facts_in(rig, b, "The Atlas deadline is Monday")
    await rig.service.add_memory("I like short answers", "preference")
    await rig.ask("project.switch", id=a["id"])
    await rig.run("what is the deadline")
    sent = json.dumps(spy(rig).contexts[0])
    assert "Pramaan deadline" in sent and "I like short answers" in sent and "Atlas" not in sent
    assert [r["goal"] for r in (await rig.service.list_runs(a["id"]))["runs"]] == [
        "what is the deadline"
    ]
    assert (await rig.service.list_runs(b["id"]))["runs"] == []
    await rig.ask("project.switch", id=b["id"])
    await rig.run("what is the deadline")
    sent = json.dumps(spy(rig).contexts[1])
    assert "Atlas deadline" in sent and "Pramaan" not in sent
    assert (await rig.ask("runs.list"))["data"]["runs"][0]["goal"] == "what is the deadline"
    assert len((await rig.service.list_runs(a["id"]))["runs"]) == 1


async def test_switching_is_refused_while_a_task_runs(rig):
    from test_runtime import action

    a, _ = await projects(rig)
    rig.h.session.model = __import__("test_runtime").ScriptedModel(action("write", text="x"))
    rig.h.core.submit("go")
    card = await rig.h.pending()
    refused = await rig.ask("project.switch", id=a["id"])
    assert refused["ok"] is False and "between tasks" in refused["error"]
    rig.h.core.deny(card["call_id"])
    await rig.h.finished()
    assert (await rig.ask("project.switch", id=a["id"]))["ok"]


async def test_the_switch_to_an_unknown_project_is_refused_and_scope_is_unchanged(rig):
    a, _ = await projects(rig)
    await rig.ask("project.switch", id=a["id"])
    refused = await rig.ask("project.switch", id="f" * 32)
    assert refused["ok"] is False
    assert rig.h.view()["memory"]["project"]["name"] == "Pramaan"


async def test_the_active_project_comes_back_after_a_restart(tmp_path):
    r = await Rig(tmp_path, Spy()).start()
    a, _ = await projects(r)
    await r.ask("project.switch", id=a["id"])
    await r.stop()
    again = await Rig(tmp_path, Spy()).start()
    assert again.h.view()["memory"]["project"]["name"] == "Pramaan"
    await again.stop()


# ------------------------------------------------------------------ folders are not access


async def test_attaching_a_folder_records_a_note_and_grants_nothing(rig, tmp_path):
    a, _ = await projects(rig)
    loop = asyncio.get_running_loop()
    folder = tmp_path / "work" / "pramaan"
    folder.mkdir(parents=True)

    def picker(done):
        loop.call_soon_threadsafe(done, str(folder))
        return True

    rig.h.core.folder_picker = picker
    tools_before = sorted(spec.name for spec in rig.h.session.registry.specs())
    answer = await rig.ask("project.folder.add", id=a["id"])
    assert answer["ok"]
    async with asyncio.timeout(2):
        while not (await rig.service.get_project(a["id"]))["folders"]:  # noqa: ASYNC110
            await asyncio.sleep(0.01)  # The test waits on a database row.
    await rig.h.until(lambda: not rig.h.core._workers)
    got = (await rig.ask("project.get", id=a["id"]))["data"]
    assert [f["path"] for f in got["folders"]] == [str(folder)]
    assert got["folders"][0]["access"] == "reference only"
    assert rig.h.view()["grant"] is None and rig.h.session.reader is None
    assert sorted(spec.name for spec in rig.h.session.registry.specs()) == tools_before
    assert "not access" in rig.h.view()["toast"]["text"]


async def test_cancelling_the_folder_dialog_attaches_nothing(rig):
    a, _ = await projects(rig)
    loop = asyncio.get_running_loop()
    rig.h.core.folder_picker = lambda done: loop.call_soon_threadsafe(done, None) or True
    await rig.ask("project.folder.add", id=a["id"])
    await asyncio.sleep(0.05)
    assert (await rig.ask("project.get", id=a["id"]))["data"]["folders"] == []


async def test_removing_a_folder_note_changes_no_access(rig, tmp_path):
    a, _ = await projects(rig)
    ref = await rig.service.add_project_folder(a["id"], str(tmp_path))
    assert (await rig.ask("project.folder.remove", id=a["id"], folder_id=ref["id"]))["ok"]
    assert (await rig.ask("project.get", id=a["id"]))["data"]["folders"] == []


# ------------------------------------------------------------------ deleting a project


async def test_deleting_a_project_asks_first_with_exact_counts_and_resets_the_scope(rig):
    a, b = await projects(rig)
    await facts_in(rig, a, "Pramaan fact one", "Pramaan fact two")
    await facts_in(rig, b, "Atlas fact")
    await rig.ask("project.switch", id=a["id"])
    assert await rig.ask("project.delete", id=a["id"]) == {"ok": True, "decision": True}
    card = rig.decision()
    assert card["kind"] == "project.delete" and "memories: 2" in card["line"]
    assert dict(card["facts"])["Project"] == '"Pramaan"'
    assert "belong to no project are untouched" in dict(card["facts"])["What happens"]
    assert (await rig.service.get_project(a["id"])) is not None
    await rig.decided(True)
    assert (await rig.service.get_project(a["id"])) is None
    assert rig.h.view()["memory"]["project"] is None  # the deleted project is no longer active
    assert (await rig.service.counts())["memories"] == 1
    assert (await rig.ask("project.get", id=a["id"]))["ok"] is False


async def test_not_now_keeps_the_project_and_what_it_holds(rig):
    a, _ = await projects(rig)
    await facts_in(rig, a, "Pramaan fact")
    await rig.ask("project.delete", id=a["id"])
    await rig.decided(False)
    assert (await rig.service.get_project(a["id"]))["counts"]["memories"] == 1


# ------------------------------------------------------------------ "status of <project>"


async def test_status_of_a_project_answers_from_that_projects_scope_without_the_model(rig):
    a, b = await projects(rig)
    await facts_in(rig, a, "The Pramaan deadline is Friday")
    await facts_in(rig, b, "The Atlas deadline is Monday")
    await rig.service.add_memory("I like short answers", "preference")
    rig.h.core.submit("status of Pramaan")
    await rig.h.finished()
    result = rig.h.view()["result"]
    assert result["status"] == "completed"
    assert "Pramaan deadline is Friday" in result["answer"]
    for leak in ("Atlas", "short answers"):
        assert leak not in result["answer"]
    assert "from that project only" in result["line"].lower() or "pramaan" in result["line"].lower()
    assert spy(rig).contexts == []  # no model call


async def test_status_of_is_case_insensitive_and_follows_the_name_not_the_active_project(rig):
    a, b = await projects(rig)
    await facts_in(rig, a, "Pramaan fact zqone")
    await facts_in(rig, b, "Atlas fact zqtwo")
    await rig.ask("project.switch", id=b["id"])  # Atlas is active ...
    rig.h.core.submit("  Status of PRAMAAN?  ")
    await rig.h.finished()
    answer = rig.h.view()["result"]["answer"]
    assert "zqone" in answer and "zqtwo" not in answer  # ... but the answer is Pramaan's


async def test_status_of_something_that_is_not_a_project_goes_to_the_model_as_usual(rig):
    await projects(rig)
    rig.h.core.submit("status of the weather")
    await rig.h.finished()
    assert len(spy(rig).contexts) == 1


async def test_status_of_a_deleted_or_renamed_project_is_not_answered_locally(rig):
    a, _ = await projects(rig)
    await rig.service.edit_project(a["id"], name="Renamed")
    await rig.h.core.memory.refresh()
    rig.h.core.submit("status of Pramaan")
    await rig.h.finished()
    assert len(spy(rig).contexts) == 1  # the old name no longer names a project


# ------------------------------------------------------------------ wipe


async def test_the_wipe_card_counts_projects_and_clears_the_scope(rig):
    a, _ = await projects(rig)
    await rig.ask("project.switch", id=a["id"])
    await rig.ask("data.wipe")
    assert "projects: 2" in rig.decision()["line"]
    await rig.decided(True)
    assert rig.h.view()["memory"]["project"] is None
    assert (await rig.ask("project.list"))["data"]["projects"] == []


async def test_the_status_check_cannot_be_made_slow_by_a_hostile_command(rig):
    """It runs on the event loop for every command, so its cost must not depend on the input."""
    import time

    a, _ = await projects(rig)
    panel = rig.h.core.memory
    hostile = [
        "status of x" + " " * 1900 + "y",
        "status of x" + "!" * 1900 + "y",
        "status of " + "a" * 60 + " " * 1800 + "?x",
        "status of " + " ".join(["a"] * 900),
        "status" + " " * 1990 + "of x",
    ]
    for text in hostile:
        started = time.perf_counter()
        assert panel.status_target(text) is None
        assert time.perf_counter() - started < 0.05, text[:30]
    assert panel.status_target("status   of   PRAMAAN ?")[0] == a["id"]
    assert panel.status_target("status of Pramaan!!!")[0] == a["id"]
    assert panel.status_target("status of Pramaan, please") is None
