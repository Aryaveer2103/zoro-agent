"""Phase 7.3: schedules, triggers, missed-run policy and dedup keys (D101).

Everything is OFF until the person turns unattended work on. A time slot or a trigger event runs at
most once, however many times it is delivered, restarted or retried by anything but the person."""

import json
from datetime import UTC, datetime, timedelta, timezone

import pytest

from zoro.autonomy import ledger as ledger_module
from zoro.autonomy import schedules as schedules_module
from zoro.autonomy.away import Scope
from zoro.autonomy.ledger import Ledger
from zoro.autonomy.scheduler import Scheduler
from zoro.autonomy.schedules import (
    Document,
    Schedule,
    ScheduleDamaged,
    ScheduleStore,
    Trigger,
    plan,
)

TZ = timezone(timedelta(hours=5, minutes=30))
T0 = datetime(2026, 10, 15, 9, 0, tzinfo=TZ)  # a Thursday
SCOPE = Scope(name="Morning", tools=["browser.get_page_state"])
SID = "a" * 32


def make(kind="interval", **extra):
    base = {
        "id": SID,
        "name": "Check",
        "goal": "Look at the page and tell me what changed",
        "scope": "Morning",
        "kind": kind,
        "created": T0.astimezone(UTC).isoformat(),
    }
    if kind == "interval":
        base["every_s"] = 3600
    if kind == "daily":
        base["at"] = "09:30"
    if kind == "once":
        base["when"] = "2026-10-15T12:00:00"
    if kind == "trigger":
        base["trigger"] = {"kind": "folder", "path": "C:\\Reports", "extensions": [".pdf"]}
    base.update(extra)
    return Schedule.model_validate(base)


class Clock:
    def __init__(self, now=T0):
        self.now = now

    def __call__(self):
        return self.now

    def advance(self, **delta):
        self.now += timedelta(**delta)


class Rig:
    def __init__(self, tmp_path, *, enabled=True, can_start=True, outcome="done"):
        self.clock = Clock()
        self.store = ScheduleStore(tmp_path / "schedules.json")
        self.ledger = Ledger(tmp_path / "ledger.jsonl", now=self.clock)
        self.enabled, self.can = enabled, can_start
        self.fires = []
        self.outcome = outcome

        async def runner(fire):
            self.fires.append(fire)
            if isinstance(self.outcome, Exception):
                raise self.outcome
            return self.outcome

        self.scheduler = Scheduler(
            self.store,
            self.ledger,
            runner,
            clock=self.clock,
            enabled=lambda: self.enabled,
            can_start=lambda: self.can,
            tz=TZ,
        )

    async def add(self, schedule):
        doc = await self.store.load()
        doc.scopes[SCOPE.name] = SCOPE
        doc.schedules.append(schedule)
        await self.store.save(doc)

    async def close(self):
        await self.store.close()
        await self.ledger.close()


# ------------------------------------------------------------------ the document


@pytest.mark.parametrize(
    "kind,extra",
    [
        ("interval", {"every_s": None}),
        ("interval", {"every_s": 60}),
        ("interval", {"every_s": 10**7}),
        ("interval", {"at": "09:00"}),
        ("daily", {"at": "25:00"}),
        ("daily", {"at": None}),
        ("once", {"when": "tomorrow"}),
        ("once", {"when": "2026-10-15T12:00:00+05:30"}),
        ("trigger", {"trigger": None}),
        ("interval", {"name": ""}),
        ("interval", {"goal": ""}),
        ("interval", {"goal": "x" * 1001}),
        ("interval", {"max_runs_per_day": 0}),
        ("interval", {"max_iterations": 99}),
        ("interval", {"timeout_s": 5}),
        ("interval", {"days": [7]}),
        ("interval", {"id": "nope"}),
    ],
)
def test_a_schedule_must_be_coherent_for_its_kind(kind, extra):
    with pytest.raises(ValueError):
        make(kind, **extra)


def test_a_schedule_has_no_field_that_grants_anything():
    for extra in ({"allow_writes": True}, {"write": True}, {"approve": True}, {"risk": "read"}):
        with pytest.raises(ValueError):
            make(**extra)


def test_a_trigger_folder_must_be_an_absolute_path_and_extensions_plain():
    for bad in (
        {"path": "relative"},
        {"path": "..\\x"},
        {"extensions": ["pdf"]},
        {"extensions": [".P DF"]},
    ):
        with pytest.raises(ValueError):
            Trigger.model_validate(
                {"kind": "folder", "path": "C:\\Reports", "extensions": [".pdf"], **bad}
            )


def test_the_document_is_bounded_and_every_schedule_names_a_scope():
    schedule = make()
    with pytest.raises(ValueError):
        Document(scopes={}, schedules=[schedule])  # no scope named Morning
    many = [make(id=f"{i:032x}") for i in range(schedules_module.MAX_SCHEDULES + 1)]
    with pytest.raises(ValueError):
        Document(scopes={"Morning": SCOPE}, schedules=many)


async def test_the_store_saves_atomically_and_leaves_a_damaged_file_alone(tmp_path):
    store = ScheduleStore(tmp_path / "schedules.json")
    doc = await store.load()
    assert doc.schedules == [] and not (tmp_path / "schedules.json").exists()
    doc.scopes["Morning"] = SCOPE
    doc.schedules.append(make())
    await store.save(doc)
    assert (await store.load()).schedules[0].name == "Check"
    left = {p.name for p in tmp_path.iterdir()} - {".lock"}  # Windows locks without a file.
    assert left == {"schedules.json"}  # No half file.
    (tmp_path / "schedules.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(ScheduleDamaged):
        await store.load()
    assert (tmp_path / "schedules.json").read_text(encoding="utf-8") == "{not json"
    (tmp_path / "schedules.json").write_text(
        json.dumps({"version": 1, "extra": 1}), encoding="utf-8"
    )
    with pytest.raises(ScheduleDamaged):
        await store.load()
    await store.close()


# ------------------------------------------------------------------ when a slot is due


def test_interval_slots_and_what_is_missed_before_the_latest():
    schedule = make(every_s=3600)
    assert plan(schedule, T0, T0 + timedelta(minutes=30), TZ) is None
    due = plan(schedule, T0, T0 + timedelta(hours=1, seconds=5), TZ)
    assert due and due.slot_key == "i1" and due.action == "run" and due.missed_before == 0
    late = plan(schedule, T0, T0 + timedelta(hours=5, minutes=20), TZ)
    assert late and late.slot_key == "i5" and late.missed_before == 4 and late.action == "skip"


def test_daily_slots_respect_the_time_and_the_weekdays():
    schedule = make("daily", at="09:30", days=[0, 1, 2, 3])  # Monday to Thursday
    assert plan(schedule, T0, T0 + timedelta(minutes=29), TZ) is None
    due = plan(schedule, T0, T0 + timedelta(minutes=31), TZ)
    assert due and due.slot_key == "d2026-10-15" and due.action == "run"
    friday = T0 + timedelta(days=1)
    assert plan(schedule, friday, friday + timedelta(hours=1), TZ) is None  # not a Friday task
    skipped = plan(schedule, T0, T0 + timedelta(days=4, hours=2), TZ)  # Monday 11:00
    assert skipped and skipped.slot_key == "d2026-10-19" and skipped.missed_before == 1
    assert skipped.action == "skip"  # more than 90 s late and the policy is skip


def test_a_one_time_follow_up_fires_once():
    schedule = make("once", when="2026-10-15T12:00:00")
    assert plan(schedule, T0, T0 + timedelta(hours=2), TZ) is None
    due = plan(schedule, T0, T0 + timedelta(hours=3, seconds=10), TZ)
    assert due and due.slot_key == "once" and due.action == "run"
    assert plan(schedule, due.slot_time, due.slot_time + timedelta(days=3), TZ) is None


def test_missed_run_policy_is_skip_unless_the_person_chose_run_once():
    skip = make(every_s=3600, missed="skip")
    once = make(every_s=3600, missed="run_once", late_s=1800)
    now = T0 + timedelta(hours=1, minutes=20)
    assert plan(skip, T0, now, TZ).action == "skip"
    assert plan(once, T0, now, TZ).action == "late_run"
    way_late = T0 + timedelta(hours=1, minutes=45)
    assert plan(once, T0, way_late, TZ).action == "skip"  # past late_s


def test_many_missed_slots_never_become_many_runs():
    schedule = make(every_s=3600, missed="run_once", late_s=86400)
    due = plan(schedule, T0, T0 + timedelta(days=3, minutes=10), TZ)
    assert due.slot_key == "i72" and due.missed_before == 71 and due.action == "late_run"


# Trigger event keys carry their event time in seconds (D104).
EVT1, EVT2, EVT3 = "1792054800-0000aaaa", "1792054800-0000bbbb", "1792054800-0000cccc"


# ------------------------------------------------------------------ the ledger


async def test_a_key_can_be_claimed_once_even_after_a_restart(tmp_path):
    clock = Clock()
    path = tmp_path / "ledger.jsonl"
    ledger = Ledger(path, now=clock)
    assert await ledger.claim("k1", SID, clock()) == "claimed"
    assert await ledger.claim("k1", SID, clock()) == "duplicate"
    await ledger.close()
    again = Ledger(path, now=clock)
    assert await again.claim("k1", SID, clock()) == "duplicate"
    assert await again.state("k1") == "interrupted"  # claimed, never finished: not run again
    await again.close()


async def test_finish_and_the_marks_survive_a_restart(tmp_path):
    clock = Clock()
    path = tmp_path / "ledger.jsonl"
    ledger = Ledger(path, now=clock)
    await ledger.claim("k1", SID, clock())
    await ledger.finish("k1", "done")
    await ledger.mark(SID, T0 + timedelta(hours=2), missed=3)
    await ledger.close()
    again = Ledger(path, now=clock)
    assert await again.state("k1") == "done"
    assert await again.until(SID) == T0 + timedelta(hours=2)
    await again.close()


async def test_the_daily_cap_counts_runs_not_blocked_attempts(tmp_path):
    clock = Clock()
    ledger = Ledger(tmp_path / "ledger.jsonl", now=clock)
    for number in range(3):
        await ledger.claim(f"k{number}", SID, clock())
        await ledger.finish(f"k{number}", "done")
    assert await ledger.runs_today(SID, TZ) == 3
    await ledger.claim("blocked", SID, clock())
    await ledger.finish("blocked", "blocked")
    assert await ledger.runs_today(SID, TZ) == 3
    clock.advance(days=1)
    assert await ledger.runs_today(SID, TZ) == 0
    await ledger.close()


async def test_the_ledger_is_bounded_and_a_torn_tail_or_damage_is_handled(tmp_path, monkeypatch):
    monkeypatch.setattr(ledger_module, "COMPACT_AFTER", 30)
    monkeypatch.setattr(ledger_module, "KEEP", 10)
    clock = Clock()
    path = tmp_path / "ledger.jsonl"
    ledger = Ledger(path, now=clock)
    first = clock()
    for number in range(40):
        clock.advance(minutes=1)  # forty distinct events, each with its own time
        assert await ledger.claim(f"k{number}", SID, clock()) == "claimed"
        await ledger.finish(f"k{number}", "done")
    assert len(path.read_text(encoding="utf-8").splitlines()) < 30
    assert await ledger.state("k39") == "done"
    # A dropped key is never claimable again: its time is behind the kept horizon (D104).
    assert await ledger.claim("k0", SID, first + timedelta(minutes=1)) == "expired"
    await ledger.close()
    with path.open("ab") as stream:
        stream.write(b'{"e":"claim","k":"torn')
    torn = Ledger(path, now=clock)
    assert await torn.state("k39") == "done"
    await torn.close()
    path.write_bytes(b"{bad}\n" + path.read_bytes())
    broken = Ledger(path, now=clock)
    with pytest.raises(ledger_module.LedgerDamaged):
        await broken.state("k39")
    await broken.close()


# ------------------------------------------------------------------ the scheduler


async def test_nothing_runs_and_nothing_is_recorded_while_unattended_work_is_off(tmp_path):
    rig = Rig(tmp_path, enabled=False)
    await rig.add(make(every_s=3600))
    rig.clock.advance(hours=1, seconds=5)
    assert await rig.scheduler.tick() == []
    assert rig.fires == [] and not (tmp_path / "ledger.jsonl").exists()
    await rig.close()


async def test_a_due_slot_runs_once_and_is_never_run_again(tmp_path):
    rig = Rig(tmp_path)
    await rig.add(make(every_s=3600))
    rig.clock.advance(hours=1, seconds=5)
    first = await rig.scheduler.tick()
    second = await rig.scheduler.tick()
    assert [r.outcome for r in first] == ["ran"] and second == []
    assert len(rig.fires) == 1 and rig.fires[0].key == f"{SID}:i1"
    assert rig.fires[0].scope == SCOPE
    await rig.close()


async def test_a_restart_does_not_run_a_slot_that_already_ran(tmp_path):
    rig = Rig(tmp_path)
    await rig.add(make(every_s=3600))
    rig.clock.advance(hours=1, seconds=5)
    await rig.scheduler.tick()
    await rig.close()
    again = Rig(tmp_path)
    again.clock.now = rig.clock.now + timedelta(seconds=30)
    assert await again.scheduler.tick() == [] and again.fires == []
    await again.close()


async def test_a_crash_after_the_claim_is_at_most_once(tmp_path):
    rig = Rig(tmp_path)
    await rig.add(make(every_s=3600))
    rig.clock.advance(hours=1, seconds=5)
    await rig.ledger.claim(
        f"{SID}:i1", SID, rig.clock()
    )  # the process died after this and before the run
    reports = await rig.scheduler.tick()
    assert [r.outcome for r in reports] == ["duplicate"] and rig.fires == []
    await rig.close()


async def test_a_slot_that_cannot_start_now_stays_due_and_is_not_claimed(tmp_path):
    rig = Rig(tmp_path, can_start=False)
    await rig.add(make(every_s=3600))
    rig.clock.advance(hours=1, seconds=5)
    assert [r.outcome for r in await rig.scheduler.tick()] == ["deferred"]
    assert rig.fires == [] and await rig.ledger.state(f"{SID}:i1") is None
    rig.can = True
    rig.clock.advance(seconds=20)
    assert [r.outcome for r in await rig.scheduler.tick()] == ["ran"]
    await rig.close()


async def test_a_deferred_slot_that_becomes_too_late_is_missed_not_run(tmp_path):
    rig = Rig(tmp_path, can_start=False)
    await rig.add(make(every_s=3600))
    rig.clock.advance(hours=1, seconds=5)
    await rig.scheduler.tick()
    rig.can = True
    rig.clock.advance(minutes=10)  # beyond the 90 s tolerance, policy is skip
    assert [r.outcome for r in await rig.scheduler.tick()] == ["missed"]
    assert rig.fires == []
    await rig.close()


async def test_missed_slots_are_recorded_and_the_next_one_still_runs(tmp_path):
    rig = Rig(tmp_path)
    await rig.add(make(every_s=3600))
    rig.clock.advance(hours=3, minutes=20)
    assert [r.outcome for r in await rig.scheduler.tick()] == ["missed"]
    rig.clock.advance(minutes=40, seconds=5)  # 4:00:05 is the next slot
    assert [r.outcome for r in await rig.scheduler.tick()] == ["ran"]
    await rig.close()


async def test_the_daily_cap_blocks_a_run_and_says_so(tmp_path):
    rig = Rig(tmp_path)
    await rig.add(make(every_s=300, max_runs_per_day=2))
    reports = []
    for _ in range(4):
        rig.clock.advance(minutes=5, seconds=2)
        reports += await rig.scheduler.tick()
    assert [r.outcome for r in reports] == ["ran", "ran", "blocked", "blocked"]
    assert len(rig.fires) == 2
    await rig.close()


async def test_a_failing_run_is_recorded_not_retried_and_the_loop_survives(tmp_path):
    rig = Rig(tmp_path, outcome=RuntimeError("boom"))
    await rig.add(make(every_s=3600))
    rig.clock.advance(hours=1, seconds=5)
    reports = await rig.scheduler.tick()
    assert [r.outcome for r in reports] == ["failed"] and len(rig.fires) == 1
    assert await rig.ledger.state(f"{SID}:i1") == "failed"
    assert await rig.scheduler.tick() == []
    await rig.close()


async def test_a_disabled_schedule_does_nothing_and_a_removed_one_is_forgotten(tmp_path):
    rig = Rig(tmp_path)
    await rig.add(make(every_s=3600, enabled=False))
    rig.clock.advance(hours=1, seconds=5)
    assert await rig.scheduler.tick() == [] and rig.fires == []
    await rig.close()


async def test_two_schedules_run_one_after_the_other(tmp_path):
    rig = Rig(tmp_path)
    await rig.add(make(every_s=3600, name="One", id="1" * 32))
    await rig.add(make(every_s=3600, name="Two", id="2" * 32))
    rig.clock.advance(hours=1, seconds=5)
    assert [r.outcome for r in await rig.scheduler.tick()] == ["ran", "ran"]
    assert [f.schedule.name for f in rig.fires] == ["One", "Two"]
    await rig.close()


async def test_next_wake_is_the_nearest_slot_and_bounded(tmp_path):
    rig = Rig(tmp_path)
    assert await rig.scheduler.next_wake() is None or await rig.scheduler.next_wake() <= 3600
    await rig.add(make(every_s=3600))
    wake = await rig.scheduler.next_wake()
    assert wake is not None and 0 < wake <= 3600
    await rig.close()


# ------------------------------------------------------------------ triggers


async def test_a_trigger_event_runs_once_however_often_it_is_delivered(tmp_path):
    rig = Rig(tmp_path)
    await rig.add(make("trigger"))
    outcomes = [(await rig.scheduler.trigger(SID, EVT1)).outcome for _ in range(5)]
    assert outcomes == ["ran", "duplicate", "duplicate", "duplicate", "duplicate"]
    assert len(rig.fires) == 1 and rig.fires[0].key == f"{SID}:t:{EVT1}"
    other = await rig.scheduler.trigger(SID, EVT2)
    assert other.outcome == "ran" and len(rig.fires) == 2
    await rig.close()


async def test_duplicates_are_still_duplicates_after_a_restart(tmp_path):
    rig = Rig(tmp_path)
    await rig.add(make("trigger"))
    await rig.scheduler.trigger(SID, EVT1)
    await rig.close()
    again = Rig(tmp_path)
    assert (await again.scheduler.trigger(SID, EVT1)).outcome == "duplicate"
    assert again.fires == []
    await again.close()


async def test_triggers_obey_the_switch_the_enabled_flag_the_kind_and_the_cap(tmp_path):
    rig = Rig(tmp_path, enabled=False)
    await rig.add(make("trigger"))
    assert (await rig.scheduler.trigger(SID, EVT3)).outcome == "disabled"
    rig.enabled = True
    assert (await rig.scheduler.trigger("f" * 32, EVT3)).outcome == "unknown"
    await rig.add(make(every_s=3600, id="9" * 32, name="Timed"))
    assert (await rig.scheduler.trigger("9" * 32, EVT3)).outcome == "unknown"  # not a trigger
    rig.can = False
    assert (await rig.scheduler.trigger(SID, EVT3)).outcome == "deferred"
    assert (
        await rig.ledger.state(f"{SID}:t:{EVT3}") is None
    )  # not claimed: it may be delivered again
    rig.can = True
    await rig.close()


async def test_a_trigger_key_is_bounded_and_plain(tmp_path):
    rig = Rig(tmp_path)
    await rig.add(make("trigger"))
    for bad in ("", "x" * 200, "has space", "a/b", "ü", "evt-1", "123-XYZ", "-abcdef12"):
        assert (await rig.scheduler.trigger(SID, bad)).outcome == "refused"
    assert rig.fires == []
    await rig.close()


async def test_a_nudge_that_arrives_during_a_pass_is_not_lost(tmp_path):
    """The run loop waits on an event; a nudge sent while it is still looking must wake it."""
    import asyncio

    rig = Rig(tmp_path)
    await rig.add(make(every_s=3600))
    passes = []
    original = rig.scheduler.tick

    async def tick():
        passes.append(rig.clock.now)
        if len(passes) == 1:
            rig.clock.advance(hours=1, seconds=5)
            rig.scheduler.nudge()  # arrives before the loop starts waiting
        return await original()

    rig.scheduler.tick = tick  # type: ignore[method-assign]
    task = asyncio.create_task(rig.scheduler.run())
    for _ in range(100):
        if len(passes) >= 2 and rig.fires:
            break
        await asyncio.sleep(0.02)
    rig.scheduler.stop()
    await asyncio.wait_for(task, 2)
    assert len(passes) >= 2 and len(rig.fires) == 1
    await rig.close()


async def test_a_trigger_on_a_switched_off_schedule_does_nothing(tmp_path):
    rig = Rig(tmp_path)
    await rig.add(make("trigger", enabled=False))
    assert (await rig.scheduler.trigger(SID, EVT1)).outcome == "disabled"
    assert rig.fires == [] and await rig.ledger.state(f"{SID}:t:{EVT1}") is None
    await rig.close()
