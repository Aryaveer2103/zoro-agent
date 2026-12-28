"""K.1 desktop and microphone leases (D113.6, roadmap rule 27).

Each resource has at most one holder. A lease is an object kept by trusted code: there is no API
that takes a lease ID, a name or text, so model output can neither grant, transfer nor check one.
A lease has an owner and a bounded lifetime. Every effect on the resource runs through `run`, which
fences it to the exact current lease. Ending a lease (expiry, release, a dead owner, shutdown)
never hands the resource over while an effect may still act: it cancels the effect and waits until
it has really stopped, and only then passes the resource to the next live waiter. An effect that
will not stop within `TEARDOWN_S` makes the resource explicitly unsafe: every waiter is refused
(`lease_resource_unsafe`) until the effect has ended, so nobody acts beside it and the stale owner
cannot keep the resource either. Waiting is FIFO and bounded in time and length; a full queue or a
timeout is an explicit refusal. There is no preemption of a live, unexpired holder. Holding a
lease grants access to the resource only: every effect still goes through policy, the approval
card and isolation.
"""

import asyncio
import contextlib
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Literal
from uuid import uuid4

from zoro.knights.limits import CEILINGS

Resource = Literal["desktop", "microphone"]
RESOURCES: tuple[Resource, ...] = ("desktop", "microphone")
# Tool-name prefixes that need a resource. Trusted code; a model cannot add to it.
_PREFIXES: tuple[tuple[str, Resource], ...] = (("desktop.", "desktop"), ("voice.", "microphone"))
HISTORY = 200
# How long an ended lease's effect may take to stop after cancellation before the resource is
# declared unsafe (fail closed). It also bounds how long a cancelled caller waits for its effect.
TEARDOWN_S = 10.0


def lease_for(tool: str) -> Resource | None:
    for prefix, resource in _PREFIXES:
        if tool.startswith(prefix):
            return resource
    return None


class LeaseRefused(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, eq=False)
class Lease:
    lease_id: str
    resource: str
    owner: str
    expires_at: float


@dataclass(eq=False)
class _Waiter:
    owner: str
    hold_s: float
    alive: Callable[[], bool]
    future: asyncio.Future[Lease]


@dataclass(eq=False)
class _Held:
    lease: Lease
    alive: Callable[[], bool]
    timer: asyncio.TimerHandle | None = None
    ops: set[asyncio.Task[Any]] = field(default_factory=set)  # Effects that may still act.
    ending: str | None = None  # Why the lease may no longer act; set once.
    unsafe: bool = False  # An ended lease's effect did not stop in time.
    unsafe_timer: asyncio.TimerHandle | None = None


@dataclass
class _Slot:
    held: _Held | None = None
    waiters: deque[_Waiter] = field(default_factory=deque)


def _always() -> bool:
    return True


class LeaseManager:
    def __init__(self, *, max_waiters: int = 8):
        self.max_waiters = max_waiters
        self._slots: dict[str, _Slot] = {resource: _Slot() for resource in RESOURCES}
        self._shut = False
        self.history: deque[tuple[str, str, str]] = deque(maxlen=HISTORY)
        self.on_change: Callable[[], None] | None = None

    @staticmethod
    def _now() -> float:
        return asyncio.get_running_loop().time()

    def _slot(self, resource: str) -> _Slot:
        slot = self._slots.get(resource)
        if slot is None:
            raise ValueError("Unknown leased resource")
        return slot

    def _changed(self) -> None:
        if self.on_change is not None:
            self.on_change()

    async def acquire(
        self,
        resource: Resource,
        owner: str,
        *,
        hold_s: float,
        wait_s: float,
        alive: Callable[[], bool] = _always,
    ) -> Lease:
        """Wait at most `wait_s`, in FIFO order, for the resource; hold it at most `hold_s`."""
        slot = self._slot(resource)
        if not 0 < hold_s <= CEILINGS["lease_hold_s"]:
            raise ValueError("Lease lifetime is out of bounds")
        if not 0 <= wait_s <= CEILINGS["lease_wait_s"]:
            raise ValueError("Lease wait is out of bounds")
        if self._shut:
            raise LeaseRefused("lease_manager_shutdown", "Leases are closed")
        self._reap(resource)
        if slot.held is not None and slot.held.unsafe:
            raise _unsafe(resource)
        slot.waiters = deque(w for w in slot.waiters if not w.future.done())
        if slot.held is None and not slot.waiters:
            return self._grant(resource, owner, hold_s, alive)
        if wait_s == 0:
            raise LeaseRefused("lease_busy", f"The {resource} is in use by another knight")
        if len(slot.waiters) >= self.max_waiters:
            raise LeaseRefused(
                "lease_queue_full", f"Too many knights are waiting for the {resource}"
            )
        waiter = _Waiter(owner, hold_s, alive, asyncio.get_running_loop().create_future())
        slot.waiters.append(waiter)
        self.history.append(("wait", resource, owner))
        self._changed()
        try:
            async with asyncio.timeout(wait_s):
                return await asyncio.shield(waiter.future)
        except TimeoutError:
            self._abandon(resource, waiter)
            raise LeaseRefused(
                "lease_wait_timeout", f"Waited too long for the {resource}"
            ) from None
        except BaseException:
            self._abandon(resource, waiter)
            raise

    def _abandon(self, resource: str, waiter: _Waiter) -> None:
        """The waiter stopped waiting (timeout, cancellation, refusal). If the resource was granted
        to it in the meantime, release it at once so it never leaks."""
        slot = self._slots[resource]
        with contextlib.suppress(ValueError):
            slot.waiters.remove(waiter)
        if waiter.future.done() and not waiter.future.cancelled():
            if waiter.future.exception() is None:
                self.release(waiter.future.result())
        else:
            waiter.future.cancel()
        self._changed()

    def _grant(self, resource: str, owner: str, hold_s: float, alive: Callable[[], bool]) -> Lease:
        lease = Lease(uuid4().hex, resource, owner, self._now() + hold_s)
        held = _Held(lease, alive)
        held.timer = asyncio.get_running_loop().call_at(lease.expires_at, self._expire, lease)
        self._slots[resource].held = held
        self.history.append(("grant", resource, owner))
        self._changed()
        return lease

    def _expire(self, lease: Lease) -> None:
        slot = self._slots[lease.resource]
        if slot.held is not None and slot.held.lease is lease:
            self._end(lease.resource, "expire")

    def _end(self, resource: str, why: str) -> None:
        """The holder may no longer act. Hand over at once only if no effect is in flight;
        otherwise stop the effects and hand over when the last one has really ended."""
        held = self._slots[resource].held
        if held is None:
            return
        if held.ending is None:
            held.ending = why
            self.history.append((why, resource, held.lease.owner))
            if held.timer is not None:
                held.timer.cancel()
        if not held.ops:
            self._drop(resource)
            return
        for task in held.ops:
            task.cancel()
        if held.unsafe_timer is None and not held.unsafe:
            held.unsafe_timer = asyncio.get_running_loop().call_later(
                TEARDOWN_S, self._mark_unsafe, held
            )
        self._changed()

    def _mark_unsafe(self, held: _Held) -> None:
        """An ended lease's effect has not stopped: refuse every waiter, fail closed."""
        slot = self._slots[held.lease.resource]
        if slot.held is not held or not held.ops:
            return
        if held.ending is None:
            held.ending = "abandoned"
            self.history.append(("abandoned", held.lease.resource, held.lease.owner))
        held.unsafe = True
        self.history.append(("unsafe", held.lease.resource, held.lease.owner))
        while slot.waiters:
            waiter = slot.waiters.popleft()
            if not waiter.future.done():
                waiter.future.set_exception(_unsafe(held.lease.resource))
        self._changed()

    def _op_done(self, held: _Held, task: asyncio.Task[Any]) -> None:
        held.ops.discard(task)
        slot = self._slots[held.lease.resource]
        if held.ending is not None and not held.ops and slot.held is held:
            self.history.append(("stopped", held.lease.resource, held.lease.owner))
            self._drop(held.lease.resource)

    def _drop(self, resource: str) -> None:
        """Remove the holder and hand over to the first live waiter. Only called when no effect
        of the holder can still act."""
        slot = self._slots[resource]
        held, slot.held = slot.held, None
        if held is not None:
            if held.timer is not None:
                held.timer.cancel()
            if held.unsafe_timer is not None:
                held.unsafe_timer.cancel()
        while slot.waiters and not self._shut:
            waiter = slot.waiters.popleft()
            if waiter.future.done():
                continue
            if not waiter.alive():
                waiter.future.set_exception(LeaseRefused("lease_owner_gone", "The knight ended"))
                continue
            waiter.future.set_result(
                self._grant(resource, waiter.owner, waiter.hold_s, waiter.alive)
            )
            break
        self._changed()

    def _reap(self, resource: str) -> None:
        held = self._slots[resource].held
        if held is None or held.ending is not None:
            return
        if not held.alive():
            self._end(resource, "reap_dead")
        elif self._now() >= held.lease.expires_at:
            self._end(resource, "expire")

    def holder(self, resource: str) -> Lease | None:
        self._slot(resource)
        self._reap(resource)
        held = self._slots[resource].held
        return held.lease if held is not None else None

    def _current(self, lease: Any) -> _Held | None:
        if not isinstance(lease, Lease) or lease.resource not in self._slots:
            return None
        self._reap(lease.resource)
        held = self._slots[lease.resource].held
        if held is None or held.lease is not lease or held.ending is not None:
            return None
        return held

    def valid(self, lease: Any) -> bool:
        """True only for the exact lease object currently held, unexpired, by a live owner."""
        return self._current(lease) is not None

    async def run[T](self, lease: Lease, effect: Callable[[], Awaitable[T]]) -> T:
        """Run one effect fenced to this exact, still-valid lease. If the lease ends meanwhile,
        the effect is cancelled and the caller gets `lease_expired` only after it has stopped;
        the resource passes on only then. If the caller is cancelled, the effect is stopped and
        awaited (at most `TEARDOWN_S`, after which the resource is unsafe) before re-raising."""
        held = self._current(lease)
        if held is None:
            raise LeaseRefused("lease_lost", f"The {lease.resource} lease is not held; nothing ran")
        task: asyncio.Task[T] = asyncio.get_running_loop().create_task(_call(effect))
        held.ops.add(task)
        cancelled = False
        try:
            while not task.done():
                try:
                    if cancelled:
                        async with asyncio.timeout(TEARDOWN_S):
                            await asyncio.wait([task])
                    else:
                        await asyncio.wait([task])
                except asyncio.CancelledError:
                    cancelled = True
                    task.cancel()
                except TimeoutError:
                    self._mark_unsafe(held)
                    break  # Fail closed: the resource stays unavailable until it really ends.
        finally:
            if task.done():
                self._op_done(held, task)
            else:
                task.add_done_callback(lambda done: self._op_done(held, done))
        if cancelled:
            raise asyncio.CancelledError
        if held.ending is not None:
            # Stopped (or finished regardless) after the lease ended: the effect is uncertain.
            raise LeaseRefused(
                "lease_expired",
                f"The {lease.resource} lease ended during the action; it was stopped",
            )
        return task.result()

    def release(self, lease: Any) -> bool:
        if not isinstance(lease, Lease) or lease.resource not in self._slots:
            return False
        held = self._slots[lease.resource].held
        if held is None or held.lease is not lease:
            return False
        self._end(lease.resource, "release")
        return True

    def release_owner(self, owner: str) -> int:
        """Release every lease the owner holds and stop its waits. Returns leases released."""
        count = 0
        for resource, slot in self._slots.items():
            for waiter in list(slot.waiters):
                if waiter.owner == owner:
                    slot.waiters.remove(waiter)
                    if not waiter.future.done():
                        waiter.future.set_exception(
                            LeaseRefused("lease_released", "The knight's leases were released")
                        )
            if slot.held is not None and slot.held.lease.owner == owner:
                self._end(resource, "release")
                count += 1
        self._changed()
        return count

    def shutdown(self) -> None:
        """Release every lease, refuse every waiter, and refuse every later acquire."""
        self._shut = True
        for resource, slot in self._slots.items():
            while slot.waiters:
                waiter = slot.waiters.popleft()
                if not waiter.future.done():
                    waiter.future.set_exception(
                        LeaseRefused("lease_manager_shutdown", "Leases are closed")
                    )
            if slot.held is not None:
                self._end(resource, "release")
        self._changed()

    def view(self) -> dict[str, Any]:
        shown: dict[str, Any] = {}
        for resource in RESOURCES:
            lease = self.holder(resource)
            held = self._slots[resource].held
            shown[resource] = (
                None
                if lease is None or held is None
                else {
                    "owner": lease.owner,
                    "expires_in_s": round(max(0.0, lease.expires_at - self._now()), 1),
                    "state": "unsafe" if held.unsafe else "ending" if held.ending else "held",
                }
            )
        shown["waiting"] = {
            resource: [w.owner for w in self._slots[resource].waiters if not w.future.done()]
            for resource in RESOURCES
        }
        return shown


def _unsafe(resource: str) -> LeaseRefused:
    return LeaseRefused(
        "lease_resource_unsafe",
        f"An earlier action on the {resource} did not stop; nobody can use it until it has",
    )


async def _call[T](effect: Callable[[], Awaitable[T]]) -> T:
    return await effect()
