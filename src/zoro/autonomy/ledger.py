"""7.3 The ledger of what already ran (D101): the dedup keys.

Every time slot and every trigger event has a key and an event time that the key fixes (a slot's
time; for a folder event the file's modification time, which is written into the key). Before a
run starts its key is CLAIMED, written and fsynced. So a duplicate trigger, a trigger delivered
again after a restart, two ticks of the scheduler, or a crash after the claim all end the same
way: the key is already there and nothing runs. A claimed key whose run never finished becomes
`interrupted` at the next start. It is never run again by Zoro: at most once is the rule, and the
person can run the goal themselves.

Bounded, and never by forgetting (D104). The file is compacted to at most KEEP keys. A key that is
dropped raises its schedule's HORIZON to that key's event time, and the horizon is kept on disk.
A claim whose event time is at or before the horizon is refused as `expired`, whether or not that
exact key was ever claimed: the ledger can no longer tell, so it fails closed. Hence a key that
ran is never claimable again, also after compaction and a restart; what the bound costs is that a
never-seen event older than the horizon (a file copied in with an old modification time, long
after thousands of later events) is reported as expired instead of run. The claim being written
and every key still running are always kept.

Two programs may use it (D182): the window, and a routine that the background service started. Each
looks at the file again when the other changed it, and a claim names the program that made it: it
counts as interrupted only when that program is gone.

The ledger also keeps, for each schedule, the time up to which its slots are settled (run, missed
or duplicate), so a slot is never treated as new. The file is append-only JSON lines (a torn last
line is ignored, damage elsewhere is reported and never repaired).
"""

import json
import os
from collections.abc import Callable
from datetime import UTC, datetime, tzinfo
from pathlib import Path
from typing import Any, Literal

from zoro.autonomy.files import Busy, Closed, Worker, append_line, read_lines, write_atomic
from zoro.telemetry import event

MAX_BYTES = 1024 * 1024
COMPACT_AFTER = 4000
KEEP = 1500
_FINISHED = frozenset({"done", "failed", "blocked", "interrupted"})
_RAN = frozenset({"claimed", "done", "failed", "interrupted"})
Claim = Literal["claimed", "duplicate", "expired"]


class LedgerDamaged(Exception):
    """The ledger could not be read. It is left exactly as it is."""


class LedgerClosed(Exception):
    """The ledger was closed."""


def _parse(stamp: str) -> datetime:
    moment = datetime.fromisoformat(stamp)
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def _program(pid: int) -> str | None:
    """This program and no later one with the same number."""
    try:
        with open(f"/proc/{pid}/stat", "rb") as file:
            return f"{pid}-{file.read().rsplit(b')', 1)[1].split()[19].decode()}"
    except (OSError, IndexError):
        return None


class Ledger:
    def __init__(self, path: Path, *, now: Callable[[], datetime] | None = None):
        self.path = path
        self._now = now or (lambda: datetime.now(UTC))
        self._worker = Worker("zoro-ledger", path.with_name(".lock"))
        self._keys: dict[str, dict[str, Any]] = {}
        self._until: dict[str, tuple[datetime, int]] = {}
        self._horizon: dict[str, datetime] = {}
        self._lines = 0
        self._loaded = False
        self._seen: tuple[int, int, int] | None = None  # The file as it was left here.
        self._mine: set[str] = set()  # Claims of this ledger that still run.
        self._me = _program(os.getpid()) or ""

    @property
    def worker_alive(self) -> bool:
        return self._worker.alive

    async def _call[T](self, job: Callable[[], T]) -> T:
        try:
            return await self._worker.call(job)
        except Closed:
            raise LedgerClosed("The ledger is closed") from None
        except Busy:
            raise LedgerDamaged("The ledger is busy") from None

    async def close(self) -> None:
        await self._worker.close()

    # worker side

    def _stamp(self) -> tuple[int, int, int] | None:
        try:
            info = self.path.stat()
        except FileNotFoundError:
            return None
        return info.st_ino, info.st_size, info.st_mtime_ns

    def _still_runs(self, key: str, program: str) -> bool:
        if program == self._me or not program:
            return key in self._mine  # An earlier ledger of this program is closed.
        pid = program.split("-")[0]
        return pid.isdigit() and _program(int(pid)) == program

    def _load(self) -> None:
        if self._loaded and self._stamp() == self._seen:
            return
        try:
            records, _ = read_lines(self.path, MAX_BYTES)
        except (ValueError, OSError) as exc:
            from zoro.storage import FormatRefused

            if isinstance(exc, FormatRefused):
                raise LedgerDamaged(str(exc)) from exc
            raise LedgerDamaged("The ledger could not be read; it was left as it is") from exc
        keys: dict[str, dict[str, Any]] = {}
        until: dict[str, tuple[datetime, int]] = {}
        horizon: dict[str, datetime] = {}
        try:
            for record in records:
                kind = record.get("e")
                if kind == "claim":
                    claimed = _parse(str(record["t"]))
                    keys[str(record["k"])] = {
                        "state": "claimed",
                        "schedule": str(record["s"]),
                        "time": claimed,
                        # A record without an event time: its claim time is the safe stand-in
                        # (never earlier than the event, so a horizon from it only refuses more).
                        "event": _parse(str(record["et"])) if "et" in record else claimed,
                        "program": str(record.get("p", "")),
                    }
                elif kind == "finish":
                    entry = keys.get(str(record["k"]))
                    if entry is not None and record.get("state") in _FINISHED:
                        entry["state"] = record["state"]
                elif kind == "mark":
                    moment = _parse(str(record["until"]))
                    old = until.get(str(record["s"]))
                    if old is None or moment >= old[0]:
                        until[str(record["s"])] = (moment, int(record.get("missed", 0)))
                elif kind == "horizon":
                    moment = _parse(str(record["t"]))
                    schedule = str(record["s"])
                    horizon[schedule] = max(moment, horizon.get(schedule, moment))
                else:
                    raise ValueError("unknown record")
        except (KeyError, ValueError, TypeError) as exc:
            raise LedgerDamaged("The ledger could not be read; it was left as it is") from exc
        self._keys, self._until, self._horizon = keys, until, horizon
        self._lines, self._loaded = len(records), True
        for key, entry in keys.items():
            if entry["state"] == "claimed" and not self._still_runs(key, entry["program"]):
                entry["state"] = "interrupted"  # Claimed, never finished: never run again.
                self._append({"e": "finish", "k": key, "state": "interrupted"})
        self._seen = self._stamp()

    def _append(self, record: dict[str, Any]) -> None:
        append_line(self.path, record, MAX_BYTES)
        self._lines += 1
        if self._lines > COMPACT_AFTER:
            try:
                self._compact()
            except OSError as exc:  # The appended record is durable; the file only stays long.
                event("ledger_problem", reason=type(exc).__name__)
        self._seen = self._stamp()

    def _compact(self) -> None:
        """Keep every running key and the newest by event time, up to KEEP. Each dropped key
        raises its schedule's horizon to its event time, so it can never be claimed again."""
        running = [(k, e) for k, e in self._keys.items() if e["state"] == "claimed"]
        rest = sorted(
            ((k, e) for k, e in self._keys.items() if e["state"] != "claimed"),
            key=lambda item: (item[1]["event"], item[1]["time"]),
        )
        cut = max(0, len(rest) - max(0, KEEP - len(running)))
        horizon = dict(self._horizon)
        for _, entry in rest[:cut]:
            schedule = entry["schedule"]
            horizon[schedule] = max(entry["event"], horizon.get(schedule, entry["event"]))
        ordered = sorted([*rest[cut:], *running], key=lambda item: item[1]["time"])
        lines: list[str] = [
            json.dumps(
                {"e": "horizon", "s": schedule, "t": moment.isoformat()}, separators=(",", ":")
            )
            for schedule, moment in horizon.items()
        ]
        for key, entry in ordered:
            lines.append(
                json.dumps(
                    {
                        "e": "claim",
                        "k": key,
                        "s": entry["schedule"],
                        "t": entry["time"].isoformat(),
                        "et": entry["event"].isoformat(),
                        "p": entry.get("program", ""),
                    },
                    separators=(",", ":"),
                )
            )
            if entry["state"] != "claimed":
                lines.append(
                    json.dumps(
                        {"e": "finish", "k": key, "state": entry["state"]}, separators=(",", ":")
                    )
                )
        for schedule, (moment, missed) in self._until.items():
            lines.append(
                json.dumps(
                    {"e": "mark", "s": schedule, "until": moment.isoformat(), "missed": missed},
                    separators=(",", ":"),
                )
            )
        from zoro.storage import before_write, record

        before_write(self.path, lines=True, limit=MAX_BYTES)
        stamped = [json.dumps(record(json.loads(line)), separators=(",", ":")) for line in lines]
        write_atomic(self.path, ("\n".join(stamped) + "\n").encode())
        self._keys, self._horizon, self._lines = dict(ordered), horizon, len(lines)

    # api

    async def claim(self, key: str, schedule_id: str, event_time: datetime) -> Claim:
        """`claimed` (durable before it returns; the run may start), `duplicate` (this key was
        claimed before) or `expired` (its event time is at or before the schedule's horizon:
        the ledger can no longer tell whether it ran, so it does not run)."""
        if event_time.tzinfo is None:
            raise ValueError("An event time has a time zone")

        def job() -> Claim:
            self._load()
            if key in self._keys:
                return "duplicate"
            horizon = self._horizon.get(schedule_id)
            if horizon is not None and event_time <= horizon:
                return "expired"
            moment = self._now()
            # In memory first, so a compaction this very append triggers keeps it (it runs).
            self._keys[key] = {
                "state": "claimed",
                "schedule": schedule_id,
                "time": moment,
                "event": event_time,
                "program": self._me,
            }
            self._mine.add(key)
            try:
                self._append(
                    {
                        "e": "claim",
                        "k": key,
                        "s": schedule_id,
                        "t": moment.isoformat(),
                        "et": event_time.isoformat(),
                        "p": self._me,
                    }
                )
            except BaseException:
                self._keys.pop(key, None)
                self._mine.discard(key)
                raise
            return "claimed"

        return await self._call(job)

    async def finish(self, key: str, state: str) -> None:
        if state not in _FINISHED:
            raise ValueError("A run finishes as done, failed, blocked or interrupted")

        def job() -> None:
            self._load()
            entry = self._keys.get(key)
            if entry is None:
                raise KeyError(key)
            self._append({"e": "finish", "k": key, "state": state})
            entry["state"] = state
            self._mine.discard(key)

        await self._call(job)

    async def state(self, key: str) -> str | None:
        def job() -> str | None:
            self._load()
            entry = self._keys.get(key)
            return entry["state"] if entry is not None else None

        return await self._call(job)

    async def mark(self, schedule_id: str, until: datetime, missed: int = 0) -> None:
        """Every slot of this schedule up to `until` is settled."""

        def job() -> None:
            self._load()
            self._append(
                {"e": "mark", "s": schedule_id, "until": until.isoformat(), "missed": missed}
            )
            self._until[schedule_id] = (until, missed)

        await self._call(job)

    async def until(self, schedule_id: str) -> datetime | None:
        def job() -> datetime | None:
            self._load()
            found = self._until.get(schedule_id)
            return found[0] if found is not None else None

        return await self._call(job)

    async def runs_today(self, schedule_id: str, tz: tzinfo) -> int:
        """Runs started today (local date) that count toward the cap; blocked ones do not."""

        def job() -> int:
            self._load()
            today = self._now().astimezone(tz).date()
            return sum(
                1
                for entry in self._keys.values()
                if entry["schedule"] == schedule_id
                and entry["state"] in _RAN
                and entry["time"].astimezone(tz).date() == today
            )

        return await self._call(job)

    async def wipe(self) -> None:
        def job() -> None:
            self.path.unlink(missing_ok=True)
            self._keys, self._until, self._horizon = {}, {}, {}
            self._lines, self._loaded, self._seen = 0, True, None

        await self._call(job)
