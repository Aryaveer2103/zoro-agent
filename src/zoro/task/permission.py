"""Permission for one task (D151): Ask, Autopilot or Full.

Only the person chooses a mode, and only for the task they start with it. Nothing the model writes
can reach this file: a mode answers the same question the approval card would have asked, for a
closed list of tools. Everything not on the list still asks, in every mode. What is never allowed
(risk classes the policy blocks) stays blocked before this is reached.
"""

import time
from collections.abc import Callable
from enum import StrEnum

from zoro.policy.approvals import PendingApproval

FULL_LIMIT_S = 30 * 60.0


class Mode(StrEnum):
    ASK = "ask"
    AUTOPILOT = "autopilot"
    FULL = "full"


WORDS = {
    Mode.ASK: "Asks before every change",
    Mode.AUTOPILOT: "Changes files in your chosen folder without asking; you can rewind them",
    Mode.FULL: "Also works in the isolated shell and fills in web forms without asking",
}

# New files and moves never replace anything, and an edit keeps the old bytes: rewind.py takes all
# of them back.
_REVERSIBLE = frozenset(
    {"workspace.create", "workspace.edit", "workspace.organise", "documents.create"}
)
# Inside Zoro's own sandbox (Phase 8), or on a page before anything is sent.
_WIDER = frozenset(
    {"execution.shell", "execution.python", "browser.type", "browser.select", "browser.screenshot"}
)


class TaskPermission:
    """One task's mode. `Full` also ends by itself after a while; the mode never outlives the
    task because the object is made for it and dropped with it."""

    def __init__(self, mode: Mode, *, clock: Callable[[], float] = time.monotonic):
        self.mode = mode
        self._clock = clock
        self._until = clock() + FULL_LIMIT_S if mode is Mode.FULL else None
        self.used = 0

    def left_s(self) -> float | None:
        """For the visible timer. None: no timer in this mode."""
        return None if self._until is None else max(0.0, self._until - self._clock())

    def stop(self) -> None:
        """Back to asking, at once: the stop key, a take over, or the end of the task."""
        self.mode, self._until = Mode.ASK, None

    def covers(self, pending: PendingApproval) -> bool:
        """True when this task's mode answers yes for exactly this call."""
        if self._until is not None and self._clock() >= self._until:
            self.stop()
        if self.mode is Mode.ASK:
            return False
        name = pending.call.name
        allowed = name in _REVERSIBLE
        if self.mode is Mode.FULL and not allowed:
            allowed = name in _WIDER  # Never a click: any link can run a script that sends (D170).
        self.used += allowed
        return allowed
