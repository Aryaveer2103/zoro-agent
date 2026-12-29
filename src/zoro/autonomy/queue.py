"""7.3 The queue of writes that waited for the person (D101, D104).

An unattended run cannot write (away.py). When it proposes a write, the proposal is kept here as
an item: the tool, the exact arguments of a redoable tool (bounded, checked for secrets), the
target's role and name for a click, the page it was on, and which schedule's run proposed it.

An item is a proposal, never a permission. It has no field that can approve anything. "Open" does
not execute it: the host prepares the step again with a NEW call and shows the normal approval
card (the same path as resume, resume.py), so the person sees today's page and today's file.

The item is also the step's own write-ahead record once it is opened (D104), so a restart can
always tell which of these it is in, from the file alone:

    waiting    -> never tried; may be opened (and then asks on a normal card)
    opened     -> linked to one new run BEFORE anything of it runs; nothing has started yet
    uncertain  -> `attempt` was fsynced just before the effect; it may have happened
    effected   -> the effect finished; it is never executable again
    expired    -> older than the expiry while still waiting; it never runs (shown until dropped)
    settled    -> done, declined, removed or expired: gone from the list

An opened item whose run ended without trying (the card was refused by the write check or a rule,
the run failed before the step, Zoro stopped) goes back to waiting; only the person's own "no"
settles it as declined. An effected item is settled as done, also at the next start if the
settlement itself was lost. An uncertain item never runs again by itself: the person says "it
happened" or "it did not" on a card. The waiting step's run keeps no separate action journal: this
record is the one place that can offer it again, so two records can never both offer a redo.

The file is append-only JSON lines (the 2.2 patterns: flush and fsync every record, a torn last
line ignored, damage elsewhere reported and never repaired), bounded in items, in bytes and in
age. All disk work runs on one worker thread.
"""

import contextlib
import hashlib
import json
import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

from zoro.agent.state import AgentState
from zoro.autonomy.files import Busy, Closed, Worker, append_line, read_lines, write_atomic
from zoro.policy.risk import ActionRisk
from zoro.telemetry import event
from zoro.tools.base import PreparedCall, ToolCall, ToolError
from zoro.tools.registry import ToolRegistry

MAX_PENDING = 100
MAX_EXPIRED = 50  # Expired items shown until dropped; beyond this the oldest is settled.
MAX_BYTES = 2 * 1024 * 1024
ITEM_ARGS_BYTES = 16 * 1024
COMPACT_AFTER = 200  # Lines in the file before settled items are rewritten away.
EXPIRY_DAYS = 14  # The v0.8 default (owner decision, D104); configurable, see config.py.
_ID = re.compile(r"[0-9a-f]{32}")
_SETTLED = frozenset({"done", "declined", "expired", "removed"})
ACTIVE = frozenset({"waiting", "opened", "uncertain", "effected"})
Hook = Callable[[str], None]


class QueueError(Exception):
    """Base for every refusal here. Messages are fixed text."""


class QueueFull(QueueError):
    """MAX_PENDING items are already waiting."""


class QueueDamaged(QueueError):
    """The file cannot be read as a queue. It is left exactly as it is."""


class QueueClosed(QueueError):
    """The queue was closed."""


class QueueRefused(QueueError):
    """A request that does not fit the item's state (it is not waiting, it expired)."""


@dataclass(frozen=True)
class NewItem:
    key: str
    schedule_id: str
    schedule_name: str
    run_id: str
    tool: str
    risk: str
    summary: str
    resumable: bool
    why: str | None
    args: dict[str, Any] | None
    target: dict[str, str] | None
    page: str | None
    goal: str = ""  # The schedule's goal, so a later check sees what the step was for.


@dataclass(frozen=True)
class QueueItem:
    id: str
    key: str
    created: str
    schedule_id: str
    schedule_name: str
    run_id: str
    tool: str
    risk: str
    summary: str
    resumable: bool
    why: str | None
    args: dict[str, Any] | None
    target: dict[str, str] | None
    page: str | None
    goal: str = ""
    status: str = "waiting"  # waiting | opened | uncertain | effected | expired
    opened_by: str | None = None  # the run an `open` linked it to
    call: str | None = None  # the call an `attempt` named


def item_key(schedule_id: str, slot: str, tool: str, args: dict[str, Any], target: object) -> str:
    """The same step proposed twice by the same run is one item: a hash of what it would do."""
    material = json.dumps([schedule_id, slot, tool, args, target], sort_keys=True, default=str)
    return hashlib.sha256(material.encode()).hexdigest()[:32]


def _clip(value: object, limit: int) -> str:
    return str(value)[:limit]


def _from_record(record: dict[str, Any]) -> QueueItem:
    target = record.get("target")
    args = record.get("args")
    return QueueItem(
        id=str(record["id"]),
        key=_clip(record.get("key", ""), 64),
        created=_clip(record.get("t", ""), 40),
        schedule_id=_clip(record.get("schedule", ""), 32),
        schedule_name=_clip(record.get("name", ""), 60),
        run_id=_clip(record.get("run", ""), 32),
        tool=_clip(record.get("tool", ""), 100),
        risk=_clip(record.get("risk", ""), 40),
        summary=_clip(record.get("summary", ""), 600),
        resumable=bool(record.get("resumable")) and isinstance(args, dict),
        why=_clip(record["why"], 200) if isinstance(record.get("why"), str) else None,
        args=args if isinstance(args, dict) else None,
        target=(
            {"role": _clip(target.get("role", ""), 40), "name": _clip(target.get("name", ""), 120)}
            if isinstance(target, dict)
            else None
        ),
        page=_clip(record["page"], 300) if isinstance(record.get("page"), str) else None,
        goal=_clip(record.get("goal", ""), 300),
    )


def _check_id(value: object) -> str:
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise ValueError("That is not a waiting item's ID")
    return value


_DAMAGED = "The queue file could not be read; it was left as it is"
# What each state record may follow, and the state it leads to.
_MOVES: dict[str, tuple[frozenset[str], str]] = {
    "open": (frozenset({"waiting"}), "opened"),
    "release": (frozenset({"opened"}), "waiting"),
    "attempt": (frozenset({"opened"}), "uncertain"),
    "effected": (frozenset({"uncertain"}), "effected"),
    "expire": (frozenset({"waiting"}), "expired"),
}


class ApprovalQueue:
    def __init__(
        self,
        path: Path,
        *,
        now: Callable[[], datetime] | None = None,
        expiry_days: int = EXPIRY_DAYS,
        hook: Hook | None = None,
    ):
        if not 1 <= expiry_days <= 365:
            raise ValueError("A waiting step expires after 1 to 365 days")
        self.path = path
        self.expiry = timedelta(days=expiry_days)
        self._now = now or (lambda: datetime.now(UTC))
        self._worker = Worker("zoro-queue", path.with_name(".lock"))
        self.hook = hook  # Crash tests only: called at each boundary, may raise.

    @property
    def worker_alive(self) -> bool:
        return self._worker.alive

    def at(self, point: str) -> None:
        if self.hook is not None:
            self.hook(point)

    async def _call[T](self, job: Callable[[], T]) -> T:
        try:
            return await self._worker.call(job)
        except Closed:
            raise QueueClosed("The queue is closed") from None
        except Busy:
            raise QueueError("The queue is busy") from None

    async def close(self) -> None:
        await self._worker.close()

    def abandon(self) -> None:
        """Stop at once, as a killed process would (crash tests only)."""
        self._worker.abandon()

    # file

    def _load(self) -> tuple[dict[str, QueueItem], int]:
        """(unsettled items by ID, lines in the file). Raises QueueDamaged."""
        try:
            records, _ = read_lines(self.path, MAX_BYTES)
        except (ValueError, OSError) as exc:
            from zoro.storage import FormatRefused

            if isinstance(exc, FormatRefused):
                raise QueueDamaged(str(exc)) from exc
            raise QueueDamaged(_DAMAGED) from exc
        items: dict[str, QueueItem] = {}
        for record in records:
            kind = record.get("e")
            if kind == "add":
                if not isinstance(record.get("id"), str) or not _ID.fullmatch(record["id"]):
                    raise QueueDamaged(_DAMAGED)
                items[record["id"]] = _from_record(record)
            elif kind == "settle":
                items.pop(str(record.get("id")), None)
            elif kind in _MOVES or kind == "resolved":
                item = items.get(str(record.get("id")))
                if item is None:
                    raise QueueDamaged(_DAMAGED)
                items[item.id] = _fold(item, kind, record)
            else:
                raise QueueDamaged(_DAMAGED)
        return items, len(records)

    def _state(self, item: QueueItem) -> QueueItem:
        """The item as it stands now: a waiting item past the expiry is expired."""
        if item.status == "waiting" and _parse(item.created) < self._now() - self.expiry:
            return replace(item, status="expired")
        return item

    def _live(self, items: dict[str, QueueItem]) -> list[QueueItem]:
        rows = [self._state(i) for i in items.values()]
        return sorted(rows, key=lambda i: (i.created, i.id))

    def _compact(self, items: dict[str, QueueItem]) -> None:
        from zoro.storage import before_write
        from zoro.storage import record as stamped

        lines: list[str] = []
        for item in items.values():
            lines += [
                json.dumps(stamped(record), ensure_ascii=True, separators=(",", ":"))
                for record in _records(item)
            ]
        before_write(self.path, lines=True, limit=MAX_BYTES)
        write_atomic(self.path, ("\n".join(lines) + ("\n" if lines else "")).encode())

    def _append(self, record: dict[str, Any], items: dict[str, QueueItem], lines: int) -> None:
        self.at(f"before:{record['e']}")
        append_line(self.path, record, MAX_BYTES)
        self.at(f"after:{record['e']}")
        if lines + 1 > COMPACT_AFTER:
            try:
                self._compact(items)
            except OSError as exc:  # The record is durable; the file only stays long.
                event("queue_problem", reason=type(exc).__name__)

    def _move(self, item_id: str, kind: str, extra: dict[str, Any], states: frozenset[str]) -> None:
        items, lines = self._load()
        found = items.get(item_id)
        if found is None:
            raise KeyError(item_id)
        found = self._state(found)
        if found.status not in states:
            raise QueueRefused(_REFUSED.get(found.status, "That step is not in that state"))
        record = {"e": kind, "id": item_id, "t": self._now().isoformat()[:40], **extra}
        items[item_id] = _fold(found, kind, record)
        self._append(record, items, lines)

    # api

    async def add(self, new: NewItem) -> tuple[QueueItem, bool]:
        """(the item, whether it is new). The same key still active is not added twice."""

        def job() -> tuple[QueueItem, bool]:
            items, lines = self._load()
            active = [i for i in self._live(items) if i.status in ACTIVE]
            for existing in active:
                if existing.key == new.key:
                    return existing, False
            if len(active) >= MAX_PENDING:
                raise QueueFull("Too many steps are waiting for you; clear some first")
            args, resumable, why = new.args, new.resumable, new.why
            if args is not None and len(json.dumps(args, default=str)) > ITEM_ARGS_BYTES:
                args, resumable, why = None, False, "It is too large to keep waiting"
            record = {
                "e": "add",
                "id": uuid4().hex,
                "key": new.key[:64],
                "t": self._now().isoformat()[:40],
                "schedule": new.schedule_id[:32],
                "name": new.schedule_name[:60],
                "run": new.run_id[:32],
                "tool": new.tool[:100],
                "risk": new.risk[:40],
                "summary": new.summary[:600],
                "resumable": resumable and args is not None,
                "why": why[:200] if why else None,
                "args": args,
                "target": new.target,
                "page": new.page[:300] if new.page else None,
                "goal": new.goal[:300],
            }
            item = _from_record(record)
            items[item.id] = item
            self._append(record, items, lines)
            return item, True

        return await self._call(job)

    async def list(self) -> list[QueueItem]:
        def job() -> list[QueueItem]:
            return self._live(self._load()[0])

        return await self._call(job)

    async def get(self, item_id: str) -> QueueItem:
        _check_id(item_id)

        def job() -> QueueItem:
            found = self._load()[0].get(item_id)
            if found is None:
                raise KeyError(item_id)
            return self._state(found)

        return await self._call(job)

    async def begin(self, item_id: str, run_id: str) -> None:
        """Link a waiting item to the run that will prepare it again, durably, before that run
        starts. Refuses an item that is not waiting (already tried, expired)."""
        _check_id(item_id)
        _check_id(run_id)
        await self._call(
            lambda: self._move(item_id, "open", {"run": run_id}, frozenset({"waiting"}))
        )

    async def attempt(self, item_id: str, call_id: str) -> None:
        """Fsynced just BEFORE the effect: from now on the step may have happened."""
        _check_id(item_id)
        call = _clip(call_id, 64)
        await self._call(
            lambda: self._move(item_id, "attempt", {"call": call}, frozenset({"opened"}))
        )

    async def effected(self, item_id: str, call_id: str) -> None:
        """After the effect. If this is lost, the step stays uncertain (asks), never waiting."""
        _check_id(item_id)
        call = _clip(call_id, 64)
        await self._call(
            lambda: self._move(item_id, "effected", {"call": call}, frozenset({"uncertain"}))
        )

    async def release(self, item_id: str) -> None:
        """An opened item whose run never tried it goes back to waiting."""
        _check_id(item_id)
        await self._call(lambda: self._move(item_id, "release", {}, frozenset({"opened"})))

    async def resolve(self, item_id: str, choice: str) -> None:
        """The person says what happened to an uncertain step: `done` or `not_done`."""
        _check_id(item_id)
        if choice not in ("done", "not_done"):
            raise ValueError("The answer must be done or not done")
        await self._call(
            lambda: self._move(item_id, "resolved", {"choice": choice}, frozenset({"uncertain"}))
        )

    async def settle(self, item_id: str, status: str) -> None:
        """The item is over: done (the step ran), declined, expired or removed."""
        _check_id(item_id)
        if status not in _SETTLED:
            raise ValueError("A waiting item ends as done, declined, expired or removed")

        def job() -> None:
            items, lines = self._load()
            if item_id not in items:
                raise KeyError(item_id)
            record = {
                "e": "settle",
                "id": item_id,
                "status": status,
                "t": self._now().isoformat()[:40],
            }
            del items[item_id]
            self._append(record, items, lines)

        await self._call(job)

    async def reconcile(self) -> dict[str, int]:
        """At start, before anything runs: an opened item that never reached `attempt` goes back
        to waiting (no effect can have started); an effected item whose settlement was lost is
        settled as done. An uncertain item is left for the person."""

        def job() -> dict[str, int]:
            items, _ = self._load()
            counts = {"released": 0, "settled": 0, "uncertain": 0}
            for item in list(items.values()):
                if item.status == "opened":
                    self._move(item.id, "release", {}, frozenset({"opened"}))
                    counts["released"] += 1
                elif item.status == "effected":
                    current, lines = self._load()
                    record = {
                        "e": "settle",
                        "id": item.id,
                        "status": "done",
                        "t": self._now().isoformat()[:40],
                    }
                    del current[item.id]
                    self._append(record, current, lines)
                    counts["settled"] += 1
                elif item.status == "uncertain":
                    counts["uncertain"] += 1
            return counts

        return await self._call(job)

    async def expire(self) -> int:
        """Mark every waiting item past the expiry as expired, durably (it then never runs, even
        if the clock moves back). Expired items stay listed until dropped; beyond MAX_EXPIRED the
        oldest is settled. Returns how many were newly marked."""

        def job() -> int:
            items, _ = self._load()
            marked = 0
            for item in self._live(items):
                if item.status == "expired" and items[item.id].status == "waiting":
                    self._move(item.id, "expire", {}, frozenset({"expired"}))
                    marked += 1
            items, _ = self._load()
            old = [i for i in self._live(items) if i.status == "expired"]
            for item in old[: max(0, len(old) - MAX_EXPIRED)]:
                current, lines = self._load()
                record = {
                    "e": "settle",
                    "id": item.id,
                    "status": "expired",
                    "t": self._now().isoformat()[:40],
                }
                del current[item.id]
                self._append(record, current, lines)
            return marked

        return await self._call(job)

    async def wipe(self) -> int:
        """Delete the file (the person's wipe, rule 20). Returns how many items were waiting."""

        def job() -> int:
            try:
                count = len(self._load()[0])
            except QueueDamaged:
                count = 0
            self.path.unlink(missing_ok=True)
            return count

        return await self._call(job)


_REFUSED = {
    "opened": "That step is already being prepared",
    "uncertain": "That step was started and may have happened; say whether it did first",
    "effected": "That step already ran",
    "expired": "That step expired; it will not run. Drop it, or do it yourself",
    "waiting": "That step has not been started",
}


def _fold(item: QueueItem, kind: str, record: dict[str, Any]) -> QueueItem:
    """One state record applied to an item. A record that does not fit its state is damage."""
    if kind == "resolved":
        if item.status != "uncertain" or record.get("choice") not in ("done", "not_done"):
            raise QueueDamaged(_DAMAGED)
        if record["choice"] == "done":
            return replace(item, status="effected")
        return replace(item, status="waiting", opened_by=None, call=None)
    allowed, after = _MOVES[kind]
    # `expire` is decided by age, so an item whose computed state is expired may take it.
    current = "waiting" if item.status == "expired" and kind == "expire" else item.status
    if current not in allowed:
        raise QueueDamaged(_DAMAGED)
    if kind == "open":
        return replace(item, status=after, opened_by=_clip(record.get("run", ""), 32))
    if kind == "attempt":
        return replace(item, status=after, call=_clip(record.get("call", ""), 64))
    if kind == "effected":
        if record.get("call") != item.call:
            raise QueueDamaged(_DAMAGED)
        return replace(item, status=after)
    if kind == "release":
        return replace(item, status=after, opened_by=None, call=None)
    return replace(item, status=after)


def _records(item: QueueItem) -> list[dict[str, Any]]:
    """The records that rebuild an item in its current state (for compaction)."""
    out: list[dict[str, Any]] = [
        {
            "e": "add",
            "id": item.id,
            "key": item.key,
            "t": item.created,
            "schedule": item.schedule_id,
            "name": item.schedule_name,
            "run": item.run_id,
            "tool": item.tool,
            "risk": item.risk,
            "summary": item.summary,
            "resumable": item.resumable,
            "why": item.why,
            "args": item.args,
            "target": item.target,
            "page": item.page,
            "goal": item.goal,
        }
    ]
    if item.status == "expired":
        out.append({"e": "expire", "id": item.id, "t": item.created})
    if item.status in ("opened", "uncertain", "effected"):
        out.append({"e": "open", "id": item.id, "run": item.opened_by or "", "t": item.created})
    if item.status in ("uncertain", "effected"):
        out.append({"e": "attempt", "id": item.id, "call": item.call or "", "t": item.created})
    if item.status == "effected":
        out.append({"e": "effected", "id": item.id, "call": item.call or "", "t": item.created})
    return out


def _parse(stamp: str) -> datetime:
    try:
        moment = datetime.fromisoformat(stamp)
    except ValueError:
        return datetime.min.replace(tzinfo=UTC)
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)


# ------------------------------------------------------------------ running one waiting step


class QueueStepRegistry(ToolRegistry):
    """The registry a waiting step's run uses (D104). Reads pass through. The one write the run
    may make is marked `attempt` (fsynced) before it runs and `effected` after; if the mark
    cannot be saved the write does not run, and a second write in the same run is refused."""

    def __init__(self, inner: ToolRegistry, queue: ApprovalQueue, item_id: str):
        super().__init__()
        self._inner, self._queue, self._item = inner, queue, _check_id(item_id)
        self._tried = False

    def register(self, tool: Any) -> None:
        raise ValueError("A waiting step's registry is a view of another registry")

    def specs(self) -> list[Any]:
        return self._inner.specs()

    def prepare(self, call: ToolCall) -> PreparedCall:
        prepared = self._inner.prepare(call)
        if prepared.spec.risk == ActionRisk.READ:
            return prepared
        queue, item = self._queue, self._item

        async def execute() -> Any:
            if self._tried:
                raise ToolError(
                    "queue_step_used", "This waiting step was already tried; nothing else ran"
                )
            self._tried = True
            try:
                await queue.attempt(item, call.id)
            except (QueueError, KeyError, OSError) as exc:
                raise ToolError(
                    "queue_unavailable",
                    "The waiting step could not be marked as started, so it did not run",
                ) from exc
            result = await prepared.execute()  # If this fails the step stays uncertain.
            queue.at("after_effect")
            try:
                await queue.effected(item, call.id)
            except (QueueError, KeyError, OSError):
                event("queue_problem", reason="effected_not_saved")  # Stays uncertain: asks.
            return result

        return PreparedCall(prepared.spec, execute, prepared.approval_display)


async def settle_after(queue: ApprovalQueue, item_id: str, state: AgentState) -> str:
    """After a waiting step's run: an effected step is settled as done; an opened one that never
    reached its effect is settled as declined only if the PERSON said no, and otherwise goes back
    to waiting (a refusal by the write check, a rule or Zoro is not the person's no). An
    uncertain step is left for the person. Returns the item's state afterwards."""
    item = await queue.get(item_id)
    if item.status == "effected":
        await queue.settle(item_id, "done")
        return "done"
    if item.status != "opened":
        return item.status
    declined = any(
        o.error is not None and o.error.code == "approval_denied" for o in state.observations
    )
    if declined:
        await queue.settle(item_id, "declined")
        return "declined"
    with contextlib.suppress(QueueRefused):
        await queue.release(item_id)
    return "waiting"
