"""9.2 task budgets (D119.4-5): hard call/time/token bounds and a reported-cost stopping threshold.

One `TaskBudget` belongs to one task and is shared by every attempt of it (an escalation never
resets it). `BudgetedProvider` admits each model call synchronously (no await between the check
and the charge, so concurrent callers cannot overshoot a cap), charges it before it is sent and
never refunds it. Machine time is what the runtime measures, with human approval time excluded as
the run deadline excludes it (D21); each call is also bounded by what is left and by any parent
(knight) deadline. Token and cost totals are UNKNOWN (None) as soon as one call does not report
them, fails or is cancelled; with a cap set on that total the next call refuses.

Output (D122): with a token cap, each call is sent with an output limit no larger than what is
left of the cap after its input reservation, and only to a provider that declares it sends that
limit (`bounds_output`); any other provider is refused while a token cap is set, with the reason
on the card and in the work view. A provider that reports more output than its limit anyway is
recorded as an overshoot and stops further calls.
"""

import asyncio
import time
from collections.abc import Callable
from typing import TYPE_CHECKING

from zoro.agent.context import input_bytes
from zoro.contracts import Usage
from zoro.intelligence.generative.base import (
    Generation,
    GenerationRequest,
    GenerativeModelProvider,
    ProviderError,
)
from zoro.routing.settings import RouteBudget

if TYPE_CHECKING:
    from zoro.knights.limits import Budget

_WORDS = {
    "model_calls": "model calls",
    "machine_s": "time",
    "deadline": "time",
    "tokens": "tokens",
    "cost_usd": "cost",
    "token_overshoot": "tokens",
}
UNBOUNDED = (
    "This model's adapter cannot limit how much it writes, so the task's token cap cannot be "
    "kept; nothing was sent"
)


def bounds_output(provider: object) -> bool:
    """D122: True only when the provider declares that it sends a request's output limit. The
    workspace admission check passes requests through unchanged, so it is read through."""
    from zoro.tools.workspace.tools import WorkspaceAdmissionProvider

    while isinstance(provider, WorkspaceAdmissionProvider):
        provider = provider.provider
    return getattr(provider, "bounds_output", False) is True


class TaskBudget:
    def __init__(
        self,
        caps: RouteBudget,
        *,
        clock: Callable[[], float] = time.monotonic,
        deadline: float | None = None,
        call_limit: int | None = None,
    ):
        self.caps = caps
        self.clock = clock
        self.deadline = deadline  # Absolute, from a parent knight's budget.
        limit = caps.model_calls if call_limit is None else min(caps.model_calls, call_limit)
        self.limit = {"model_calls": max(0, limit)}
        self.used = {"model_calls": 0}
        self.machine_used = 0.0  # Finished attempts, from the runtime's own measurement.
        self._live_model_s = 0.0  # Model time inside the current attempt.
        self.tokens_used: int | None = 0
        self.tokens_reserved = 0
        self.cost_used: float | None = 0.0
        self.in_flight = 0
        self.overshoot = False
        self.exhausted: str | None = None
        self.refused: str | None = None  # Why no call could be sent at all (D122).

    @classmethod
    def within(cls, caps: RouteBudget, parent: "Budget") -> "TaskBudget":
        """A route budget inside a knight: never more calls or time than the knight has left."""
        return cls(
            caps,
            clock=parent.clock,
            deadline=parent.deadline,
            call_limit=parent.remaining("model_calls"),
        )

    # Time.

    def machine_left(self) -> float:
        return max(0.0, self.caps.machine_s - self.machine_used - self._live_model_s)

    def add_machine_s(self, seconds: float) -> None:
        """One attempt ended: add its machine time (elapsed minus human wait). Never resets."""
        self.machine_used += max(0.0, seconds)
        self._live_model_s = 0.0

    def call_timeout(self) -> float:
        left = self.machine_left()
        if self.deadline is not None:
            left = min(left, self.deadline - self.clock())
        return left

    # Admission (synchronous: the whole check and charge happens without an await).

    def _refuse(self, dimension: str, code: str = "route_budget_exhausted") -> ProviderError:
        if code == "route_budget_exhausted":
            self.exhausted = self.exhausted or dimension
        word = _WORDS.get(dimension, dimension)
        if code == "route_budget_exhausted":
            text = f"The task's routing budget is used up ({word}); nothing more is sent"
        else:
            text = f"The task's {word} are UNKNOWN, so its {word} cap cannot be kept; I stopped"
        return ProviderError(code, text)

    def admit(self, request_bytes: int) -> tuple[int, int | None]:
        """Charge one call before it is sent; return its token reservation and, under a token
        cap, its output limit (at most what is left of the cap after the input reservation)."""
        caps = self.caps
        if self.used["model_calls"] >= self.limit["model_calls"]:
            raise self._refuse("model_calls")
        if self.machine_left() <= 0:
            raise self._refuse("machine_s")
        if self.deadline is not None and self.clock() >= self.deadline:
            raise self._refuse("deadline")
        reserve, limit = 0, None
        if caps.tokens is not None:
            if self.tokens_used is None:
                raise self._refuse("tokens", "route_budget_tokens_unknown")
            if self.overshoot:
                raise self._refuse("token_overshoot")
            left = caps.tokens - self.tokens_used - self.tokens_reserved - max(0, request_bytes)
            limit = min(caps.output_reserve_tokens, left)
            if limit < 1:
                raise self._refuse("tokens")
            reserve = max(0, request_bytes) + limit
        if caps.cost_usd is not None:
            if self.cost_used is None:
                raise self._refuse("cost_usd", "route_budget_cost_unknown")
            if self.cost_used >= caps.cost_usd:
                raise self._refuse("cost_usd")
        self.used["model_calls"] += 1
        self.tokens_reserved += reserve
        self.in_flight += 1
        return reserve, limit

    def settle(self, reserve: int, usage: Usage | None) -> None:
        """A call ended. `None` means it failed or was cancelled: its usage is UNKNOWN."""
        self.in_flight -= 1
        self.tokens_reserved -= reserve
        known = (
            usage is not None and usage.input_tokens is not None and usage.output_tokens is not None
        )
        if not known or self.tokens_used is None:
            self.tokens_used = None
        else:
            assert usage is not None and usage.input_tokens is not None
            assert usage.output_tokens is not None
            spent = usage.input_tokens + usage.output_tokens
            self.tokens_used += spent
            if self.caps.tokens is not None and spent > reserve:
                self.overshoot = True
                self.exhausted = self.exhausted or "token_overshoot"
        if usage is None or usage.cost_usd is None or self.cost_used is None:
            self.cost_used = None
        else:
            self.cost_used += usage.cost_usd

    # Display (the card and the work view).

    def view(self) -> dict[str, object]:
        return {
            "model_calls": {"used": self.used["model_calls"], "limit": self.limit["model_calls"]},
            "machine_s": {
                "used": round(self.machine_used + self._live_model_s, 1),
                "limit": self.caps.machine_s,
            },
            "tokens": {"used": self.tokens_used, "limit": self.caps.tokens},
            "cost_usd": {"used": self.cost_used, "limit": self.caps.cost_usd},
            "exhausted": self.exhausted,
            "overshoot": self.overshoot,
            "refused": self.refused,
        }

    def line(self) -> str:
        caps = self.caps
        calls = f"{self.used['model_calls']} of {self.limit['model_calls']} model calls"
        seconds = f"{self.machine_used + self._live_model_s:.0f} s of {caps.machine_s:g} s"
        tokens = "tokens UNKNOWN" if self.tokens_used is None else f"{self.tokens_used:,} tokens"
        tokens += f" of {caps.tokens:,}" if caps.tokens is not None else " (no cap)"
        cost = "cost UNKNOWN" if self.cost_used is None else f"cost ${self.cost_used:.4f}"
        cost += f" of ${caps.cost_usd:g}" if caps.cost_usd is not None else ", no cost cap"
        if caps.cost_usd is not None:
            cost += "; the crossing call is the last, and its size is bounded by the token cap"
        parts = (calls, seconds, tokens, cost)
        return " · ".join(parts if self.refused is None else (*parts, self.refused))


class BudgetedProvider:
    """Admits, bounds and settles each call against a `TaskBudget`. It never retries a failed
    call and never changes provider: a failure goes back to the runtime exactly as it came."""

    def __init__(self, inner: GenerativeModelProvider, budget: TaskBudget):
        self.inner, self.budget = inner, budget

    async def generate(self, request: GenerationRequest) -> Generation:
        budget = self.budget
        if budget.caps.tokens is not None and not bounds_output(self.inner):
            budget.refused = UNBOUNDED  # Before admission: nothing is charged or sent.
            raise ProviderError("route_output_unbounded", UNBOUNDED)
        reserve, limit = budget.admit(input_bytes(request))
        request = self._bound(request, limit)
        started = budget.clock()
        bound = asyncio.timeout(max(0.0, budget.call_timeout()))
        try:
            async with bound:
                generation = await self.inner.generate(request)
        except TimeoutError:
            budget.settle(reserve, None)
            if bound.expired():
                raise budget._refuse("machine_s") from None
            raise
        except BaseException:  # Failed or cancelled: charged, and its usage is UNKNOWN.
            budget.settle(reserve, None)
            raise
        finally:
            budget._live_model_s += max(0.0, budget.clock() - started)
        budget.settle(reserve, generation.usage)
        return generation

    @staticmethod
    def _bound(request: GenerationRequest, limit: int | None) -> GenerationRequest:
        """The request with its output limit lowered to `limit`; unchanged without a token cap."""
        if limit is None:
            return request
        if request.max_output_tokens is not None:
            limit = min(limit, request.max_output_tokens)
        return request.model_copy(update={"max_output_tokens": limit})
