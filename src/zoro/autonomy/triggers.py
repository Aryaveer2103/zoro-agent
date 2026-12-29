"""7.3 Triggers: a folder watch that reads names, sizes and times, never contents (D101).

A trigger schedule runs when something new appears in a folder the person named. The watch lists
the folder (one level, at most `limit` entries, no links, no sub-folders), remembers what was there
when it started so existing files are not events, and turns each new or changed file into an event
key: its modification time in whole seconds and a hash of its name, size and exact modification
time (the time fixes the key's place in the ledger's horizon, ledger.py). The key holds no file
name. The run that
follows reads the folder through its own read-only scope; the file name never goes into its goal.

An event that arrives while Zoro is busy (the person is using it) is not consumed: it waits in a
bounded deferred list and is offered again on every later look until it starts (D104). The list
holds at most MAX_DEFERRED events per watched folder (beyond that the oldest is dropped and the
drop is logged) and each waits at most DEFERRED_FOR; past that it expires and never runs late. The
ledger's claim still makes every event run at most once. The watch keeps only the folder's current
listing, never a history of deleted or changed files.

With a `remember` file (D182, the background service) the last listing is kept on disk, so a file
that came while nothing ran is still an event. Only the keys are kept: no file name.

Scanning runs on a worker thread. The poller waits for its next look with a timed wait on an event
(never a sleep loop) and has a floor of 30 s.
"""

import asyncio
import contextlib
import hashlib
import json
import os
from collections import OrderedDict
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

from zoro.autonomy.files import write_atomic
from zoro.autonomy.scheduler import Scheduler
from zoro.autonomy.schedules import ScheduleStore, Trigger
from zoro.telemetry import event

MIN_INTERVAL_S = 30.0
DEFAULT_INTERVAL_S = 60.0
LIMIT = 500
MAX_DEFERRED = 50  # per watched folder
DEFERRED_FOR = timedelta(hours=24)


class FolderWatch:
    def __init__(self, spec: Trigger, limit: int = LIMIT):
        self.spec = spec
        self.limit = limit
        self._seen: set[str] = set()
        self.truncated = False
        self.problem: str | None = None

    def _scan(self) -> set[str]:
        keys: set[str] = set()
        wanted = {e.casefold() for e in self.spec.extensions}
        self.truncated, self.problem = False, None
        try:
            with os.scandir(Path(self.spec.path)) as entries:
                for count, entry in enumerate(entries):
                    if count >= self.limit:
                        self.truncated = True
                        break
                    if not entry.is_file(follow_symlinks=False):
                        continue
                    if wanted and Path(entry.name).suffix.casefold() not in wanted:
                        continue
                    info = entry.stat(follow_symlinks=False)
                    material = f"{entry.name}|{info.st_size}|{info.st_mtime_ns}"
                    digest = hashlib.sha256(material.encode("utf-8", "replace")).hexdigest()[:24]
                    keys.add(f"{max(0, info.st_mtime_ns // 1_000_000_000)}-{digest}")
        except OSError:
            self.problem = "The folder could not be read"
        return keys

    def baseline(self) -> None:
        self._seen = self._scan()

    def poll(self) -> list[str]:
        """Event keys of files that are new or changed since the last look. Only the current
        listing is kept (at most `limit` keys): a file that was deleted is forgotten here, and the
        ledger, not this set, stops it from running twice."""
        now = self._scan()
        if self.problem is not None:
            return []  # An unreadable folder keeps the last listing; nothing is an event.
        new = sorted(now - self._seen)
        self._seen = now
        return new


class TriggerPoller:
    def __init__(
        self,
        scheduler: Scheduler,
        store: ScheduleStore,
        *,
        enabled: Callable[[], bool],
        interval_s: float = DEFAULT_INTERVAL_S,
        now: Callable[[], datetime] | None = None,
        remember: Path | None = None,
    ):
        self._remember = remember
        self._scheduler, self._store, self._enabled = scheduler, store, enabled
        self.interval_s = max(MIN_INTERVAL_S, interval_s)
        self._now = now or (lambda: datetime.now(UTC))
        self._watches: dict[str, FolderWatch] = {}
        # Events that could not start yet (busy), by schedule: key -> when first seen.
        self._deferred: dict[str, OrderedDict[str, datetime]] = {}
        self._stop = asyncio.Event()
        self.task: asyncio.Task[None] | None = None

    async def sync(self) -> None:
        """Start watching the trigger schedules that exist, stop watching ones that are gone."""
        if not self._enabled():
            self._watches.clear()
            self._deferred.clear()
            return
        doc = await self._store.load()
        wanted = {
            s.id: s.trigger
            for s in doc.schedules
            if s.kind == "trigger" and s.enabled and s.trigger is not None
        }
        for gone in set(self._watches) - set(wanted):
            del self._watches[gone]
            self._deferred.pop(gone, None)
        for schedule_id, spec in wanted.items():
            current = self._watches.get(schedule_id)
            if current is None or current.spec != spec:
                fresh = FolderWatch(spec)
                known = await asyncio.to_thread(self._remembered, schedule_id, spec)
                if known is None:
                    await asyncio.to_thread(fresh.baseline)
                else:
                    fresh._seen = known
                self._watches[schedule_id] = fresh
                self._deferred.pop(schedule_id, None)

    def deferred_count(self) -> int:
        return sum(len(waiting) for waiting in self._deferred.values())

    async def poll_once(self) -> int:
        """One look at every watched folder, then every event still waiting, oldest first.
        Returns how many events were started."""
        if not self._enabled():
            return 0
        await self.sync()
        started = 0
        for schedule_id, watch in list(self._watches.items()):
            waiting = self._deferred.setdefault(schedule_id, OrderedDict())
            now = self._now()
            for key in await asyncio.to_thread(watch.poll):
                waiting.setdefault(key, now)
            while len(waiting) > MAX_DEFERRED:
                waiting.popitem(last=False)
                event("trigger_dropped", schedule=schedule_id, reason="too_many_waiting")
            for key, seen in list(waiting.items()):
                if self._now() - seen > DEFERRED_FOR:
                    del waiting[key]
                    event("trigger_expired", schedule=schedule_id)
                    continue
                report = await self._scheduler.trigger(schedule_id, key)
                if report.outcome == "deferred":
                    break  # Busy: this and every later event wait for the next look.
                del waiting[key]  # Ran, duplicate, expired, failed, blocked or switched off.
                if report.outcome == "ran":
                    started += 1
            if not waiting:
                del self._deferred[schedule_id]
        if self._remember is not None:
            await asyncio.to_thread(self._keep)
        return started

    def _remembered(self, schedule_id: str, spec: Trigger) -> set[str] | None:
        """The last listing of this very folder; None: there is none, so what is there is old."""
        if self._remember is None:
            return None
        try:
            told = json.loads(self._remember.read_bytes())[schedule_id]
            same = told["spec"] == spec.model_dump(mode="json")
            return {str(k) for k in told["seen"]} if same else None
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def _keep(self) -> None:
        """An event that still waits is not kept as seen: it must come again."""
        assert self._remember is not None
        data = {
            key: {
                "spec": watch.spec.model_dump(mode="json"),
                "seen": sorted(watch._seen - set(self._deferred.get(key, ()))),
            }
            for key, watch in self._watches.items()
        }
        encoded = json.dumps(data).encode()
        with contextlib.suppress(OSError):
            if not self._remember.exists() or self._remember.read_bytes() != encoded:
                write_atomic(self._remember, encoded)

    def start(self) -> None:
        if self.task is None:
            self._stop.clear()
            self.task = asyncio.create_task(self._run())

    async def _run(self) -> None:
        while not self._stop.is_set():
            try:
                await self.poll_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                event("trigger_problem", reason=type(exc).__name__)
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self.interval_s)
            except TimeoutError:
                pass

    async def stop(self) -> None:
        self._stop.set()
        task, self.task = self.task, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
