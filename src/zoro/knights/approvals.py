"""K.2 knight approvals (D114.2): normal Zoro approvals, labelled by knight.

Every knight's `approval=` callback files one ticket here for one exact pending call. A ticket
carries the parent task, the knight's name and ID, its role, the subgoal (the "why", which is
data and is only ever shown quoted) and a fingerprint over all of it and the exact call. Tickets
are answered one at a time, FIFO, on the normal card. An answer resolves only its own ticket and
is returned bound to that knight's own pending call ID, so it can never approve another knight,
another action, a retry (a new call), a changed target or a later stage.

Only the person's own input channels can answer: `click` and `keyboard`. Voice, model, knight and
coordinator sources are refused. Nothing in the coordinator, merge or pipelines calls `answer`.
A ticket closed by cancellation refuses a late answer with no effect.
"""

import asyncio
import hashlib
import json
from collections import deque
from dataclasses import dataclass
from typing import Literal
from uuid import uuid4

from zoro.policy.approvals import ApprovalDecision, PendingApproval, Refuser

Source = Literal["click", "keyboard", "voice", "model", "knight", "coordinator"]
ANSWER_SOURCES: frozenset[str] = frozenset({"click", "keyboard"})
OPEN_LIMIT = 64
HISTORY = 200
CLOSED_LIMIT = 1024  # Ended knight and task IDs remembered (oldest forgotten first).


def _remember(ids: dict[str, None], value: str) -> None:
    ids[value] = None
    while len(ids) > CLOSED_LIMIT:
        del ids[next(iter(ids))]


@dataclass(frozen=True)
class KnightLabel:
    parent_task_id: str
    knight_id: str
    knight_name: str
    role: str
    why: str  # The subgoal: data from the plan, shown only as a quoted value.


def fingerprint(label: KnightLabel, pending: PendingApproval) -> str:
    display = pending.display
    data = {
        "task": label.parent_task_id,
        "knight": label.knight_id,
        "why": label.why,
        "call": pending.call.id,
        "tool": pending.call.name,
        "arguments": pending.call.arguments,
        "risk": str(pending.risk),
        "fields": list(display.fields) if display is not None else None,
        "details": list(display.details) if display is not None else None,
        "consequence": display.consequence if display is not None else None,
    }
    encoded = json.dumps(data, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("ascii")).hexdigest()


@dataclass(eq=False)
class KnightTicket:
    ticket_id: str
    label: KnightLabel
    pending: PendingApproval
    fingerprint: str
    future: asyncio.Future[tuple[bool, Refuser]]
    state: Literal["open", "approved", "denied", "closed"] = "open"

    def view(self) -> dict[str, str]:
        return {
            "ticket_id": self.ticket_id,
            "knight": self.label.knight_name,
            "knight_id": self.label.knight_id,
            "tool": self.pending.call.name,
            "call_id": self.pending.call.id,
            "state": self.state,
        }


class ApprovalBroker:
    def __init__(self) -> None:
        self._open: dict[str, KnightTicket] = {}
        self.history: deque[KnightTicket] = deque(maxlen=HISTORY)
        self.refusals: deque[tuple[str, str]] = deque(maxlen=HISTORY)
        self._closed_tasks: dict[str, None] = {}
        self._closed_knights: dict[str, None] = {}
        self._event = asyncio.Event()

    def _changed(self) -> None:
        self._event.set()
        self._event = asyncio.Event()

    def watch(self) -> asyncio.Event:
        """Take this before reading `open_tickets`, then wait on it: a change made in between is
        never missed."""
        return self._event

    async def changed(self) -> None:
        """Wait for the next change to the open tickets."""
        await self._event.wait()

    def open_tickets(self) -> list[KnightTicket]:
        # Insertion order: FIFO. An answered ticket leaves the list at once, even before its
        # knight resumes, so it is never shown twice.
        return [t for t in self._open.values() if t.state == "open"]

    async def request(
        self, label: KnightLabel, pending: PendingApproval, *, timeout_s: float
    ) -> ApprovalDecision:
        """File one ticket and wait for the person. Returns a decision bound to this call."""
        call_id = pending.call.id
        if (
            label.parent_task_id in self._closed_tasks
            or label.knight_id in self._closed_knights
            or len(self._open) >= OPEN_LIMIT
        ):
            return ApprovalDecision(call_id=call_id, approved=False, refused_by="system")
        loop = asyncio.get_running_loop()
        ticket = KnightTicket(
            uuid4().hex, label, pending, fingerprint(label, pending), loop.create_future()
        )
        self._open[ticket.ticket_id] = ticket
        self.history.append(ticket)
        self._changed()
        try:
            async with asyncio.timeout(timeout_s):
                approved, refused_by = await ticket.future
        except TimeoutError:
            approved, refused_by = False, "expired"
        finally:
            if ticket.state == "open":
                ticket.state = "closed"
            self._open.pop(ticket.ticket_id, None)
            if not ticket.future.done():
                ticket.future.cancel()
            self._changed()
        # Bound to this knight's exact pending call; no other call can be resolved by it.
        return ApprovalDecision(call_id=call_id, approved=approved, refused_by=refused_by)

    def answer(
        self,
        ticket_id: str,
        approved: bool,
        *,
        source: Source,
        refused_by: Refuser = "person",
        expected: str | None = None,
    ) -> bool:
        """The person's answer to one open ticket. Refused for any other source, an unknown or
        closed ticket, or a fingerprint that no longer matches what was shown."""
        if source not in ANSWER_SOURCES:
            self.refusals.append((ticket_id, f"source {source} cannot answer"))
            return False
        ticket = self._open.get(ticket_id)
        if ticket is None or ticket.state != "open" or ticket.future.done():
            self.refusals.append((ticket_id, "no open ticket with that ID"))
            return False
        if expected is not None and expected != ticket.fingerprint:
            self.refusals.append((ticket_id, "the action changed after it was shown"))
            return False
        ticket.state = "approved" if approved else "denied"
        ticket.future.set_result((approved, "person" if approved else refused_by))
        return True

    def refuse(self, ticket_id: str, refused_by: Refuser) -> bool:
        """Deny one open ticket for a reason that is not the person's click (expiry, the write
        check, a rule, the system). It can only deny."""
        ticket = self._open.get(ticket_id)
        if ticket is None or ticket.state != "open" or ticket.future.done():
            return False
        ticket.state = "denied"
        ticket.future.set_result((False, refused_by))
        return True

    def _close(self, tickets: list[KnightTicket]) -> int:
        for ticket in tickets:
            ticket.state = "closed"
            if not ticket.future.done():
                ticket.future.set_result((False, "system"))
            self._open.pop(ticket.ticket_id, None)
        if tickets:
            self._changed()
        return len(tickets)

    def close_knight(self, knight_id: str) -> int:
        """The knight ended: its open tickets are refused and no new one is accepted."""
        _remember(self._closed_knights, knight_id)
        return self._close([t for t in self._open.values() if t.label.knight_id == knight_id])

    def close_task(self, task_id: str) -> int:
        """The task was cancelled: every open ticket of it is refused and none is accepted."""
        _remember(self._closed_tasks, task_id)
        return self._close([t for t in self._open.values() if t.label.parent_task_id == task_id])
