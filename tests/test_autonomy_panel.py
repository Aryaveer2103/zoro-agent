"""Phase 7: the shell's autonomy panel. Settings, unfinished tasks, waiting steps, scheduled tasks,
watching and suggestions, all through validated requests and decision cards (D98-D102)."""

import json
from datetime import UTC, datetime

import pytest
from autonomy_fakes import FakeAlignment, World, create, finish
from test_runtime import ScriptedModel
from test_shell_core import Harness

from zoro.autonomy.config import load_config
from zoro.autonomy.service import AutonomyService
from zoro.intelligence.generative.base import Generation

T0 = datetime(2026, 10, 15, 9, 0, tzinfo=UTC)
RUN = "a" * 32


class Finisher:
    async def generate(self, request):
        return Generation(data={"kind": "finish", "result": "all done"})


class Clock:
    def __init__(self):
        self.now = T0

    def __call__(self):
        return self.now


class Rig:
    def __init__(self, tmp_path, model=None, **harness):
        self.h = Harness(tmp_path, model or Finisher(), **harness)
        self.world = World()
        self.h.registry.register(self.world.create_tool())
        self.clock = Clock()
        self.dir = tmp_path / "autonomy"
        self.service: AutonomyService | None = None

        async def factory():
            self.service = await AutonomyService.open(self.dir, lambda: None, clock=self.clock)  # type: ignore[arg-type,return-value]
            self.service.gate.alignment = FakeAlignment()
            return self.service

        self.h.core.autonomy_factory = factory

    async def start(self):
        await self.h.start()
        return self

    async def stop(self):
        await self.h.stop()

    async def ask(self, action_name, **params):
        return await self.h.core.autonomy_request(action_name, params)

    def view(self):
        return self.h.view()["autonomy"]

    def card(self):
        return self.h.view()["memory"]["decision"]

    async def answer(self, yes=True):
        card = self.card()
        assert card is not None, "no card is open"
        self.h.core.memory_decide(card["decision_id"], yes)
        await self.h.until(lambda: self.card() is None)
        for worker in list(self.h.core._workers):
            if worker.get_coro().__qualname__.endswith("_apply"):
                await worker


@pytest.fixture
async def rig(tmp_path):
    r = await Rig(tmp_path).start()
    yield r
    await r.stop()


# ------------------------------------------------------------------ off, defaults and validation


async def test_without_a_data_folder_the_panel_is_off_and_says_so(tmp_path):
    h = Harness(tmp_path, Finisher())
    await h.start()
    assert h.view()["autonomy"] == {"on": False, "problem": "Autonomy is off"}
    answer = await h.core.autonomy_request("state", {})
    assert answer == {"ok": False, "error": "Autonomy is off"}
    await h.stop()


async def test_the_defaults_are_advisory_and_everything_else_off(rig):
    view = rig.view()
    assert view["on"] and view["gate"]["mode"] == "advisory" and view["gate"]["measured"] is False
    assert view["unattended"] is False and view["suggestions"]["on"] is False
    assert view["observe"]["state"] == "off" and view["schedules"] == []
    assert rig.h.core.autonomy.scheduler is None and rig.h.core.autonomy.watcher is None
    assert not (rig.dir / "config.json").exists()  # starting wrote nothing


async def test_bad_requests_are_refused_without_echoing_them(rig):
    for name, params in (
        ("nope", {}),
        ("state", {"extra": 1}),
        ("gate.set", {"mode": "allow_all"}),
        ("unfinished.resume", {"id": "../../x"}),
        ("schedule.create", {"name": "x"}),
        ("observe.start", {"folders": [], "apps": []}),
        ("unattended.set", {"on": "yes"}),
    ):
        assert await rig.ask(name, **params) == {"ok": False, "error": "That request was not valid"}


async def test_a_damaged_settings_file_is_reported_left_alone_and_never_overwritten(tmp_path):
    folder = tmp_path / "autonomy"
    folder.mkdir()
    (folder / "config.json").write_text("{broken", encoding="utf-8")
    rig = await Rig(tmp_path).start()
    assert rig.view()["problem"] and rig.view()["gate"]["mode"] == "advisory"
    answer = await rig.ask("gate.set", mode="off")
    assert answer["ok"] is True and "decision" in answer
    card = rig.card()
    rig.h.core.memory_decide(card["decision_id"], True)
    await rig.h.until(lambda: any("damaged" in t["text"] for t in rig.h.log.read(0)["events"]))
    assert (folder / "config.json").read_text(encoding="utf-8") == "{broken"
    await rig.stop()


# ------------------------------------------------------------------ the write check settings


async def test_a_stricter_check_asks_first_and_is_saved_only_after_a_yes(rig):
    answer = await rig.ask("gate.set", mode="enforcing")
    assert answer == {"ok": True, "decision": True}
    card = rig.card()
    assert card["kind"] == "gate.enforce"
    assert any("not been measured" in v or "Not measured" in v for _, v in card["facts"])
    assert rig.service.config.gate.mode == "advisory"
    await rig.answer(False)
    assert rig.service.config.gate.mode == "advisory" and not (rig.dir / "config.json").exists()
    await rig.ask("gate.set", mode="enforcing")
    await rig.answer(True)
    assert rig.service.gate.mode == "enforcing"
    assert load_config(rig.dir / "config.json").gate.mode == "enforcing"
    assert rig.view()["gate"]["mode"] == "enforcing"


async def test_a_weaker_check_also_asks_but_off_to_advisory_does_not(rig):
    await rig.ask("gate.set", mode="off")
    assert rig.card()["kind"] == "gate.loosen"
    await rig.answer(True)
    assert rig.service.gate.mode == "off"
    answer = await rig.ask("gate.set", mode="advisory")
    assert answer["ok"] and "decision" not in answer and rig.service.gate.mode == "advisory"


async def test_adding_a_rule_applies_at_once_and_removing_one_asks(rig):
    rules = {"block_words": ["delete"], "block_sites": ["bank.example.com"]}
    answer = await rig.ask("gate.rules", rules=rules)
    assert answer["ok"] and "decision" not in answer
    assert rig.service.gate.rules.block_words == ["delete"]
    assert load_config(rig.dir / "config.json").gate.rules.block_sites == ["bank.example.com"]
    await rig.ask("gate.rules", rules={"block_words": ["delete"]})  # drops a site rule
    assert rig.card()["kind"] == "gate.loosen"
    assert rig.service.gate.rules.block_sites == ["bank.example.com"]
    await rig.answer(False)
    assert rig.service.gate.rules.block_sites == ["bank.example.com"]
    await rig.ask("gate.rules", rules={"block_words": ["delete"]})
    await rig.answer(True)
    assert rig.service.gate.rules.block_sites == []


async def test_a_rule_request_cannot_name_an_allow(rig):
    for rules in ({"allow_tools": ["browser.click"]}, {"risk": "read"}, {"mode": "off"}):
        assert (await rig.ask("gate.rules", rules=rules))["ok"] is False
    assert rig.service.config.gate.rules.model_dump() == {
        "block_tools": [],
        "block_paths": [],
        "block_words": [],
        "block_sites": [],
        "max_writes_per_task": None,
    }


# ------------------------------------------------------------------ unfinished tasks


def seed_unfinished(rig, *records, run=RUN):
    folder = rig.dir / "actions"
    folder.mkdir(parents=True, exist_ok=True)
    begin = {"e": "begin", "run": run, "goal": "make two files", "project": None, "origin": "task"}
    lines = [json.dumps(begin), *(json.dumps(r) for r in records)]
    (folder / f"{run}.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")


def step(action_id, state="pending", path="a.txt"):
    prepared = {
        "e": "prepared",
        "a": action_id,
        "c": action_id,
        "tool": "workspace.create",
        "risk": "local_write",
        "args": {"path": path, "content": "hello"},
        "resumable": True,
        "why": None,
        "target": None,
        "page": None,
        "summary": f'{{"path": "{path}"}}',
    }
    out = [prepared]
    if state in ("uncertain", "done"):
        out.append({"e": "intent", "a": action_id, "c": action_id})
    if state == "done":
        out.append({"e": "done", "a": action_id, "c": action_id})
    return out


async def test_unfinished_tasks_are_listed_with_a_notice_and_nothing_runs(tmp_path):
    rig = Rig(tmp_path)
    seed_unfinished(rig, *step("a1"))
    await rig.start()
    (row,) = rig.view()["unfinished"]  # already in the first ready view
    await rig.h.until(lambda: rig.view()["notices"])  # the notice follows the memory load
    view = rig.view()
    assert row["id"] == RUN and row["status"] == "ready" and row["steps"][0]["state"] == "pending"
    assert any("interrupted" in n["text"] for n in view["notices"])
    assert rig.world.effects == [] and not rig.h.view()["running"]
    await rig.stop()


async def test_resume_prepares_the_step_again_and_asks_on_a_normal_card(tmp_path):
    rig = Rig(tmp_path)
    seed_unfinished(rig, *step("a1"))
    await rig.start()
    answer = await rig.ask("unfinished.resume", id=RUN)
    assert answer == {"ok": True, "data": {"started": 1}}
    card = await rig.h.pending()
    assert card["tool"] == "workspace.create" and card["call_id"] != "a1"
    assert rig.world.effects == []  # nothing ran before the click
    rig.h.core.approve(card["call_id"])
    await rig.h.finished()
    assert rig.world.effects == ["a.txt"]
    await rig.h.until(lambda: rig.view()["unfinished"] == [])
    assert not (rig.dir / "actions" / f"{RUN}.jsonl").exists()
    await rig.stop()


async def test_a_step_that_may_have_happened_blocks_resume_until_the_person_answers(tmp_path):
    rig = Rig(tmp_path)
    seed_unfinished(rig, *step("a1", "uncertain"))
    await rig.start()
    assert rig.view()["unfinished"][0]["status"] == "needs_decision"
    refused = await rig.ask("unfinished.resume", id=RUN)
    assert refused["ok"] is False and "may or may not" in refused["error"]
    await rig.ask("unfinished.resolve", id=RUN, step="a1", choice="not_done")
    assert rig.card()["kind"] == "resume.mark_not_done"
    await rig.answer(True)
    assert rig.view()["unfinished"][0]["status"] == "ready"
    assert (await rig.ask("unfinished.resume", id=RUN))["ok"] is True
    card = await rig.h.pending()
    rig.h.core.approve(card["call_id"])
    await rig.h.finished()
    assert rig.world.effects == ["a.txt"]
    await rig.stop()


async def test_saying_it_did_happen_skips_the_step_for_good(tmp_path):
    rig = Rig(tmp_path)
    seed_unfinished(rig, *step("a1", "uncertain"))
    await rig.start()
    await rig.ask("unfinished.resolve", id=RUN, step="a1", choice="done")
    assert rig.card()["kind"] == "resume.mark_done"
    await rig.answer(True)
    assert rig.view()["unfinished"][0]["status"] == "nothing_left"
    rig.h.core.has_model = lambda: False
    assert (await rig.ask("unfinished.resume", id=RUN))["ok"] is False  # Nothing to redo.
    assert rig.world.effects == []
    await rig.stop()


async def test_resolving_a_step_that_is_not_uncertain_is_refused(tmp_path):
    rig = Rig(tmp_path)
    seed_unfinished(rig, *step("a1"))
    await rig.start()
    answer = await rig.ask("unfinished.resolve", id=RUN, step="a1", choice="done")
    assert answer["ok"] is False and rig.card() is None
    await rig.stop()


async def test_discarding_an_unfinished_task_asks_and_deletes_only_its_record(tmp_path):
    rig = Rig(tmp_path)
    seed_unfinished(rig, *step("a1"))
    await rig.start()
    await rig.ask("unfinished.discard", id=RUN)
    assert rig.card()["kind"] == "resume.discard"
    await rig.answer(False)
    assert (rig.dir / "actions" / f"{RUN}.jsonl").exists()
    await rig.ask("unfinished.discard", id=RUN)
    await rig.answer(True)
    assert not (rig.dir / "actions" / f"{RUN}.jsonl").exists() and rig.world.effects == []
    assert rig.view()["unfinished"] == []
    await rig.stop()


async def test_a_damaged_record_is_listed_as_damaged_and_cannot_be_resumed(tmp_path):
    rig = Rig(tmp_path)
    folder = rig.dir / "actions"
    folder.mkdir(parents=True)
    (folder / f"{RUN}.jsonl").write_text("{broken\n", encoding="utf-8")
    await rig.start()
    (row,) = rig.view()["unfinished"]
    assert row["status"] == "damaged" and row["damaged"]
    assert (await rig.ask("unfinished.resume", id=RUN))["ok"] is False
    await rig.stop()


async def test_a_normal_write_is_journaled_and_the_file_is_gone_when_it_ends(tmp_path):
    model = ScriptedModel(create("n.txt"), finish())
    rig = Rig(tmp_path, model)
    await rig.start()
    rig.h.core.submit("make n")
    card = await rig.h.pending()
    await rig.h.until(lambda: (rig.dir / "actions").exists())  # recorded before the click
    rig.h.core.approve(card["call_id"])
    await rig.h.finished()
    assert rig.world.effects == ["n.txt"]
    await rig.h.until(lambda: list((rig.dir / "actions").glob("*.jsonl")) == [])
    await rig.stop()


async def test_closing_zoro_releases_every_worker(tmp_path):
    rig = await Rig(tmp_path).start()
    service = rig.service
    await rig.ask("state")
    await rig.stop()
    assert service.journal.closed and not service.journal.worker_alive
    assert not service.queue.worker_alive and not service.ledger.worker_alive
