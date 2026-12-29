"""Voice starts early (D197): get things ready while the person is still speaking.

Half a sentence is no order, so only two fixed preparations exist, and neither reads or changes
anything outside Zoro: start Zoro's own empty browser, and connect to the accessibility bus. No tool
runs, no address is opened, no model is asked and nothing can need approval. The words only choose
which of the two may start; they are never passed on."""

import asyncio
import re
import time
from collections import deque
from collections.abc import Awaitable, Callable
from typing import Any

# Clear words only: a wrong guess opens an empty window that nobody wanted.
_BROWSER = re.compile(
    r"https?://|\b(website|web ?site|web ?page|browser)\b"
    r"|\b(go to|open|visit|look at|check)\b.{0,40}?(\.| dot )(com|org|net|io|dev|in|de|edu|gov)\b",
    re.IGNORECASE,
)
_DESKTOP = re.compile(r"\bin (the|my) .{1,40}? (app|window|program)\b", re.IGNORECASE)
UNUSED_S = 30.0


def stable(before: str, now: str) -> str:
    """The words that two readings in a row agree on; the end of a live text still changes."""
    kept = []
    for one, two in zip(before.split(), now.split(), strict=False):
        if one.casefold().strip(".,!?") != two.casefold().strip(".,!?"):
            break
        kept.append(two)
    return " ".join(kept)


def wanted(words: str) -> set[str]:
    found = {"browser"} if _BROWSER.search(words) else set()
    return found | ({"desktop"} if _DESKTOP.search(words) else set())


class EarlyStart:
    """One per window. `heard` is called with the live text on every change of the voice view."""

    def __init__(
        self,
        session: Callable[[], Any],
        idle: Callable[[], bool],
        log: Callable[[str, str], Any],
        spawn: Callable[[Any], Any],
        *,
        unused_s: float = UNUSED_S,
    ) -> None:
        self._session, self._idle, self._log, self._spawn = session, idle, log, spawn
        self._unused_s = unused_s
        self._before = ""
        self._begun: set[str] = set()
        self.ready_ms: deque[tuple[str, float]] = deque(maxlen=100)

    def heard(self, text: str) -> None:
        if text == self._before:
            return  # The view changed for another reason; that is no second reading.
        before, self._before = self._before, text
        if not text:
            self._begun = set()  # The sentence is over.
            return
        if not self._idle():
            return
        for name in wanted(stable(before, text)) - self._begun:
            self._begun.add(name)
            job = self._ready(name)
            if job is not None:
                self._spawn(self._prepare(name, job))

    def _ready(self, name: str) -> Callable[[], Awaitable[Any]] | None:
        session = self._session()
        if session is None:
            return None
        if name == "browser":
            job = getattr(session.browser, "warm", None)
        else:
            job = getattr(session.desktop, "connect", None)
        return job

    async def _prepare(self, name: str, job: Callable[[], Awaitable[Any]]) -> None:
        start = time.perf_counter()
        try:
            await job()
        except Exception as exc:  # The task itself will say what is wrong.
            self._log("early start", f"{name} was not ready ({type(exc).__name__})")
            return
        self.ready_ms.append((name, (time.perf_counter() - start) * 1000))
        self._log("early start", f"{name} is ready while you speak")
        if name == "browser":
            await asyncio.sleep(self._unused_s)
            session = self._session()
            if session is not None:
                await session.browser.rest()
