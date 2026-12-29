"""7.3 The scheduler (D101): decides, at most once per key, whether an unattended run starts.

It is a pure decision loop around three things it is given: the schedules (schedules.py), the
ledger of dedup keys (ledger.py) and a `runner` that performs one run (the host builds an away
run: read-only in code, away.py). It never runs anything itself, it holds no authority, and it is
OFF unless the host's `enabled()` says the person turned unattended work on: while it is off it
reads nothing, claims nothing and records nothing.

For one tick, per enabled schedule: plan the newest due slot; a slot too late to run (the
missed-run policy) is recorded as missed and not run; a slot that cannot start now because the
person is using Zoro stays due and unclaimed; otherwise the key is claimed (a duplicate ends here),
the daily cap is checked, the slot is marked settled and only then does the run start. A failing
run is recorded and never retried.
"""

import asyncio
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, tzinfo

from zoro.autonomy.away import Scope
from zoro.autonomy.health import Health
from zoro.autonomy.ledger import Ledger
from zoro.autonomy.schedules import Schedule, ScheduleStore, next_slot, plan
from zoro.telemetry import event

# A trigger event key is `<event time in whole seconds since 1970>-<hex digest>`: the
# time is part of the key, so the same key always has the same event time (ledger.py).
_EVENT_KEY = re.compile(r"(\d{1,11})-([0-9a-f]{8,64})")
MAX_WAIT_S = 3600.0
MIN_WAIT_S = 1.0


@dataclass(frozen=True)
class Fire:
    """One run the scheduler decided on. It carries a schedule and its scope, nothing else."""

    schedule: Schedule
    scope: Scope
    key: str
    slot: str
    late: bool = False
    trigger_key: str | None = None
    event_time: datetime | None = None


@dataclass(frozen=True)
class Report:
    schedule_id: str
    key: str
    # ran | failed | missed | duplicate | expired | deferred | blocked | disabled | unknown
    # | refused
    outcome: str


Runner = Callable[[Fire], Awaitable[str]]


class Scheduler:
    def __init__(
        self,
        store: ScheduleStore,
        ledger: Ledger,
        runner: Runner,
        *,
        clock: Callable[[], datetime],
        enabled: Callable[[], bool],
        can_start: Callable[[], bool],
        tz: tzinfo | None = None,
        health: Health | None = None,
    ):
        self._store, self._ledger, self._runner = store, ledger, runner
        self._clock, self._enabled, self._can_start = clock, enabled, can_start
        self._health = health  # D210: room on the disk, and who is told why nothing ran.
        self._tz = tz or datetime.now().astimezone().tzinfo or UTC
        self._wake = asyncio.Event()
        self._stop = False

    def nudge(self) -> None:
        """Something changed (a task ended, a schedule was added, the switch moved): look again."""
        self._wake.set()

    def stop(self) -> None:
        self._stop = True
        self._wake.set()

    # decisions

    async def tick(self) -> list[Report]:
        if not self._enabled():
            return []
        doc = await self._store.load()
        reports: list[Report] = []
        for schedule in sorted(doc.schedules, key=lambda s: (s.name.casefold(), s.id)):
            if not schedule.enabled or schedule.kind == "trigger":
                continue
            now = self._clock()
            until = await self._ledger.until(schedule.id) or schedule.anchor
            due = plan(schedule, until, now, self._tz)
            if due is None:
                continue
            key = f"{schedule.id}:{due.slot_key}"
            if due.action == "skip":
                await self._ledger.mark(schedule.id, due.slot_time, due.missed_before + 1)
                if self._health is not None:
                    self._health.missed(schedule, due.slot_time, due.missed_before + 1)
                reports.append(Report(schedule.id, key, "missed"))
                continue
            if not self._can_start():
                reports.append(Report(schedule.id, key, "deferred"))
                continue
            if self._pauses(schedule, due.slot_time):  # Not claimed: it may still run later.
                reports.append(Report(schedule.id, key, "deferred"))
                continue
            fire = Fire(
                schedule,
                doc.scopes[schedule.scope],
                key,
                due.slot_key,
                due.action == "late_run",
                event_time=due.slot_time,
            )
            reports.append(
                await self._start(fire, settle_until=due.slot_time, missed=due.missed_before)
            )
        return reports

    async def trigger(self, schedule_id: str, event_key: str) -> Report:
        """A trigger event arrived (a new file, say). Delivering the same event again is a no-op."""
        if not self._enabled():
            return Report(schedule_id, "", "disabled")
        matched = _EVENT_KEY.fullmatch(event_key)
        if matched is None:
            return Report(schedule_id, "", "refused")
        at = datetime.fromtimestamp(int(matched[1]), UTC)
        doc = await self._store.load()
        found = next((s for s in doc.schedules if s.id == schedule_id), None)
        if found is None or found.kind != "trigger":
            return Report(schedule_id, "", "unknown")
        key = f"{schedule_id}:t:{event_key}"
        if not found.enabled:
            return Report(schedule_id, key, "disabled")
        if not self._can_start():
            return Report(schedule_id, key, "deferred")  # Not claimed: it may be delivered again.
        if self._pauses(found, at):
            return Report(schedule_id, key, "deferred")
        fire = Fire(
            found,
            doc.scopes[found.scope],
            key,
            f"t:{event_key}",
            trigger_key=event_key,
            event_time=at,
        )
        return await self._start(fire, settle_until=None, missed=0)

    def _pauses(self, schedule: Schedule, slot: datetime) -> bool:
        why = self._health.problem() if self._health is not None else None
        if self._health is None or why is None:
            return False
        self._health.paused(schedule, slot, why)
        return True

    async def _start(self, fire: Fire, *, settle_until: datetime | None, missed: int) -> Report:
        schedule = fire.schedule
        claim = await self._ledger.claim(
            fire.key, schedule.id, fire.event_time or settle_until or self._clock()
        )
        if claim != "claimed":
            if settle_until is not None:
                await self._ledger.mark(schedule.id, settle_until, missed)
            if claim == "expired":
                event("schedule_expired", schedule=schedule.id)
            return Report(schedule.id, fire.key, claim)
        if await self._ledger.runs_today(schedule.id, self._tz) > schedule.max_runs_per_day:
            await self._ledger.finish(fire.key, "blocked")
            if settle_until is not None:
                await self._ledger.mark(schedule.id, settle_until, missed)
            return Report(schedule.id, fire.key, "blocked")
        if settle_until is not None:
            await self._ledger.mark(schedule.id, settle_until, missed)
        try:
            outcome = await self._runner(fire)
        except asyncio.CancelledError:
            await asyncio.shield(self._ledger.finish(fire.key, "interrupted"))
            raise
        except Exception as exc:
            event("schedule_failed", schedule=schedule.id, reason=type(exc).__name__)
            await self._ledger.finish(fire.key, "failed")
            return Report(schedule.id, fire.key, "failed")
        await self._ledger.finish(fire.key, "done" if outcome == "done" else "failed")
        return Report(schedule.id, fire.key, "ran" if outcome == "done" else "failed")

    async def next_wake(self) -> float | None:
        """Seconds until the nearest time slot of any enabled schedule, within one hour."""
        soonest = await self.next_slot()
        if soonest is None:
            return None
        return min(MAX_WAIT_S, max(MIN_WAIT_S, (soonest - self._clock()).total_seconds()))

    async def next_slot(self) -> datetime | None:
        if not self._enabled():
            return None
        doc = await self._store.load()
        now = self._clock()
        soonest: datetime | None = None
        for schedule in doc.schedules:
            if not schedule.enabled:
                continue
            until = await self._ledger.until(schedule.id) or schedule.anchor
            slot = next_slot(schedule, max(until, now - timedelta(seconds=1)), self._tz)
            if slot is not None and (soonest is None or slot < soonest):
                soonest = slot
        return soonest

    async def run(self) -> None:
        """Tick, then wait for the next slot or a nudge. Awaits an event with a timeout, never
        sleeps in a loop."""
        while not self._stop:
            # Clear before looking: a nudge that arrives while this pass is running is kept, so
            # the wait below ends at once and the pass is repeated (no lost wake-up).
            self._wake.clear()
            try:
                await self.tick()
                wait = await self.next_wake()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                event("scheduler_problem", reason=type(exc).__name__)
                wait = MAX_WAIT_S
            if self._stop:
                break
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=wait or MAX_WAIT_S)
            except TimeoutError:
                pass
