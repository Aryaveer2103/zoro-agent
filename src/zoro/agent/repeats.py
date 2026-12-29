"""D132/D133: stop a run from going round in circles, without understanding any tool.

Only exact repeats count: the same tool with the same arguments. A refused repeat never executes
and never asks the person again; it is recorded like any failed or declined call, so the existing
failure limit ends a run that keeps insisting. Repeats inside one plan are deliberate (three
clicks on "+") and are not checked here."""

import hashlib
import json

from zoro.contracts import JsonObject
from zoro.tools.base import ToolCall

_READ_TRIES = 2  # A read may be tried again once: pages load, files appear.
_WRITE_TRIES = 1
_SAME_READS = 2
_SAME_WRITES = 3
MAX_DECLINES = 2  # After this many "no"s from the person, the run may only finish or fail.


def _key(call: ToolCall) -> str:
    return json.dumps([call.name, call.arguments], sort_keys=True)


def _digest(data: JsonObject) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def _element(call: ToolCall, data: JsonObject | None) -> object:
    """How the newest page view describes the element this call names, if any."""
    listed = (data or {}).get("elements")
    wanted = call.arguments.get("element_id")
    for item in listed if isinstance(listed, list) else ():
        if isinstance(item, dict) and item.get("id") == wanted:
            return item
    return None


class RepeatGuard:
    def __init__(self) -> None:
        self._failed: dict[str, int] = {}
        self._why: dict[str, str] = {}  # The runtime's own error text for each failed call.
        self._results: dict[tuple[str, str], int] = {}
        self._done: dict[str, object] = {}  # Idempotent calls that succeeded: element after.
        self._declined: set[str] = set()
        self._last_digest = ""
        self.newest: JsonObject | None = None
        self.declines = 0

    def carried(self) -> "RepeatGuard":
        """For another model that goes on with the same task: a "no" stays a "no"."""
        fresh = RepeatGuard()
        fresh._declined, fresh.declines = set(self._declined), self.declines
        return fresh

    def refusal(self, call: ToolCall, *, read: bool, idempotent: bool) -> tuple[str, str] | None:
        """(code, message) when this exact call must not run again now, else None."""
        key = _key(call)
        if key in self._declined:
            return (
                "already_declined",
                "This exact action was already refused. Nobody was asked again. "
                "Go on without it, or finish and say it was declined.",
            )
        if (
            idempotent
            and key in self._done
            and self._done[key] == (_element(call, self.newest) if self.newest else None)
        ):
            return (
                "already_done",
                "This is already done and still holds. Continue with the next step.",
            )
        failed = self._failed.get(key, 0) >= (_READ_TRIES if read else _WRITE_TRIES)
        same = max((n for (k, _), n in self._results.items() if k == key), default=0) >= (
            _SAME_READS if read else _SAME_WRITES
        )
        if failed or same:
            why = self._why.get(key, "") if failed else ""
            return (
                "repeated_action",
                "The same action already ran with the same outcome, so it was not run again. "
                + (f"It failed with: {why} " if why else "")
                + "Do something different, or finish or fail with what is known.",
            )
        return None

    def succeeded(self, call: ToolCall, data: JsonObject, *, read: bool, idempotent: bool) -> None:
        key, digest = _key(call), _digest(data)
        if not read or digest != self._last_digest:
            # Something moved on: earlier failures and identical results may now differ.
            self._failed = {}
            self._results = {k: n for k, n in self._results.items() if k[0] == key}
        self._results[key, digest] = self._results.get((key, digest), 0) + 1
        self._last_digest = digest
        if isinstance(data.get("elements"), list):
            self.newest = data
        if idempotent:
            self._done[key] = _element(call, self.newest)

    def failed(self, call: ToolCall, why: str = "") -> None:
        key = _key(call)
        self._why[key] = why[:300]
        self._failed[key] = self._failed.get(key, 0) + 1

    def declined(self, call: ToolCall, *, by_person: bool) -> None:
        self._declined.add(_key(call))
        self.declines += by_person
