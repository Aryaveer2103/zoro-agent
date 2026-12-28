"""7.4 Observation mode, "watch and help" (rule 26, D102).

Observation is opt-in for one session, visibly indicated, pausable, and limited to the few places
the person named: some folders (new file names) and some applications (that they came to the
front). It records nothing else, only in memory (nothing is written to disk, nothing survives the
session), and everything it records can be read and cleared. It never acts: suggestions built from
it (suggest.py) are sentences and a goal the person may choose to type, and any task that follows
goes through the normal approval path.

`Observer.accept` is the one choke point. Every source feeds it, and it alone decides what is kept:
a record outside the named places, or any record while paused or off, is dropped before it is
stored or logged. While paused the sources are not even read.

The sources themselves filter by scope before they keep anything (D104): the program source never
holds the name of a program outside the scope, not even as "the one in front last time", and the
folder source keeps only each named folder's current listing, never a history of deleted or
changed files. Records expire inside the store (age and count), not only when they are read.
"""

import asyncio
import ntpath
import os
import re
import unicodedata
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from pydantic import Field, field_validator, model_validator

from zoro.contracts import Model
from zoro.memory import privacy
from zoro.policy.approvals import _DIRECTION
from zoro.telemetry import event

MAX_RECORDS = 500
MAX_AGE = timedelta(hours=24)
NAME_CHARS = 80
MIN_INTERVAL_S = 2.0
DEFAULT_INTERVAL_S = 5.0
FOLDER_LIMIT = 500
_APP = re.compile(r"[a-z0-9][a-z0-9 _.-]{0,59}\.exe")


class ObserveRefused(Exception):
    """A request that makes no sense in the current state."""


class ObserveScope(Model):
    """The places the person named. Nothing outside them is ever recorded."""

    folders: list[str] = Field(default_factory=list, max_length=5)
    apps: list[str] = Field(default_factory=list, max_length=10)

    @field_validator("folders")
    @classmethod
    def _folders(cls, values: list[str]) -> list[str]:
        for value in values:
            if not ntpath.isabs(value) or any(not c.isprintable() for c in value):
                raise ValueError("A watched folder is an absolute path")
            if ".." in re.split(r"[\\/]", value):
                raise ValueError("A watched folder is a plain path")
            drive, rest = ntpath.splitdrive(value)
            if not rest.strip("\\/"):
                raise ValueError("A whole drive is too broad to watch")
        return values

    @field_validator("apps")
    @classmethod
    def _apps(cls, values: list[str]) -> list[str]:
        for value in values:
            if not _APP.fullmatch(value):
                raise ValueError("An app is its program name in lowercase, such as excel.exe")
        return values

    @model_validator(mode="after")
    def _something(self) -> "ObserveScope":
        if not self.folders and not self.apps:
            raise ValueError("Name at least one folder or app to watch")
        return self


def norm(path: str) -> str:
    return ntpath.normcase(ntpath.normpath(path))


def label(path: str) -> str:
    return ntpath.basename(ntpath.normpath(path)) or path


def _plain(text: str, limit: int) -> str:
    kept = "".join(
        c
        for c in text
        if c not in _DIRECTION and (c.isspace() or unicodedata.category(c)[0] != "C")
    )
    return privacy.clip(privacy.redact(" ".join(kept.split()))[0], limit)


@dataclass(frozen=True)
class Seen:
    kind: str  # file | app
    source: str  # the watched folder's name, or "" for an app
    name: str
    at: datetime


class Observer:
    """The record of what was seen in scope, in memory only."""

    def __init__(self, *, now: Callable[[], datetime] | None = None):
        self._now = now or (lambda: datetime.now(UTC))
        self.state = "off"  # off | on | paused
        self.scope: ObserveScope | None = None
        self._seen: deque[Seen] = deque(maxlen=MAX_RECORDS)
        self._folders: dict[str, str] = {}
        self._apps: frozenset[str] = frozenset()
        self.listeners: list[Callable[[Seen], object]] = []

    # session

    def start(self, scope: ObserveScope) -> None:
        if self.state != "off":
            raise ObserveRefused("Watching is already on")
        self.scope = scope
        self._folders = {norm(f): label(f) for f in scope.folders}
        self._apps = frozenset(a.casefold() for a in scope.apps)
        self._seen.clear()
        self.state = "on"
        event("observation", state="on", folders=len(scope.folders), apps=len(scope.apps))

    def pause(self) -> None:
        if self.state == "on":
            self.state = "paused"
            event("observation", state="paused")

    def resume(self) -> None:
        if self.state == "paused":
            self.state = "on"
            event("observation", state="on")

    def stop(self) -> None:
        """Off, and everything that was recorded is gone."""
        if self.state != "off":
            event("observation", state="off")
        self.state, self.scope = "off", None
        self._folders, self._apps = {}, frozenset()
        self._seen.clear()

    # the choke point

    def accept(self, kind: str, source: str, name: str) -> bool:
        if self.state != "on":
            return False
        if kind == "file":
            folder = self._folders.get(norm(source)) if source else None
            if folder is None or not name or name in (".", "..") or any(c in name for c in "\\/:"):
                return False
            seen = Seen("file", folder, _plain(name, NAME_CHARS), self._now())
        elif kind == "app":
            if name.casefold() not in self._apps:
                return False
            seen = Seen("app", "", name.casefold(), self._now())
        else:
            return False
        if not seen.name:
            return False
        self._expire()
        self._seen.append(seen)
        for listener in list(self.listeners):
            listener(seen)
        return True

    # reading

    def _expire(self) -> None:
        cutoff = self._now() - MAX_AGE
        while self._seen and self._seen[0].at < cutoff:
            self._seen.popleft()

    def records(self) -> list[Seen]:
        self._expire()
        return list(self._seen)

    def clear(self) -> int:
        count = len(self._seen)
        self._seen.clear()
        return count

    def view(self) -> dict[str, Any]:
        if self.state == "off" or self.scope is None:
            return {"state": "off", "places": [], "count": 0}
        places = [label(f) for f in self.scope.folders] + list(self.scope.apps)
        return {"state": self.state, "places": places, "count": len(self.records())}


# ------------------------------------------------------------------ sources


class FolderSource:
    """New file names in the named folders: one level, names only, no contents, no links."""

    def __init__(self, folders: list[str], limit: int = FOLDER_LIMIT):
        self.folders, self.limit = list(folders), limit
        self._known: dict[str, set[tuple[str, int, int]]] = {}

    def _scan(self, folder: str) -> set[tuple[str, int, int]]:
        found: set[tuple[str, int, int]] = set()
        try:
            with os.scandir(Path(folder)) as entries:
                for count, entry in enumerate(entries):
                    if count >= self.limit:
                        break
                    if entry.is_file(follow_symlinks=False):
                        info = entry.stat(follow_symlinks=False)
                        found.add((entry.name, info.st_size, info.st_mtime_ns))
        except OSError:
            pass
        return found

    def baseline(self) -> None:
        self._known = {folder: self._scan(folder) for folder in self.folders}

    def poll(self) -> list[tuple[str, str]]:
        """Names new or changed since the last look. Only the current listing of each named
        folder is kept (at most `limit` entries each)."""
        out: list[tuple[str, str]] = []
        for folder in self.folders:
            now = self._scan(folder)
            new = now - self._known.get(folder, set())
            self._known[folder] = now
            out += [(folder, name) for name, _, _ in sorted(new)]
        return out

    def events(self) -> list[tuple[str, str, str]]:
        return [("file", folder, name) for folder, name in self.poll()]


class AppSource:
    """A scoped application coming to the front. The process name only: no title, no content."""

    def __init__(self, foreground: Callable[[], str | None], apps: list[str]):
        self._foreground = foreground
        self._apps = {a.casefold() for a in apps}
        self._last: str | None = None  # an in-scope name, or None for "anything else"

    def baseline(self) -> None:
        self._last = None

    def poll(self) -> list[str]:
        found = self._foreground()
        # Scope first: a program outside the scope is never kept, only "something else".
        current = found.casefold() if found and found.casefold() in self._apps else None
        changed, self._last = current != self._last, current
        return [current] if changed and current is not None else []

    def events(self) -> list[tuple[str, str, str]]:
        return [("app", "", name) for name in self.poll()]


def real_foreground() -> str | None:
    """The program name of the window in front (Windows). Lazy: nothing loads until needed."""
    from zoro import platform
    from zoro.platform import Feature

    platform.require(Feature.OBSERVATION)  # D127: before the Win32 module loads.
    from zoro.desktop import win32

    try:
        hwnd = win32.foreground()
        return win32.process_name(win32.window_pid(hwnd)).casefold() if hwnd else None
    except OSError:
        return None


class ObserveRunner:
    def __init__(
        self,
        observer: Observer,
        *,
        interval_s: float = DEFAULT_INTERVAL_S,
        foreground: Callable[[], str | None] | None = None,
    ):
        self.observer = observer
        self.interval_s = max(MIN_INTERVAL_S, interval_s)
        self.foreground = foreground or real_foreground
        self.sources: Callable[[ObserveScope], list[Any]] = self._default_sources
        self._active: list[Any] = []
        self._stop = asyncio.Event()
        self.task: asyncio.Task[None] | None = None

    def _default_sources(self, scope: ObserveScope) -> list[Any]:
        found: list[Any] = []
        if scope.folders:
            found.append(FolderSource(scope.folders))
        if scope.apps:
            found.append(AppSource(self.foreground, scope.apps))
        return found

    async def begin(self) -> None:
        """Take a fresh baseline: whatever happened before now (or while paused) is not recorded."""
        scope = self.observer.scope
        self._active = self.sources(scope) if scope is not None else []
        for source in self._active:
            await asyncio.to_thread(source.baseline)

    async def poll_once(self) -> int:
        if self.observer.state != "on":
            return 0  # Off or paused: the sources are not even read.
        recorded = 0
        for source in self._active:
            for kind, where, name in await asyncio.to_thread(source.events):
                if self.observer.accept(kind, where, name):
                    recorded += 1
        return recorded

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
                event("observation_problem", reason=type(exc).__name__)
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self.interval_s)
            except TimeoutError:
                pass

    async def stop(self) -> None:
        self._stop.set()
        task, self.task = self.task, None
        self._active = []
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
