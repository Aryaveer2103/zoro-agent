"""What a person wants to know about a routine without looking after it (D210): is there room on the
disk, which sources could not be read, when and why was it missed or paused, did the answer change,
and roughly what will it use. Plain code over what is known; no model is asked for any of it."""

import hashlib
import json
import shutil
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from zoro.agent.state import AgentState
from zoro.autonomy.files import one_at_a_time, write_atomic
from zoro.autonomy.reports import Report, now_text
from zoro.autonomy.schedules import Schedule

LEAST_FREE = 1024**3
_KEPT = 50
# Measured on the shared tasks of alpha.6: most read a source or two and answer.
_TOKENS_PER_CALL, _CALLS = 6_000, 3
WHY_MISSED = "the computer was off or asleep, there was no network, or Zoro was not running"


def disk_problem(folder: Path, least: int = LEAST_FREE) -> str | None:
    """Why nothing should start now. A full disk breaks more than the routine itself."""
    there = next((p for p in (folder, *folder.parents) if p.exists()), None)
    try:
        free = shutil.disk_usage(there or "/").free
    except OSError:
        return None
    if free >= least:
        return None
    return f"only {free // 1024**2} MB are free on the disk, and routines need {least // 1024**2}"


def unread(state: AgentState) -> list[str]:
    """The sources that this run asked for and did not get, by their addresses and paths."""
    asked = {r.call.id: r.call.arguments for r in state.tool_calls}
    found: dict[str, None] = {}
    for seen in state.observations:
        if seen.error is not None:
            if seen.error.code == "awaiting_person":
                continue
            wanted = asked.get(seen.call_id, {})
            places: list[Any] = [wanted.get("url"), wanted.get("path")]
            urls = wanted.get("urls")
            places += urls if isinstance(urls, list) else []
            found |= dict.fromkeys(str(p) for p in places if isinstance(p, str) and p)
        sources = (seen.data or {}).get("sources")
        for source in sources if isinstance(sources, list) else []:
            if isinstance(source, dict) and source.get("error"):
                found[str(source.get("url", ""))] = None
    read = {  # Tried again and then read: it is not missing.
        str(s.get("url"))
        for seen in state.observations
        if isinstance((seen.data or {}).get("sources"), list)
        for s in (seen.data or {})["sources"]  # type: ignore[union-attr]
        if isinstance(s, dict) and not s.get("error")
    }
    return [" ".join(p.split())[:120] for p in found if p and p not in read]


def with_unread(text: str, state: AgentState) -> str:
    missing = unread(state)
    if not missing:
        return text
    more = f" and {len(missing) - 5} more" if len(missing) > 5 else ""
    return f"{text}\n\nCould not be read: {', '.join(missing[:5])}{more}"


def daily_use(schedule: Schedule, daily_tokens: int) -> str:
    """For the card, before it is saved. An estimate, and it says so."""
    if schedule.kind == "interval":
        runs = min(schedule.max_runs_per_day, max(1, 86400 // (schedule.every_s or 3600)))
    else:
        runs = schedule.max_runs_per_day if schedule.kind == "trigger" else 1
    calls = min(_CALLS, schedule.max_iterations)
    tokens = min(runs * calls * _TOKENS_PER_CALL, daily_tokens)
    often = "Up to " if schedule.kind == "trigger" or schedule.page else "About "
    text = f"{often}{runs} run{'s' * (runs > 1)}, roughly {tokens:,} tokens a day"
    if schedule.page:
        text += "; nothing on days when the page stays the same"
    elif schedule.kind == "once":
        text = f"One run, roughly {tokens:,} tokens"
    return f"{text}. All routines together stop at {daily_tokens:,} a day"


class Health:
    """Told once per slot. A small file keeps the reason: the next look is another program."""

    def __init__(
        self,
        folder: Path,
        clock: Callable[[], datetime],
        tell: Callable[[Report], None],
        problem: Callable[[], str | None] | None = None,
    ):
        self._path, self._lock = folder / "health.json", folder / ".lock"
        self._clock, self._tell = clock, tell
        self.problem = problem or (lambda: disk_problem(folder))
        self._unsaved: dict[str, dict[str, str]] = {}  # On a full disk.

    def _known(self) -> dict[str, dict[str, str]]:
        try:
            known = json.loads(self._path.read_bytes())
            return {**{str(k): dict(v) for k, v in known.items()}, **self._unsaved}
        except (OSError, ValueError, TypeError, AttributeError):
            return dict(self._unsaved)

    def _keep(self, schedule_id: str, **facts: str) -> dict[str, str]:
        """Write it down; returns what was there before."""
        try:
            with one_at_a_time(self._lock):
                known = self._known()
                old = known.pop(schedule_id, {})
                known[schedule_id] = {**old, **facts}
                write_atomic(self._path, json.dumps(dict(list(known.items())[-_KEPT:])).encode())
                self._unsaved.pop(schedule_id, None)
        except OSError:  # A full disk is the very thing to tell: then it is kept in memory.
            old = self._known().get(schedule_id, {})
            self._unsaved[schedule_id] = {**old, **facts}
        return old

    def _report(self, schedule: Schedule, status: str, text: str) -> None:
        at = now_text(self._clock())
        self._tell(Report(at=at, name=schedule.name, status=status, text=text))

    def paused(self, schedule: Schedule, slot: datetime, why: str) -> None:
        stamp = slot.isoformat()
        if self._keep(schedule.id, slot=stamp, why=why).get("slot") != stamp:
            self._report(schedule, "paused", f"Due {now_text(slot)}. It waits: {why}")

    def missed(self, schedule: Schedule, slot: datetime, count: int) -> None:
        with one_at_a_time(self._lock):
            old = self._known().get(schedule.id, {})
        why = old["why"] if old.get("slot") == slot.isoformat() and "why" in old else WHY_MISSED
        times = f"{count} times, last " if count > 1 else ""
        self._report(schedule, "missed", f"Missed {times}{now_text(slot)}: {why}")

    def same_answer(self, schedule: Schedule, text: str) -> bool:
        """Whether it says just what it said the last time; then nobody is told again."""
        mark = hashlib.sha256(" ".join(text.split()).casefold().encode()).hexdigest()
        return self._keep(schedule.id, answer=mark).get("answer") == mark
