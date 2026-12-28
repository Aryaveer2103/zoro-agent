"""7.4 Proactive suggestions (rule 26, D102): sentences, and a goal the person may choose to type.

A suggestion is built from what observation recorded in scope and from nothing else. It has no
tool, no arguments and no approval: only a kind (which names a persona template), the typed slots
for that template, and a goal. If the person taps "Do it", the shell submits the goal exactly as
if they had typed it, so any write that follows asks on the normal approval card. Suggestions are
OFF by default (the host's `enabled()`); while off nothing is computed and nothing is kept.

Quiet by design: one kind of suggestion per place per cooldown, at most a handful live, and a
dismissed place is not suggested again this session.
"""

import unicodedata
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from zoro.autonomy.observe import Seen
from zoro.policy.approvals import _DIRECTION

FILES_NEEDED = 5
FILES_WINDOW = timedelta(minutes=10)
APP_NEEDED = 5
APP_WINDOW = timedelta(minutes=20)
COOLDOWN = timedelta(minutes=15)
MAX_LIVE = 5
MAX_PLACES = 32  # per-place counters and cooldowns kept at once; the oldest place is forgotten
_REMEMBER = 50


@dataclass(frozen=True)
class Suggestion:
    id: str
    kind: str  # the name of a persona notice template: suggest_files | suggest_app
    slots: dict[str, Any]
    goal: str
    key: str
    created: datetime


def _label(text: str) -> str:
    kept = "".join(
        c
        for c in text
        if c not in _DIRECTION and (c.isspace() or unicodedata.category(c)[0] != "C")
    )
    return " ".join(kept.split())[:60]


class Suggester:
    def __init__(self, *, enabled: Callable[[], bool], now: Callable[[], datetime] | None = None):
        self._enabled = enabled
        self._now = now or (lambda: datetime.now(UTC))
        self._times: dict[str, deque[datetime]] = {}
        self._cool: dict[str, datetime] = {}
        self._dismissed: deque[str] = deque(maxlen=_REMEMBER)
        self._live: list[Suggestion] = []

    def has_state(self) -> bool:
        return bool(self._times or self._cool or self._dismissed or self._live)

    def feed(self, seen: Seen) -> Suggestion | None:
        if not self._enabled():
            return None
        if seen.kind == "file":
            return self._consider(
                f"files:{seen.source}",
                seen.at,
                FILES_NEEDED,
                FILES_WINDOW,
                self._files,
                seen.source,
            )
        if seen.kind == "app":
            return self._consider(
                f"app:{seen.name}", seen.at, APP_NEEDED, APP_WINDOW, self._app, seen.name
            )
        return None

    def _consider(
        self,
        key: str,
        at: datetime,
        needed: int,
        window: timedelta,
        make: Callable[[str, str, int], Suggestion],
        subject: str,
    ) -> Suggestion | None:
        times = self._times.pop(key, None) or deque(maxlen=needed)
        self._times[key] = times  # newest place last
        while len(self._times) > MAX_PLACES:
            del self._times[next(iter(self._times))]
        times.append(at)
        while times and at - times[0] > window:
            times.popleft()
        if len(times) < needed or key in self._dismissed:
            return None
        now = self._now()
        if key in self._cool and now - self._cool[key] < COOLDOWN:
            return None
        self._cool.pop(key, None)
        self._cool[key] = now
        while len(self._cool) > MAX_PLACES:
            del self._cool[next(iter(self._cool))]
        times.clear()
        suggestion = make(key, subject, needed)
        self._live.append(suggestion)
        del self._live[: max(0, len(self._live) - MAX_LIVE)]
        return suggestion

    def _files(self, key: str, folder: str, count: int) -> Suggestion:
        label = _label(folder)
        return Suggestion(
            uuid4().hex,
            "suggest_files",
            {"count": count, "folder": label},
            f"Tidy up the {count} new files that appeared in the folder {label}",
            key,
            self._now(),
        )

    def _app(self, key: str, app: str, count: int) -> Suggestion:
        label = _label(app)
        return Suggestion(
            uuid4().hex,
            "suggest_app",
            {"app": label},
            f"Help me with what I am doing in {label}",
            key,
            self._now(),
        )

    def live(self) -> list[Suggestion]:
        return list(self._live)

    def get(self, suggestion_id: str) -> Suggestion | None:
        return next((s for s in self._live if s.id == suggestion_id), None)

    def dismiss(self, suggestion_id: str) -> bool:
        found = self.get(suggestion_id)
        if found is None:
            return False
        self._live = [s for s in self._live if s.id != suggestion_id]
        self._dismissed.append(found.key)
        return True

    def clear(self) -> int:
        count = len(self._live)
        self._live.clear()
        self._times.clear()
        self._cool.clear()
        return count
