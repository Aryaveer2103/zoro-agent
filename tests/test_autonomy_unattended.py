"""Phase 7.3-7.4 in the shell: a scheduled task runs while the person is away and cannot write; what
it wanted to do waits as a step; watching records only its scope; suggestions are only sentences."""

from datetime import timedelta

import pytest
from autonomy_fakes import create, finish
from test_autonomy_panel import Rig
from test_runtime import ScriptedModel

from zoro.autonomy.suggest import FILES_NEEDED

SCOPE = {"name": "Morning", "tools": ["workspace.create"]}
SCHEDULE = {
    "name": "Morning check",
    "goal": "Make the daily note",
    "scope": SCOPE,
    "kind": "interval",
    "every_s": 3600,
}


class Voice:
    """A stand-in voice controller that records what the core asked it to say."""

    def __init__(self):
        self.results = []

    def view(self):
        return {}

    def set_muted(self, on): ...
    def set_wake(self, on): ...
    def observe(self, *, running, card): ...
    def quiet(self): ...
    def on_card(self): ...
    def on_take_over(self): ...
    def on_writing(self, text): ...
    def on_withdrawn(self): ...

    def on_result(self, status, text):
        self.results.append((status, text))


async def add_schedule(rig, **extra):
    answer = await rig.ask("schedule.create", **{**SCHEDULE, **extra})
    assert answer == {"ok": True, "decision": True}, answer
    await rig.answer(True)


async def switch_on(rig):
    assert (await rig.ask("unattended.set", on=True)) == {"ok": True, "decision": True}
    await rig.answer(True)
    assert rig.h.core.autonomy.scheduler is not None


async def wait_for_waiting(rig, count=1):
    await rig.h.until(lambda: len(rig.view()["waiting"]) == count and not rig.h.view()["running"])


@pytest.fixture
async def away(tmp_path):
    rig = Rig(tmp_path, ScriptedModel(create("note.txt"), finish("checked")))
    rig.h.core._voice = Voice()
    await rig.start()
    yield rig
    await rig.stop()


async def test_a_schedule_is_added_only_after_a_card_and_runs_nothing_while_off(away):
    await away.ask("schedule.create", **SCHEDULE)
    card = away.card()
    assert card["kind"] == "schedule.create"
    facts = dict(card["facts"])
    assert "every 1 h" in facts["When"] and "waits for you" in facts["Tools"]
    assert "while you are away" in facts["What happens"]
    await away.answer(False)
    assert away.view()["schedules"] == []
    await add_schedule(away)
    assert [s["name"] for s in away.view()["schedules"]] == ["Morning check"]
    away.clock.now += timedelta(hours=2)
    assert away.view()["unattended"] is False and away.h.core.autonomy.scheduler is None
    assert away.world.effects == [] and not away.h.view()["running"]


async def test_a_schedule_can_only_name_tools_this_session_has(away):
    bad = {**SCHEDULE, "scope": {"name": "Morning", "tools": ["not.a.tool"]}}
    answer = await away.ask("schedule.create", **bad)
    assert answer["ok"] is False and "no tool" in answer["error"]
    again = await away.ask("schedule.create", **{**SCHEDULE, "project_id": "f" * 32})
    assert again["ok"] is False and again["error"] == "That project does not exist"


async def test_turning_scheduled_work_on_asks_and_turning_it_off_does_not(away):
    await away.ask("unattended.set", on=True)
    card = away.card()
    assert card["kind"] == "unattended.on"
    assert "can only read" in dict(card["facts"])["What happens"]
    await away.answer(False)
    assert away.view()["unattended"] is False
    await switch_on(away)
    assert away.view()["unattended"] is True
    answer = await away.ask("unattended.set", on=False)
    assert answer["ok"] and "decision" not in answer
    assert away.view()["unattended"] is False and away.h.core.autonomy.scheduler is None


async def test_a_due_slot_runs_while_away_cannot_write_and_leaves_a_waiting_step(away):
    await add_schedule(away)
    await switch_on(away)
    away.clock.now += timedelta(hours=1, seconds=5)
    away.h.core.autonomy.scheduler.nudge()
    await wait_for_waiting(away)
    assert away.world.effects == []  # the write did not run
    assert "show" not in away.h.ui.calls  # no card was shown to anyone
    (item,) = away.view()["waiting"]
    assert item["from"] == "Morning check" and item["redo"] is True
    assert "workspace.create" in item["text"]
    assert any("ran while you were away" in n["text"] for n in away.view()["notices"])
    assert away.h.core._voice.results == []  # a scheduled task never speaks
    # The same slot never runs again, however often the scheduler looks.
    for _ in range(3):
        away.h.core.autonomy.scheduler.nudge()
    await away.h.until(lambda: True)
    assert len(away.view()["waiting"]) == 1


async def test_opening_a_waiting_step_asks_on_a_new_card_and_only_then_writes(away):
    await add_schedule(away)
    await switch_on(away)
    away.clock.now += timedelta(hours=1, seconds=5)
    away.h.core.autonomy.scheduler.nudge()
    await wait_for_waiting(away)
    (item,) = away.view()["waiting"]
    answer = await away.ask("queue.open", id=item["id"])
    assert answer == {"ok": True, "data": {"started": True}}
    card = await away.h.pending()
    assert card["tool"] == "workspace.create" and away.world.effects == []
    away.h.core.approve(card["call_id"])
    await away.h.finished()
    assert away.world.effects == ["note.txt"]
    await away.h.until(lambda: away.view()["waiting"] == [])


async def test_a_declined_waiting_step_is_settled_and_nothing_is_written(away):
    await add_schedule(away)
    await switch_on(away)
    away.clock.now += timedelta(hours=1, seconds=5)
    away.h.core.autonomy.scheduler.nudge()
    await wait_for_waiting(away)
    (item,) = away.view()["waiting"]
    await away.ask("queue.open", id=item["id"])
    card = await away.h.pending()
    away.h.core.deny(card["call_id"])
    await away.h.finished()
    assert away.world.effects == []
    await away.h.until(lambda: away.view()["waiting"] == [])


async def test_dismissing_a_waiting_step_asks_first(away):
    await add_schedule(away)
    await switch_on(away)
    away.clock.now += timedelta(hours=1, seconds=5)
    away.h.core.autonomy.scheduler.nudge()
    await wait_for_waiting(away)
    (item,) = away.view()["waiting"]
    await away.ask("queue.dismiss", id=item["id"])
    assert away.card()["kind"] == "queue.discard"
    await away.answer(True)
    assert away.view()["waiting"] == [] and away.world.effects == []


async def test_a_scheduled_slot_waits_while_the_person_is_using_zoro(tmp_path):
    rig = Rig(
        tmp_path, ScriptedModel(create("a.txt"), finish("done"), create("b.txt"), finish("x"))
    )
    await rig.start()
    await add_schedule(rig)
    await switch_on(rig)
    rig.h.core.submit("make a")
    await rig.h.pending()  # an attended task is waiting for a click
    rig.clock.now += timedelta(hours=1, seconds=5)
    rig.h.core.autonomy.scheduler.nudge()
    await rig.h.until(lambda: True)
    assert rig.view()["waiting"] == []  # it did not start on top of the person's task
    await rig.stop()


async def test_removing_and_disabling_schedules(away):
    await add_schedule(away)
    (row,) = away.view()["schedules"]
    answer = await away.ask("schedule.enable", id=row["id"], on=False)
    assert answer["ok"] and "decision" not in answer
    assert away.view()["schedules"][0]["enabled"] is False
    await away.ask("schedule.enable", id=row["id"], on=True)
    assert away.card()["kind"] == "schedule.enable"
    await away.answer(True)
    assert away.view()["schedules"][0]["enabled"] is True
    await away.ask("schedule.remove", id=row["id"])
    assert away.card()["kind"] == "schedule.delete"
    await away.answer(True)
    assert away.view()["schedules"] == []


# ------------------------------------------------------------------ watching and suggestions


@pytest.fixture
async def watching(tmp_path):
    rig = Rig(tmp_path, ScriptedModel(create("tidy.txt"), finish("tidied")))
    folder = tmp_path / "Pramaan"
    folder.mkdir()
    rig.folder = folder
    await rig.start()
    yield rig
    await rig.stop()


async def start_watching(rig, apps=()):
    answer = await rig.ask("observe.start", folders=[str(rig.folder)], apps=list(apps))
    assert answer == {"ok": True, "decision": True}, answer
    card = rig.card()
    assert card["kind"] == "observe.start"
    await rig.answer(True)
    assert rig.view()["observe"]["state"] == "on"


async def test_watching_is_off_until_a_card_is_answered_yes(watching):
    assert watching.view()["observe"]["state"] == "off"
    await watching.ask("observe.start", folders=[str(watching.folder)], apps=[])
    facts = dict(watching.card()["facts"])
    assert (
        "Never file contents" in facts["What is noted"] and "memory only" in facts["What happens"]
    )
    await watching.answer(False)
    assert watching.view()["observe"]["state"] == "off" and watching.h.core.autonomy.watcher is None


async def test_watching_records_only_the_scope_and_can_be_paused_cleared_and_stopped(watching):
    await start_watching(watching)
    runner = watching.h.core.autonomy.watcher
    (watching.folder / "plan.docx").write_text("x")
    other = watching.folder.parent / "Other"
    other.mkdir()
    (other / "secret.docx").write_text("x")
    assert await runner.poll_once() == 1
    await watching.h.until(lambda: watching.view()["observe"]["records"])
    view = watching.view()["observe"]
    assert [r["name"] for r in view["records"]] == ["plan.docx"]
    assert "I'm watching" in view["line"] and "never act on my own" in view["line"]
    await watching.ask("observe.pause")
    (watching.folder / "while_paused.docx").write_text("x")
    assert watching.view()["observe"]["state"] == "paused"
    assert await runner.poll_once() == 0
    await watching.ask("observe.resume")
    assert await runner.poll_once() == 0  # what happened while paused is not recorded
    assert [r["name"] for r in watching.view()["observe"]["records"]] == ["plan.docx"]
    assert (await watching.ask("observe.clear"))["data"] == {"cleared": 1}
    assert watching.view()["observe"]["records"] == []
    await watching.ask("observe.stop")
    assert watching.view()["observe"]["state"] == "off" and watching.h.core.autonomy.watcher is None


async def test_a_watching_session_never_survives_a_restart(tmp_path):
    rig = Rig(tmp_path)
    folder = tmp_path / "Pramaan"
    folder.mkdir()
    rig.folder = folder
    await rig.start()
    await start_watching(rig)
    await rig.stop()
    again = await Rig(tmp_path).start()
    assert again.view()["observe"]["state"] == "off"
    await again.stop()


async def test_suggestions_are_off_by_default_and_turning_them_on_asks(watching):
    await start_watching(watching)
    for number in range(FILES_NEEDED):
        watching.service.observer.accept("file", str(watching.folder), f"f{number}.pdf")
    assert watching.view()["suggestions"]["live"] == []  # off: nothing is even computed
    await watching.ask("suggestions.set", on=True)
    assert watching.card()["kind"] == "suggestions.on"
    await watching.answer(True)
    assert watching.view()["suggestions"]["on"] is True


async def test_a_suggestion_is_a_sentence_and_accepting_it_is_an_ordinary_task_that_asks(watching):
    await start_watching(watching)
    await watching.ask("suggestions.set", on=True)
    await watching.answer(True)
    for number in range(FILES_NEEDED):
        watching.service.observer.accept("file", str(watching.folder), f"f{number}.pdf")
    await watching.h.until(lambda: watching.view()["suggestions"]["live"])
    (suggestion,) = watching.view()["suggestions"]["live"]
    assert "Pramaan" in suggestion["text"] and "f0.pdf" not in suggestion["text"]
    assert set(suggestion) == {"id", "text", "goal"}  # no tool, no arguments, no approval
    assert watching.world.effects == []
    answer = await watching.ask("suggestion.accept", id=suggestion["id"])
    assert answer == {"ok": True, "data": {"started": True}}
    card = await watching.h.pending()  # the task needs the normal yes before it writes
    assert watching.world.effects == []
    watching.h.core.approve(card["call_id"])
    await watching.h.finished()
    assert watching.world.effects == ["tidy.txt"]
    assert watching.view()["suggestions"]["live"] == []


async def test_a_suggestion_can_be_dismissed_and_does_not_come_back(watching):
    await start_watching(watching)
    await watching.ask("suggestions.set", on=True)
    await watching.answer(True)

    def burst():
        for number in range(FILES_NEEDED):
            watching.service.observer.accept("file", str(watching.folder), f"f{number}.pdf")

    burst()
    await watching.h.until(lambda: watching.view()["suggestions"]["live"])
    (suggestion,) = watching.view()["suggestions"]["live"]
    assert (await watching.ask("suggestion.dismiss", id=suggestion["id"]))["data"] == {
        "dismissed": True
    }
    watching.clock.now += timedelta(hours=1)
    burst()
    assert watching.view()["suggestions"]["live"] == []


async def test_quitting_while_watching_releases_the_runner(tmp_path):
    rig = Rig(tmp_path)
    folder = tmp_path / "Pramaan"
    folder.mkdir()
    rig.folder = folder
    await rig.start()
    await start_watching(rig)
    runner = rig.h.core.autonomy.watcher
    await rig.stop()
    assert runner.task is None or runner.task.done()
    assert rig.service.observer.state == "off" and rig.service.observer.records() == []


async def test_watching_does_not_start_if_the_pause_key_is_taken(watching):
    calls = []

    async def setter(combo):
        calls.append(combo)
        return combo is None

    watching.h.core.pause_key_setter = setter
    await watching.ask("observe.start", folders=[str(watching.folder)], apps=[])
    await watching.answer(True)
    assert watching.view()["observe"]["state"] == "off" and calls == ["Ctrl+Alt+P"]
    assert watching.h.core.autonomy.watcher is None
    assert "pause key" in watching.h.texts()


async def test_the_pause_key_exists_only_while_watching_and_can_only_pause(watching):
    calls = []

    async def setter(combo):
        calls.append(combo)
        return True

    watching.h.core.pause_key_setter = setter
    watching.h.core.observe_pause_key()  # not watching: nothing happens
    assert watching.view()["observe"]["state"] == "off"
    await start_watching(watching)
    assert calls == ["Ctrl+Alt+P"] and watching.view()["observe"]["pause_key"] == "Ctrl+Alt+P"
    watching.h.core.observe_pause_key()
    assert watching.service.observer.state == "paused"
    watching.h.core.observe_pause_key()  # a second press never resumes
    assert watching.service.observer.state == "paused"
    await watching.ask("observe.resume")
    assert watching.service.observer.state == "on"
    await watching.ask("observe.stop")
    assert calls[-1] is None  # the key is released
    await start_watching(watching)
    await watching.stop()
    assert calls[-1] is None  # and released again at quit


async def test_a_scheduled_slot_waits_while_a_task_is_still_thinking(tmp_path):
    import asyncio

    gate = asyncio.Event()

    class Thinking:
        async def generate(self, request):
            await gate.wait()  # The person's task is busy (no card is open).
            from zoro.intelligence.generative.base import Generation

            return Generation(data={"kind": "finish", "result": "done"})

    rig = Rig(tmp_path, Thinking())
    await rig.start()
    await add_schedule(rig)
    await switch_on(rig)
    rig.h.core.submit("think about it")
    await rig.h.until(lambda: rig.h.view()["running"])
    assert rig.h.core.idle() is False
    rig.clock.now += timedelta(hours=1, seconds=5)
    reports = await rig.h.core.autonomy.scheduler.tick()
    assert [r.outcome for r in reports] == ["deferred"]  # not started on top of the person's task
    gate.set()
    await rig.h.finished()
    await rig.stop()


async def test_a_project_schedule_reads_only_its_project_and_is_kept_in_its_history(tmp_path):
    import json as _json

    from zoro.intelligence.generative.base import Generation
    from zoro.memory.service import MemoryService

    seen = []

    class Reader:
        async def generate(self, request):
            seen.append(_json.dumps(request.context.get("observations", [])))
            return Generation(data={"kind": "finish", "result": "checked"})

    rig = Rig(tmp_path, Reader())
    memory = await MemoryService.open(tmp_path / "m" / "zoro-memory.db")
    rig.h.session.memory = memory
    pramaan = await memory.create_project("Pramaan", "")
    atlas = await memory.create_project("Atlas", "")
    await memory.add_memory("The Pramaan deadline is Friday.", "fact", pramaan["id"])
    await memory.add_memory("The Atlas deadline is Monday.", "fact", atlas["id"])
    await rig.start()
    view = rig.view()
    assert {p["name"] for p in view["projects"]} == {"Pramaan", "Atlas"}
    await add_schedule(rig, goal="What is the deadline?", project_id=pramaan["id"])
    assert dict(rig.h.view()["memory"]["decision"] or {}) == {}  # the card was answered
    await switch_on(rig)
    rig.clock.now += timedelta(hours=1, seconds=5)
    rig.h.core.autonomy.scheduler.nudge()
    await rig.h.until(lambda: seen and not rig.h.view()["running"])
    assert "Friday" in seen[0] and "Monday" not in seen[0]
    await rig.h.until(lambda: True)
    runs_a = (await memory.list_runs(pramaan["id"]))["runs"]
    runs_b = (await memory.list_runs(atlas["id"]))["runs"]
    assert [r["goal"] for r in runs_a] == ["What is the deadline?"] and runs_b == []
    await rig.stop()
    await memory.close()


async def test_forgetting_everything_on_the_page_asks_and_keeps_the_settings(away):
    await add_schedule(away)
    await switch_on(away)
    away.clock.now += timedelta(hours=1, seconds=5)
    away.h.core.autonomy.scheduler.nudge()
    await wait_for_waiting(away)
    await away.ask("gate.rules", rules={"block_words": ["delete"]})
    assert (await away.ask("data.wipe")) == {"ok": True, "decision": True}
    card = away.card()
    assert card["kind"] == "autonomy.wipe" and "waiting: 1" in card["line"]
    await away.answer(False)
    assert away.view()["schedules"] and away.view()["waiting"]
    await away.ask("data.wipe")
    await away.answer(True)
    view = away.view()
    assert view["schedules"] == [] and view["waiting"] == [] and view["unattended"] is False
    assert view["gate"]["rules"]["block_words"] == ["delete"]  # settings are not records
    assert away.h.core.autonomy.scheduler is None
    assert not (away.dir / "ledger.jsonl").exists() and not (away.dir / "queue.jsonl").exists()


async def test_the_background_switch_asks_and_names_the_file_it_adds(away, monkeypatch):
    from zoro.background import state, unit

    calls, answer = [], [None]

    async def on(folder):
        calls.append(("on", folder))
        return answer[0]

    async def off():
        calls.append(("off",))

    monkeypatch.setattr(unit, "on", on)
    monkeypatch.setattr(unit, "off", off)
    await add_schedule(away)
    await switch_on(away)
    await away.ask("background.set", on=True)
    card = away.card()
    assert card["kind"] == "background.on" and calls == []
    assert str(unit.path()) in dict(card["facts"])["What is added"]
    answer[0] = "The background service could not be started"
    await away.answer(True)
    assert away.view()["background"]["on"] is False  # It never says on when it is not.
    answer[0] = None
    await away.ask("background.set", on=True)
    await away.answer(True)
    where = away.h.core.autonomy.background_folder
    assert away.view()["background"]["on"] is True and calls[-1] == ("on", where)
    assert state.load(where).next_job is not None
    said = await away.ask("background.set", on=False)
    assert said["ok"] and "decision" not in said and calls[-1] == ("off",)
    assert state.load(where).next_job is None


async def test_a_routine_never_gets_a_subscription_as_its_model(away):
    refused = await away.ask(
        "unattended.model", model="claude-code:claude-sonnet-5-6", daily_tokens=5000
    )
    assert refused["ok"] is False and "subscription" in refused["error"]
    saved = await away.ask("unattended.model", model="groq:some-model", daily_tokens=5000)
    assert saved["ok"]
    assert away.view()["background"]["model"] == "groq:some-model"
    assert away.view()["background"]["daily_tokens"] == 5000


async def test_the_days_tokens_stop_a_routine_also_with_the_window_open(away):
    from zoro.autonomy.spent import Spent

    await add_schedule(away)
    await away.ask("unattended.model", model="", daily_tokens=1000)
    await switch_on(away)
    away.clock.now += timedelta(hours=1, seconds=5)
    service = away.h.core.autonomy.service
    Spent(service.directory, service.clock).take(1000, 1000)
    away.h.core.autonomy.scheduler.nudge()
    await away.h.until(lambda: "tokens for routines are used up" in away.h.texts())
    assert away.view()["waiting"] == [] and away.world.effects == []
