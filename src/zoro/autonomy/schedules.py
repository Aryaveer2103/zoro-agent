"""7.3 Schedules (D101): what the person asked Zoro to do while they are away.

A schedule names a goal, an unattended scope (away.py: the tools the run may see, all read-only in
code) and when: every N seconds, daily at a time on chosen weekdays, once (a follow-up), or when
something happens in a folder (a trigger). It may belong to a project (6.5), in which case the
run reads that project's memory and is recorded in its history, and nothing else.

A schedule has no field that grants anything: unknown fields are refused, and the scope is a list
of tool names. Whether it ever runs is the global unattended switch (OFF by default) and the
scheduler (scheduler.py). This module is data and pure timing: `plan` says which slot is due.
"""

import math
import re
import unicodedata
from collections.abc import Callable
from datetime import UTC, datetime, time, timedelta, tzinfo
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Literal

from pydantic import Field, ValidationError, field_validator, model_validator

from zoro.autonomy.away import Scope
from zoro.autonomy.files import Busy, Closed, Worker, write_atomic
from zoro.contracts import Model

MAX_SCHEDULES = 20
MAX_SCOPES = 20
MAX_BYTES = 64 * 1024
ON_TIME_S = 90
_HHMM = re.compile(r"([01]\d|2[0-3]):([0-5]\d)")
_ID = re.compile(r"[0-9a-f]{32}")
_EXT = re.compile(r"\.[a-z0-9]{1,9}")
_LOOKBACK_DAYS = 8


class ScheduleDamaged(Exception):
    """The schedules file could not be read. It is left exactly as it is."""


class Trigger(Model):
    kind: Literal["folder"] = "folder"
    path: str = Field(min_length=3, max_length=260)
    extensions: list[str] = Field(default_factory=list, max_length=8)

    @field_validator("path")
    @classmethod
    def _absolute(cls, value: str) -> str:
        if not (PureWindowsPath(value).is_absolute() or PurePosixPath(value).is_absolute()):
            raise ValueError("A watched folder is an absolute path")
        if ".." in re.split(r"[\\/]", value) or any(not c.isprintable() for c in value):
            raise ValueError("A watched folder is a plain path")
        return value

    @field_validator("extensions")
    @classmethod
    def _plain(cls, values: list[str]) -> list[str]:
        for value in values:
            if not _EXT.fullmatch(value):
                raise ValueError("An extension looks like .pdf")
        return values


class Schedule(Model):
    id: str
    name: str = Field(min_length=1, max_length=60)
    goal: str = Field(min_length=1, max_length=1000)
    scope: str = Field(min_length=1, max_length=40)
    kind: Literal["interval", "daily", "once", "trigger"]
    every_s: int | None = Field(default=None, ge=300, le=7 * 24 * 3600)
    at: str | None = None
    days: list[int] = Field(default_factory=lambda: list(range(7)), min_length=1, max_length=7)
    when: str | None = None
    trigger: Trigger | None = None
    missed: Literal["skip", "run_once"] = "skip"
    # D182: the folder a routine may read while the window is closed, and a page that must have
    # changed since the last time before any model is asked. Both are on the person's card.
    folder: str | None = Field(default=None, min_length=1, max_length=400)
    page: str | None = Field(default=None, min_length=8, max_length=400)
    late_s: int = Field(default=3600, ge=60, le=86400)
    max_runs_per_day: int = Field(default=6, ge=1, le=48)
    max_iterations: int = Field(default=8, ge=1, le=20)
    timeout_s: int = Field(default=120, ge=10, le=600)
    project_id: str | None = Field(default=None, max_length=64)
    enabled: bool = True
    created: str

    @field_validator("id")
    @classmethod
    def _id_ok(cls, value: str) -> str:
        if not _ID.fullmatch(value):
            raise ValueError("A schedule ID is 32 lowercase hex characters")
        return value

    @field_validator("days")
    @classmethod
    def _days_ok(cls, values: list[int]) -> list[int]:
        if any(not 0 <= d <= 6 for d in values) or len(set(values)) != len(values):
            raise ValueError("Days are 0 (Monday) to 6 (Sunday)")
        return values

    @field_validator("goal", "name")
    @classmethod
    def _printable(cls, value: str) -> str:
        if any(not (c.isprintable() or c in "\n\t") for c in value):
            raise ValueError("Text must be plain")
        return value

    @field_validator("folder")
    @classmethod
    def _folder_ok(cls, value: str | None) -> str | None:
        if value is not None and (not Path(value).is_absolute() or not value.isprintable()):
            raise ValueError("A folder is a full path")
        return value

    @field_validator("page")
    @classmethod
    def _page_ok(cls, value: str | None) -> str | None:
        if value is not None and not re.fullmatch(r"https?://[^\s\"<>@]+", value):
            raise ValueError("A page is a web address without a name and password in it")
        return value

    @model_validator(mode="after")
    def _coherent(self) -> "Schedule":
        extra = {
            "interval": {"every_s"},
            "daily": {"at"},
            "once": {"when"},
            "trigger": {"trigger"},
        }
        mine = extra[self.kind]
        given = {
            "every_s": self.every_s is not None,
            "at": self.at is not None,
            "when": self.when is not None,
            "trigger": self.trigger is not None,
        }
        for name, present in given.items():
            if present != (name in mine):
                raise ValueError(
                    f"A {self.kind} schedule {'needs' if name in mine else 'has no'} {name}"
                )
        if self.at is not None and not _HHMM.fullmatch(self.at):
            raise ValueError("A daily time looks like 09:30")
        if self.when is not None:
            try:
                parsed = datetime.fromisoformat(self.when)
            except ValueError:
                raise ValueError("A one-time date looks like 2026-10-15T12:00:00") from None
            if parsed.tzinfo is not None:
                raise ValueError("A one-time date is local time, without a zone")
        try:
            datetime.fromisoformat(self.created)
        except ValueError:
            raise ValueError("created is a date and time") from None
        return self

    @property
    def anchor(self) -> datetime:
        moment = datetime.fromisoformat(self.created)
        return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def scope_key(name: str) -> str:
    """The identity of a scope name (D104): case, width and spacing do not make a new one."""
    return " ".join(unicodedata.normalize("NFKC", name).casefold().split())


class ScopeTaken(ValueError):
    """A new schedule named a scope that already exists: it would change another schedule."""


def add_schedule(doc: "Document", schedule: "Schedule", scope: Scope) -> "Document":
    """The document with one new schedule and its own new scope. A scope name that already
    exists (in any case or spacing) is refused, never overwritten, so creating one schedule can
    never widen or narrow another's tools."""
    if any(scope_key(name) == scope_key(scope.name) for name in doc.scopes):
        raise ScopeTaken("That scope name is already used; choose a new name for this scope")
    fresh = doc.model_copy(deep=True)
    fresh.scopes[scope.name] = scope
    fresh.schedules.append(schedule.model_copy(update={"scope": scope.name}))
    return Document.model_validate(fresh.model_dump())


def remove_schedule(doc: "Document", schedule_id: str) -> "Document":
    """The document without one schedule, and without its scope if no other schedule uses it."""
    fresh = doc.model_copy(deep=True)
    gone = [s for s in fresh.schedules if s.id == schedule_id]
    fresh.schedules = [s for s in fresh.schedules if s.id != schedule_id]
    used = {s.scope for s in fresh.schedules}
    for schedule in gone:
        if schedule.scope not in used:
            fresh.scopes.pop(schedule.scope, None)
    return Document.model_validate(fresh.model_dump())


class Document(Model):
    version: Literal[1] = 1
    scopes: dict[str, Scope] = Field(default_factory=dict)
    schedules: list[Schedule] = Field(default_factory=list)

    @model_validator(mode="after")
    def _linked(self) -> "Document":
        if len(self.schedules) > MAX_SCHEDULES or len(self.scopes) > MAX_SCOPES:
            raise ValueError("Too many schedules or scopes")
        for name, scope in self.scopes.items():
            if name != scope.name:
                raise ValueError("A scope is stored under its own name")
        if len({scope_key(name) for name in self.scopes}) != len(self.scopes):
            raise ValueError("Scope names are unique, whatever their case or spacing")
        ids = [s.id for s in self.schedules]
        if len(set(ids)) != len(ids) or len({s.name.casefold() for s in self.schedules}) != len(
            ids
        ):
            raise ValueError("Schedule IDs and names are unique")
        for schedule in self.schedules:
            if schedule.scope not in self.scopes:
                raise ValueError("A schedule names a scope that does not exist")
        return self


class ScheduleStore:
    def __init__(self, path: Path):
        self.path = path
        self._worker = Worker("zoro-schedules", path.with_name(".lock"))

    async def load(self) -> Document:
        def job() -> Document:
            if not self.path.exists():
                return Document()
            try:
                if self.path.stat().st_size > MAX_BYTES:
                    raise ValueError("too large")
                from zoro.storage import read_document

                return Document.model_validate(read_document(self.path, MAX_BYTES))
            except (OSError, ValueError, ValidationError, RecursionError) as exc:
                from zoro.storage import FormatRefused

                if isinstance(exc, FormatRefused):
                    raise ScheduleDamaged(str(exc)) from exc
                raise ScheduleDamaged(
                    "The schedules file could not be read; it was left as it is"
                ) from exc

        return await self._call(job)

    async def save(self, doc: Document) -> None:
        from zoro.storage import before_write, encoded

        data = encoded(doc.model_dump(mode="json"))
        if len(data) > MAX_BYTES:
            raise ValueError("The schedules are too large to keep")

        def write() -> None:
            before_write(self.path, limit=MAX_BYTES)
            write_atomic(self.path, data)

        await self._call(write)

    async def wipe(self) -> None:
        await self._call(lambda: self.path.unlink(missing_ok=True))

    async def _call[T](self, job: Callable[[], T]) -> T:
        try:
            return await self._worker.call(job)
        except Closed:
            raise ScheduleDamaged("The schedules are closed") from None
        except Busy:
            raise ScheduleDamaged("The schedules are busy") from None

    async def close(self) -> None:
        await self._worker.close()


# ------------------------------------------------------------------ timing (pure)


class Plan:
    """The latest due slot of one schedule and what to do about it."""

    def __init__(
        self, slot_key: str, slot_time: datetime, missed_before: int, lateness_s: float, action: str
    ):
        self.slot_key, self.slot_time = slot_key, slot_time
        self.missed_before, self.lateness_s, self.action = missed_before, lateness_s, action


def _decide(schedule: Schedule, lateness_s: float) -> str:
    if lateness_s <= ON_TIME_S:
        return "run"
    if schedule.missed == "run_once" and lateness_s <= schedule.late_s:
        return "late_run"
    return "skip"


def plan(schedule: Schedule, until: datetime, now: datetime, tz: tzinfo) -> Plan | None:
    """The newest slot after `until` that is due at `now`, or None. Earlier slots are only
    counted: a schedule never catches up with more than one run."""
    if schedule.kind == "trigger":
        return None
    latest: datetime
    key: str
    missed = 0
    if schedule.kind == "interval":
        every = schedule.every_s or 3600
        anchor = schedule.anchor
        last = math.floor((now - anchor).total_seconds() / every)
        first = max(1, math.floor((until - anchor).total_seconds() / every) + 1)
        if last < first:
            return None
        latest = anchor + timedelta(seconds=last * every)
        key, missed = f"i{last}", last - first
    elif schedule.kind == "daily":
        match = _HHMM.fullmatch(schedule.at or "")
        if match is None:
            return None
        clock = time(int(match[1]), int(match[2]))
        start = max(
            until.astimezone(tz).date(),
            (now.astimezone(tz) - timedelta(days=_LOOKBACK_DAYS)).date(),
        )
        slots: list[datetime] = []
        day = start
        while day <= now.astimezone(tz).date():
            slot = datetime.combine(day, clock, tz)
            if day.weekday() in schedule.days and until < slot <= now:
                slots.append(slot)
            day += timedelta(days=1)
        if not slots:
            return None
        latest, missed = slots[-1], len(slots) - 1
        key = f"d{latest.date().isoformat()}"
    else:
        when = datetime.fromisoformat(schedule.when or "").replace(tzinfo=tz)
        if not until < when <= now:
            return None
        latest, key = when, "once"
    lateness = (now - latest).total_seconds()
    return Plan(key, latest, missed, lateness, _decide(schedule, lateness))


def next_slot(schedule: Schedule, after: datetime, tz: tzinfo) -> datetime | None:
    """The first slot strictly after `after` (a time schedule only)."""
    if schedule.kind == "interval":
        every = schedule.every_s or 3600
        n = max(1, math.floor((after - schedule.anchor).total_seconds() / every) + 1)
        return schedule.anchor + timedelta(seconds=n * every)
    if schedule.kind == "daily":
        match = _HHMM.fullmatch(schedule.at or "")
        if match is None:
            return None
        clock = time(int(match[1]), int(match[2]))
        day = after.astimezone(tz).date()
        for _ in range(9):
            slot = datetime.combine(day, clock, tz)
            if day.weekday() in schedule.days and slot > after:
                return slot
            day += timedelta(days=1)
        return None
    if schedule.kind == "once":
        when = datetime.fromisoformat(schedule.when or "").replace(tzinfo=tz)
        return when if when > after else None
    return None
