"""A routine with the window closed (D182): read-only, at most once, within the day's tokens."""

import asyncio
import json
import subprocess
import sys
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from autonomy_fakes import FakeAlignment

from zoro.autonomy.away import Scope
from zoro.autonomy.ledger import Ledger
from zoro.autonomy.reports import Reports
from zoro.autonomy.schedules import Document, Schedule, Trigger
from zoro.autonomy.service import AutonomyService
from zoro.autonomy.spent import Spent
from zoro.background import job, state
from zoro.contracts import Model, Usage
from zoro.engines.base import EngineModel
from zoro.intelligence.generative.base import Generation
from zoro.policy.risk import ActionRisk
from zoro.session import Session
from zoro.tools.base import Tool, ToolError
from zoro.tools.registry import ToolRegistry
from zoro.tools.web.tools import register_web_tools

if sys.platform == "win32":
    pytest.skip("Linux only", allow_module_level=True)

T0 = datetime(2026, 12, 29, 9, 0, tzinfo=UTC)


class Text(Model):
    text: str


class World:
    """A session with one page and one tool that writes; `answers` are what the model says."""

    def __init__(self, tmp_path):
        self.tmp, self.now = tmp_path, T0
        self.page, self.wrote, self.calls, self.folders = "price 10", [], 0, []
        self.answers, self.tokens, self.engine = [], 100, False
        self.where = tmp_path / "background"

    async def generate(self, request):
        self.calls += 1
        data = self.answers.pop(0) if self.answers else {"kind": "finish", "result": "Seen."}
        half = self.tokens // 2
        return Generation(
            data=data,
            usage=Usage(provider="x", model="y", input_tokens=half, output_tokens=half),
        )

    async def read_aside(self, url, script, limit):
        if self.down:
            raise ToolError("navigation_failed", "Navigation failed (connection failed)")
        return url, "Lamp", self.page

    async def write(self, asked):
        self.wrote.append(asked.text)
        return asked

    @asynccontextmanager
    async def open(self, config, folder):
        self.folders.append(folder)
        registry = ToolRegistry()
        register_web_tools(registry, self)  # The real one: a stand-in once hid a wrong name.
        registry.register(
            Tool("notes.write", "Write", Text, Text, ActionRisk.LOCAL_WRITE, self.write)
        )
        model = EngineModel(SimpleNamespace(id="x", name="x"), "x") if self.engine else self
        browser = SimpleNamespace(person_used=False)
        yield Session(config, self.tmp / "artifacts", model, registry, browser, None)

    async def service(self):
        service = await AutonomyService.open(
            self.tmp / "autonomy", lambda: FakeAlignment(), clock=lambda: self.now
        )
        service.config.unattended.enabled = service.config.unattended.background = True
        return service

    async def look(self):
        """What one start of the job program does: everything is opened and closed again."""
        service = await self.service()
        for key, value in self.config.items():
            setattr(service.config.unattended, key, value)
        try:
            return await job.look(service, self.open, self.where)
        finally:
            await service.close()

    config: dict = {}
    down = False


async def with_routine(tmp_path, tools=("web.read",), **fields):
    world = World(tmp_path)
    fields = {"kind": "interval", "every_s": 3600, **fields}
    schedule = Schedule(
        id="a" * 32,
        name="Prices",
        goal="Look at the prices",
        scope="S",
        created=T0.isoformat(),
        **fields,
    )
    service = await world.service()
    scope = Scope(name="S", tools=list(tools))
    await service.schedules.save(Document(scopes={"S": scope}, schedules=[schedule]))
    await job.plan(service, world.where)
    await service.close()
    return world


async def test_it_runs_once_when_due_and_plans_the_next_time(tmp_path):
    world = await with_routine(tmp_path)
    assert state.load(world.where).next_job == (T0 + timedelta(hours=1)).timestamp()
    assert await world.look() == [] and world.calls == 0  # Not due: no session, no model.
    assert world.folders == []
    world.now = T0 + timedelta(hours=1, seconds=5)
    (report,) = await world.look()
    assert (report.status, report.text, report.tokens) == ("done", "Seen.", 100)
    assert await world.look() == [] and world.calls == 1
    assert state.load(world.where).next_job == (T0 + timedelta(hours=2)).timestamp()
    kept = Reports(tmp_path / "autonomy")
    assert [r.text for r in kept.take()] == ["Seen."] and kept.take() == []


async def test_a_change_never_runs_and_waits_for_the_person(tmp_path):
    world = await with_routine(tmp_path, tools=("web.read", "notes.write"))
    write = {"kind": "tool", "call": {"name": "notes.write", "arguments": {"text": "x"}}}
    world.answers = [write]
    world.now += timedelta(hours=1, seconds=5)
    (report,) = await world.look()
    assert world.wrote == [] and report.waiting == 1
    service = await world.service()
    assert [i.tool for i in await service.queue.list()] == ["notes.write"]
    await service.close()


async def test_no_model_is_asked_while_the_page_stays_the_same(tmp_path):
    world = await with_routine(tmp_path, page="https://shop.example/lamp")
    seen = []
    for hour, page in enumerate(("price 10", "price  10", "price 9", "price 9"), 1):
        world.page = page
        world.now = T0 + timedelta(hours=hour, seconds=5)
        seen += [(r.status, world.calls) for r in await world.look()]
    assert seen == [("unchanged", 0), ("unchanged", 0), ("done", 1), ("unchanged", 1)]
    assert len(Reports(tmp_path / "autonomy").take()) == 1  # Only what is worth telling.


async def test_a_change_of_the_page_is_not_lost_when_the_run_failed(tmp_path):
    world = await with_routine(tmp_path, page="https://shop.example/lamp")
    world.now = T0 + timedelta(hours=1, seconds=5)
    assert [r.status for r in await world.look()] == ["unchanged"]
    world.page, world.config = "price 9", {"daily_tokens": 1000}
    Spent(tmp_path / "autonomy", lambda: world.now).take(1000, 1000)
    world.now = T0 + timedelta(hours=2, seconds=5)
    assert [r.status for r in await world.look()] == ["limit"] and world.calls == 0
    world.config = {"daily_tokens": 200_000}
    world.now = T0 + timedelta(hours=3, seconds=5)
    assert [r.status for r in await world.look()] == ["done"] and world.calls == 1


async def test_the_days_tokens_are_a_limit_also_across_starts_and_crashes(tmp_path):
    world = await with_routine(tmp_path)
    world.config, world.tokens = {"daily_tokens": 3000}, 2500
    world.now = T0 + timedelta(hours=1, seconds=5)
    assert [r.status for r in await world.look()] == ["done"]
    world.now = T0 + timedelta(hours=2, seconds=5)
    assert [r.status for r in await world.look()] == ["limit"] and world.calls == 1
    world.now = T0 + timedelta(days=1, hours=1, seconds=5)
    world.answers = [{"kind": "finish", "result": "Something else."}]
    assert [r.status for r in await world.look()] == ["done"]
    # A run that never came back keeps its whole allowance taken.
    spent = Spent(tmp_path / "x", lambda: T0)
    assert spent.take(10_000, 6_000) == 6_000 and spent.take(10_000, 6_000) == 4_000
    assert Spent(tmp_path / "x", lambda: T0).take(10_000, 6_000) == 0
    (tmp_path / "x" / "spent.json").write_text("{")
    assert Spent(tmp_path / "x", lambda: T0).take(10_000, 6_000) == 0


async def test_a_subscription_program_is_refused_and_the_person_told(tmp_path):
    world = await with_routine(tmp_path)
    world.engine = True
    world.now += timedelta(hours=1, seconds=5)
    (report,) = await world.look()
    assert report.status == "refused" and "subscription program" in report.text


async def test_a_file_that_came_while_nothing_ran_is_seen_once_and_an_old_one_never(tmp_path):
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    (inbox / "old.pdf").write_bytes(b"x")
    trigger = Trigger(kind="folder", path=str(inbox))
    world = await with_routine(tmp_path, kind="trigger", every_s=None, trigger=trigger)
    assert state.load(world.where).folders == (str(inbox),)
    assert await world.look() == []
    (inbox / "new.pdf").write_bytes(b"y")
    world.now = datetime.now(UTC) + timedelta(seconds=5)
    assert [r.status for r in await world.look()] == ["done"]
    assert world.folders == [inbox]  # It may read that folder, and nothing else.
    assert await world.look() == []


async def test_a_run_of_another_program_is_not_called_interrupted_until_that_one_is_gone(tmp_path):
    code = (
        "import asyncio, sys; from datetime import *; from pathlib import Path;"
        "from zoro.autonomy.ledger import Ledger;"
        "asyncio.run(Ledger(Path(sys.argv[1])).claim('k', 'a' * 32, datetime.now(UTC)));"
        "print('claimed', flush=True); sys.stdin.read(1); import os; os._exit(9)"
    )
    path = tmp_path / "ledger.jsonl"
    child = subprocess.Popen(  # noqa: ASYNC220 - it must be another real program.
        [sys.executable, "-c", code, str(path)], stdin=subprocess.PIPE, stdout=subprocess.PIPE
    )
    child.stdout.readline()
    ledger = Ledger(path)
    assert await ledger.state("k") == "claimed"
    assert await ledger.claim("k", "a" * 32, datetime.now(UTC)) == "duplicate"
    child.communicate(b"x")
    await ledger.close()
    ledger = Ledger(path)
    assert await ledger.state("k") == "interrupted"  # And it is never run again.
    assert await ledger.claim("k", "a" * 32, datetime.now(UTC)) == "duplicate"
    await ledger.close()


async def test_two_programs_at_once_never_run_the_same_slot(tmp_path):
    path = tmp_path / "ledger.jsonl"
    one, two = Ledger(path), Ledger(path)
    now = datetime.now(UTC)
    for number in range(20):
        told = [await one.claim(f"k{number}", "a" * 32, now)]
        told.append(await two.claim(f"k{number}", "a" * 32, now))
        assert sorted(told) == ["claimed", "duplicate"]
    lines = [json.loads(x) for x in path.read_text().splitlines()]
    assert sum(1 for x in lines if x["e"] == "claim") == 20
    await one.close()
    await two.close()


async def test_switched_off_there_is_nothing_to_wait_for(tmp_path):
    world = await with_routine(tmp_path)
    world.config = {"background": False}
    world.now += timedelta(hours=1, seconds=5)
    assert await world.look() == [] and world.calls == 0
    assert state.load(world.where) == state.State()


def test_the_unit_names_this_installation_and_nothing_else(tmp_path, monkeypatch):
    from zoro.background import unit

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    made = unit.text(tmp_path / 'a "b" 100%')
    assert "-m zoro.background.waiting" in made and '100%%"' in made and '\\"b\\"' in made
    assert unit.path() == tmp_path / "config/systemd/user/zoro-background.service"
    root = tmp_path / "zoro-agent"
    (root / "versions/1.2/venv").mkdir(parents=True)
    (root / "current").symlink_to(root / "versions/1.2")
    monkeypatch.setattr(sys, "prefix", str(root / "versions/1.2/venv"))
    assert unit.program() == str(root / "current/venv/bin/python")


async def test_the_window_tells_when_a_download_is_finished_and_no_model_is_asked(tmp_path):
    from zoro.background import window

    inbox, where = tmp_path / "Downloads", tmp_path / "background"
    inbox.mkdir()
    (inbox / "old.zip").write_bytes(b"x")
    assert await window.remember(where, inbox) is None
    told = []
    waiting = asyncio.create_task(window.wait(where, told.append))
    await asyncio.sleep(0.2)
    (inbox / "a.zip.crdownload").write_bytes(b"x")
    await asyncio.sleep(0.3)
    assert told == [] and not waiting.done()
    (inbox / "a.zip.crdownload").rename(inbox / "a.zip")
    await asyncio.wait_for(waiting, 10)
    await asyncio.sleep(0)
    assert told == ["done"] and state.load(where).waits == ()


async def test_a_timer_outlives_the_window_when_the_service_is_on(tmp_path):
    from zoro.quick import Quick
    from zoro.quick.local import Timers, do

    where, rang = tmp_path / "background", []

    async def ring(timer):
        rang.append(timer.note)

    first = Timers(ring, lambda: where)
    said = await do(Quick("timer", 600, "tea"), first, str)
    assert "also runs with my window closed" in said
    first.cancel()  # The window closes: the wait stays on the list.
    assert [w.note for w in state.load(where).waits] == ["tea"]
    again = Timers(ring, lambda: where)
    await again.restore()
    await again.restore()
    assert [t.note for t in again.running] == ["tea"]
    assert "Stopped 1 timer" in await do(Quick("timer_cancel"), again, str)
    assert state.load(where).waits == ()
    alone = Timers(ring)
    assert "while I am open" in await do(Quick("timer", 600, None), alone, str)
    alone.cancel()


@pytest.mark.parametrize(
    ("command", "known"),
    [
        ("when the download is finished, tell me", True),
        ("Tell me when my download is done", True),
        ("let me know once the downloads are complete.", True),
        ("when the download is finished, open it", False),
        ("tell me when the download page is ready", False),
        ("when the download is finished, tell me the size", False),
        ("tell me when the meeting is over", False),
    ],
)
def test_only_the_exact_sentence_is_understood(command, known):
    from zoro.quick import understand

    asked = understand(command)
    assert (asked is not None and asked.kind == "download") is known


# What a person wants to know about it (D210).


async def test_a_full_disk_pauses_it_once_and_says_so(tmp_path, monkeypatch):
    world = await with_routine(tmp_path)
    monkeypatch.setattr("zoro.autonomy.health.shutil.disk_usage", lambda _: Usage_(20 * 1024**2))
    world.now += timedelta(hours=1, seconds=5)
    (report,) = await world.look()
    assert report.status == "paused" and "20 MB are free" in report.text and world.calls == 0
    assert await world.look() == []  # Told once, and nothing was claimed:
    monkeypatch.setattr("zoro.autonomy.health.shutil.disk_usage", lambda _: Usage_(10**12))
    (report,) = await world.look()
    assert report.status == "done" and world.calls == 1


class Usage_:
    def __init__(self, free):
        self.free = free


async def test_a_missed_time_says_when_and_why(tmp_path, monkeypatch):
    world = await with_routine(tmp_path, every_s=3600, late_s=60)
    world.now = T0 + timedelta(hours=3, minutes=10)
    (report,) = await world.look()
    assert report.status == "missed" and world.calls == 0
    assert report.text.startswith("Missed 3 times, last ") and "asleep" in report.text
    monkeypatch.setattr("zoro.autonomy.health.shutil.disk_usage", lambda _: Usage_(0))
    world.now = T0 + timedelta(hours=4, seconds=5)
    assert [r.status for r in await world.look()] == ["paused"]
    world.now = T0 + timedelta(hours=4, minutes=10)
    (report,) = await world.look()
    assert report.status == "missed" and "MB are free" in report.text  # The real reason.


async def test_the_same_answer_again_disturbs_nobody(tmp_path):
    world = await with_routine(tmp_path)
    seen = []
    for hour, words in enumerate(("Two bills.", "Two  bills.", "Three bills.", "Two bills."), 1):
        world.answers = [{"kind": "finish", "result": words}]
        world.now = T0 + timedelta(hours=hour, seconds=5)
        seen += [r.status for r in await world.look()]
    assert seen == ["done", "unchanged", "done", "done"]
    assert len(Reports(tmp_path / "autonomy").take()) == 3


async def test_it_says_which_sources_it_could_not_read(tmp_path):
    world = await with_routine(tmp_path)
    world.down = True
    urls = ["https://news.example/today"]
    read = {"kind": "tool", "call": {"name": "web.read", "arguments": {"urls": urls}}}
    world.answers = [read, {"kind": "finish", "result": "No news."}]
    world.now += timedelta(hours=1, seconds=5)
    (report,) = await world.look()
    assert report.text == "No news.\n\nCould not be read: https://news.example/today"


@pytest.mark.parametrize(
    "fields, words",
    [
        ({"kind": "interval", "every_s": 3600}, "About 6 runs, roughly 100,000 tokens a day"),
        ({"kind": "daily", "at": "09:00"}, "About 1 run, roughly 18,000 tokens a day"),
        ({"kind": "once", "when": "2026-12-30T10:00"}, "One run, roughly 18,000 tokens."),
        (
            {"kind": "daily", "at": "09:00", "page": "https://a.example/x"},
            "Up to 1 run, roughly 18,000 tokens a day; nothing on days when the page stays",
        ),
    ],
)
def test_the_card_says_what_a_day_roughly_uses(fields, words):
    from zoro.autonomy.health import daily_use

    schedule = Schedule(
        id="a" * 32, name="N", goal="G", scope="S", created=T0.isoformat(), **fields
    )
    assert daily_use(schedule, 100_000).startswith(words)
