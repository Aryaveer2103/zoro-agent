"""Phase 6.1: the shell's memory panel: viewer requests and the decision cards behind deletion."""

import pytest_asyncio
from test_runtime import ScriptedModel
from test_shell_core import Harness

from zoro.intelligence.generative.base import Generation
from zoro.memory.service import MemoryService
from zoro.persona.settings import Companion

FINISH = {"kind": "finish", "result": "all done"}


class Finisher:
    """A model that finishes every task at once, as many tasks as the test starts."""

    async def generate(self, request):
        return Generation(data=FINISH)


class Rig:
    """A shell core with a real store; helpers to run a goal and read the published view."""

    def __init__(self, tmp_path, model=None, **harness):
        self.h = Harness(tmp_path, model or Finisher(), **harness)
        self.service = None
        self.tmp = tmp_path

    async def start(self, service=True, language="en"):
        if service:
            self.service = await MemoryService.open(self.tmp / "m" / "zoro-memory.db")
            self.h.session.memory = self.service
        self.h.core.companion = Companion(language=language)
        await self.h.start()
        return self

    async def stop(self):
        await self.h.stop()
        if self.service is not None:
            await self.service.close()

    async def run(self, goal="tidy my notes"):
        self.h.core.submit(goal)
        await self.h.finished()

    async def ask(self, action, **params):
        return await self.h.core.memory_request(action, params)

    def decision(self):
        return self.h.view()["memory"]["decision"]

    async def settled(self):
        """The card is gone and the work it started (a spawned worker) has finished."""
        # SQLite itself waits seconds for a reader before it gives up on the recovery log.
        await self.h.until(lambda: self.decision() is None and not self.h.core._workers, limit=15.0)

    async def decided(self, yes=True):
        card = self.decision()
        self.h.core.memory_decide(card["decision_id"], yes)
        await self.settled()


@pytest_asyncio.fixture
async def rig(tmp_path):
    r = await Rig(tmp_path).start()
    yield r
    await r.stop()


async def test_a_finished_task_shows_up_in_the_viewer_with_its_steps(rig):
    await rig.run("tidy my notes")
    listed = await rig.ask("runs.list")
    assert listed["ok"] and [r["goal"] for r in listed["data"]["runs"]] == ["tidy my notes"]
    run_id = listed["data"]["runs"][0]["id"]
    detail = await rig.ask("runs.get", id=run_id)
    assert detail["data"]["status"] == "completed" and detail["data"]["steps"] == []
    found = await rig.ask("runs.search", query="notes")
    assert [r["id"] for r in found["data"]["results"]] == [run_id]
    assert (await rig.ask("runs.search", query="nothing here"))["data"]["results"] == []


async def test_the_published_view_never_carries_history_rows(rig):
    await rig.run()
    view = rig.h.view()["memory"]
    assert set(view) >= {"on", "problem", "decision"} and view["on"] is True
    assert "tidy my notes" not in str(view)  # rows travel only by explicit request


async def test_a_note_is_saved_through_the_viewer(rig):
    await rig.run()
    run_id = (await rig.ask("runs.list"))["data"]["runs"][0]["id"]
    assert (await rig.ask("runs.note", id=run_id, note="for the tax folder"))["ok"]
    assert (await rig.ask("runs.get", id=run_id))["data"]["note"] == "for the tax folder"
    refused = await rig.ask("runs.note", id=run_id, note="my password is hunter2xyz")
    assert refused["ok"] is False and "password" in refused["error"]


async def test_when_memory_is_off_the_viewer_says_why_and_nothing_breaks(tmp_path):
    r = Rig(tmp_path)
    r.h.session.memory_problem = "The memory file is damaged; it was left untouched"
    await r.start(service=False)
    answer = await r.ask("runs.list")
    assert answer == {"ok": False, "error": "The memory file is damaged; it was left untouched"}
    assert r.h.view()["memory"]["on"] is False
    assert "damaged" in r.h.view()["memory"]["problem"]
    await r.run()  # tasks still run
    await r.stop()


async def test_deleting_a_run_asks_first_and_deletes_only_after_a_click(rig):
    await rig.run("remove zqdeletemarker")
    run_id = (await rig.ask("runs.list"))["data"]["runs"][0]["id"]
    answer = await rig.ask("runs.delete", id=run_id)
    assert answer == {"ok": True, "decision": True}
    card = rig.decision()
    assert (
        card["kind"] == "run.delete"
        and card["line"] == "I'd like to delete this run from your history."
    )
    assert (card["go"], card["stop"]) == ("Go ahead", "Not now")
    assert any(label == "Run" and "zqdeletemarker" in value for label, value in card["facts"])
    assert "can't take a yes by voice" in card["voice_note"]
    assert (await rig.service.get_run(run_id)) is not None  # nothing happened yet
    await rig.decided(True)
    assert (await rig.service.get_run(run_id)) is None
    assert (await rig.ask("runs.search", query="zqdeletemarker"))["data"]["results"] == []
    assert "deleted" in rig.h.view()["toast"]["text"].lower()


async def test_not_now_keeps_the_run(rig):
    await rig.run()
    run_id = (await rig.ask("runs.list"))["data"]["runs"][0]["id"]
    await rig.ask("runs.delete", id=run_id)
    await rig.decided(False)
    assert (await rig.service.get_run(run_id)) is not None


async def test_a_yes_inside_the_arming_delay_or_for_another_id_does_nothing(tmp_path):
    r = await Rig(tmp_path, arming_s=0.6).start()
    await r.run()
    run_id = (await r.ask("runs.list"))["data"]["runs"][0]["id"]
    await r.ask("runs.delete", id=run_id)
    card = r.decision()
    r.h.core.memory_decide(card["decision_id"], True)  # too early: the clock has not moved
    r.h.core.memory_decide("f" * 32, True)  # not the pending card
    assert r.decision() is not None and (await r.service.get_run(run_id)) is not None
    assert "ignored" in r.h.kinds()
    r.h.now += 1.0
    r.h.core.memory_decide("f" * 32, True)  # still not the pending card
    assert (await r.service.get_run(run_id)) is not None
    r.h.core.memory_decide(card["decision_id"], True)
    await r.settled()
    assert (await r.service.get_run(run_id)) is None
    await r.stop()


async def test_a_card_that_is_not_answered_expires_as_not_now(tmp_path):
    r = await Rig(tmp_path, expiry_s=0.05).start()
    await r.run()
    run_id = (await r.ask("runs.list"))["data"]["runs"][0]["id"]
    await r.ask("runs.delete", id=run_id)
    await r.h.until(lambda: r.decision() is None)
    assert (await r.service.get_run(run_id)) is not None
    await r.stop()


async def test_a_decision_id_is_single_use(rig):
    await rig.run()
    run_id = (await rig.ask("runs.list"))["data"]["runs"][0]["id"]
    await rig.ask("runs.delete", id=run_id)
    first = rig.decision()["decision_id"]
    await rig.decided(False)
    await rig.run("second task")
    second_run = (await rig.ask("runs.list"))["data"]["runs"][0]["id"]
    await rig.ask("runs.delete", id=second_run)
    rig.h.core.memory_decide(first, True)  # the old card's id is dead
    assert rig.decision() is not None
    assert (await rig.service.get_run(second_run)) is not None


async def test_a_newer_question_replaces_the_older_one(rig):
    await rig.run("first")
    await rig.run("second")
    rows = (await rig.ask("runs.list"))["data"]["runs"]
    await rig.ask("runs.delete", id=rows[0]["id"])
    older = rig.decision()["decision_id"]
    await rig.ask("runs.delete", id=rows[1]["id"])
    assert rig.decision()["decision_id"] != older
    rig.h.core.memory_decide(older, True)
    assert (await rig.service.get_run(rows[0]["id"])) is not None
    assert (await rig.service.get_run(rows[1]["id"])) is not None


async def test_a_card_is_refused_while_a_task_is_running_and_a_new_task_dismisses_it(tmp_path):
    from test_runtime import action

    r = await Rig(tmp_path).start()
    await r.run("one")
    run_id = (await r.ask("runs.list"))["data"]["runs"][0]["id"]
    await r.ask("runs.delete", id=run_id)
    assert r.decision() is not None
    r.h.core._session.model = ScriptedModel(action("write", text="x"), FINISH)
    r.h.core.submit("two")  # starting a task dismisses the open question as "not now"
    assert r.decision() is None
    card = await r.h.pending()  # the runtime approval card is the only thing on screen
    refused = await r.ask("runs.delete", id=run_id)
    assert refused["ok"] is False and "between tasks" in refused["error"]
    r.h.core.deny(card["call_id"])
    await r.h.finished()
    assert (await r.service.get_run(run_id)) is not None
    await r.stop()


async def test_the_card_speaks_hindi_english_when_asked(tmp_path):
    r = await Rig(tmp_path).start(language="hi-en")
    await r.run()
    run_id = (await r.ask("runs.list"))["data"]["runs"][0]["id"]
    await r.ask("runs.delete", id=run_id)
    card = r.decision()
    assert card["line"] == "Mujhe is run ko aapki history se hatana hai."
    assert (card["go"], card["stop"]) == ("Haan, karo", "Abhi nahi")
    await r.decided(False)
    await r.stop()


async def test_unknown_actions_and_malformed_ids_are_refused_not_run(rig):
    assert (await rig.ask("runs.explode"))["ok"] is False
    assert (await rig.ask("runs.get", id="nope"))["ok"] is False
    assert (await rig.ask("runs.delete", id="nope"))["ok"] is False
    assert rig.decision() is None


async def test_quit_closes_the_store_after_the_task_and_the_open_question(tmp_path):
    r = await Rig(tmp_path).start()
    await r.run()
    run_id = (await r.ask("runs.list"))["data"]["runs"][0]["id"]
    await r.ask("runs.delete", id=run_id)
    await r.h.stop()
    assert r.h.view()["memory"]["decision"] is None
    assert [t for t in r.h.core._workers] == []
    await r.service.close()
