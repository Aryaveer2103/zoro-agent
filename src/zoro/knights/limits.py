"""K.1 limits and budgets (D113.4-5). Trusted counters only; nothing here reads model output.

A coordinator budget bounds the aggregate of its knights. A knight reserves at most what its
parent has left when it starts; closing it returns the unused reservation and adds its real use.
A parent's own charges (a planner call) count reservations as spent, so the parent can never
spend credits a child may still use. A parent's use only grows: there is no reset, so a retry,
restart or new knight reserves again from what is left. Tokens and cost are recorded when a
provider reports them and are UNKNOWN otherwise.
"""

import time
from collections.abc import Callable
from typing import Literal

from pydantic import ConfigDict, Field

from zoro.contracts import Model

Dimension = Literal["model_calls", "tool_calls", "output_bytes"]
DIMENSIONS: tuple[Dimension, ...] = ("model_calls", "tool_calls", "output_bytes")

# Code ceilings: configuration can lower a limit, never raise it past these.
CEILINGS = {
    "max_concurrent": 4,
    "max_knights": 8,
    "max_depth": 1,
    "wall_s": 1800,
    "model_calls": 200,
    "tool_calls": 400,
    "output_bytes": 262144,
    "lease_hold_s": 600,
    "lease_wait_s": 120,
}
SECTION_BYTES = 4096  # Merged output per subgoal.
MERGED_BYTES = 24000  # Merged output in total (the Phase 8 report bound).


class _Frozen(Model):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class KnightSettings(_Frozen):
    """Knights are OFF by default (build-first rule 3.4). Only an explicit owner start turns them
    on, for one task; nothing stores "on"."""

    enabled: bool = False


class TaskLimits(_Frozen):
    max_concurrent: int = Field(default=3, ge=1, le=CEILINGS["max_concurrent"])
    max_knights: int = Field(default=6, ge=1, le=CEILINGS["max_knights"])
    max_depth: int = Field(default=1, ge=1, le=CEILINGS["max_depth"])
    wall_s: float = Field(default=900, gt=0, le=CEILINGS["wall_s"], allow_inf_nan=False)
    model_calls: int = Field(default=60, ge=1, le=CEILINGS["model_calls"])
    tool_calls: int = Field(default=120, ge=0, le=CEILINGS["tool_calls"])
    output_bytes: int = Field(default=65536, ge=256, le=CEILINGS["output_bytes"])
    lease_hold_s: float = Field(default=120, gt=0, le=CEILINGS["lease_hold_s"])
    lease_wait_s: float = Field(default=30, ge=0, le=CEILINGS["lease_wait_s"])
    approval_s: float = Field(default=600, gt=0, le=600)


class KnightBudget(_Frozen):
    wall_s: float = Field(default=300, gt=0, le=CEILINGS["wall_s"], allow_inf_nan=False)
    model_calls: int = Field(default=16, ge=1, le=CEILINGS["model_calls"])
    tool_calls: int = Field(default=32, ge=0, le=CEILINGS["tool_calls"])
    output_bytes: int = Field(default=16384, ge=256, le=CEILINGS["output_bytes"])


class BudgetExhausted(Exception):
    def __init__(self, dimension: str):
        super().__init__(f"Budget exhausted: {dimension}")
        self.dimension = dimension


class Budget:
    """One trusted budget. `reserve` makes a child bounded by what this one has left."""

    def __init__(
        self,
        *,
        wall_s: float,
        model_calls: int,
        tool_calls: int,
        output_bytes: int,
        clock: Callable[[], float] = time.monotonic,
        parent: "Budget | None" = None,
        deadline: float | None = None,
        name: str = "task",
    ):
        self.name = name
        self.clock = clock
        self.parent = parent
        self.limit: dict[str, int] = {
            "model_calls": model_calls,
            "tool_calls": tool_calls,
            "output_bytes": output_bytes,
        }
        self.used: dict[str, int] = dict.fromkeys(DIMENSIONS, 0)
        self.reserved: dict[str, int] = dict.fromkeys(DIMENSIONS, 0)
        self.wall_s = wall_s
        self.deadline = clock() + wall_s if deadline is None else deadline
        self.children: list[Budget] = []
        self.closed = False
        self.exhausted: str | None = None
        self.tokens: int | None = None
        self._tokens_seen = False
        self._tokens_unknown = False
        self.cost_usd: float | None = None
        self._cost_seen = False
        self._cost_unknown = False

    def remaining(self, dimension: str) -> int:
        return self.limit[dimension] - self.used[dimension] - self.reserved[dimension]

    def seconds_left(self) -> float:
        return self.deadline - self.clock()

    def charge(self, dimension: Dimension, amount: int = 1, *, wall: bool = True) -> None:
        if self.closed:
            raise BudgetExhausted("closed")
        if wall and self.seconds_left() <= 0:
            self.exhausted = "wall_s"
            raise BudgetExhausted("wall_s")
        # Reserved credits count as spent: a child may still use them.
        if amount < 0 or amount > self.remaining(dimension):
            self.exhausted = dimension
            raise BudgetExhausted(dimension)
        self.used[dimension] += amount

    def add_tokens(self, tokens: int | None) -> None:
        """A total of reported tokens; one unknown report makes the total UNKNOWN (None)."""
        if tokens is None:
            self._tokens_unknown = True
        else:
            self._tokens_seen = True
            self.tokens = (self.tokens or 0) + tokens
        if self._tokens_unknown:
            self.tokens = None

    def add_cost(self, cost: float | None) -> None:
        """A total of reported cost; one unknown report makes the total UNKNOWN (None)."""
        if cost is None:
            self._cost_unknown = True
        else:
            self._cost_seen = True
            self.cost_usd = (self.cost_usd or 0.0) + cost
        if self._cost_unknown:
            self.cost_usd = None

    def reserve(self, asked: "KnightBudget", name: str) -> "Budget":
        """A child budget of min(asked, remaining) in every dimension, ending no later than this
        budget's deadline. Refuses when nothing is left in any dimension or time has run out."""
        if self.closed:
            raise BudgetExhausted("closed")
        if self.seconds_left() <= 0:
            raise BudgetExhausted("wall_s")
        sizes = {
            "model_calls": min(asked.model_calls, self.remaining("model_calls")),
            "tool_calls": min(asked.tool_calls, self.remaining("tool_calls")),
            "output_bytes": min(asked.output_bytes, self.remaining("output_bytes")),
        }
        for dimension in ("model_calls", "output_bytes"):
            if sizes[dimension] <= 0:
                raise BudgetExhausted(dimension)
        if asked.tool_calls > 0 and sizes["tool_calls"] <= 0:
            raise BudgetExhausted("tool_calls")
        for dimension, size in sizes.items():
            self.reserved[dimension] += size
        child = Budget(
            wall_s=asked.wall_s,
            clock=self.clock,
            parent=self,
            deadline=min(self.clock() + asked.wall_s, self.deadline),
            name=name,
            **sizes,
        )
        self.children.append(child)
        return child

    def close(self) -> None:
        """Return the unused reservation to the parent and add the real use. Idempotent."""
        if self.closed:
            return
        for child in list(self.children):
            child.close()
        self.closed = True
        parent = self.parent
        if parent is not None:
            for dimension in DIMENSIONS:
                parent.reserved[dimension] -= self.limit[dimension]
                parent.used[dimension] += self.used[dimension]
            if self._tokens_unknown or self._tokens_seen:
                parent.add_tokens(None if self._tokens_unknown else self.tokens)
            if self._cost_unknown or self._cost_seen:
                parent.add_cost(None if self._cost_unknown else self.cost_usd)

    def live(self) -> dict[str, int]:
        """Use so far including open children (for display and for the aggregate check)."""
        totals = dict(self.used)
        for child in self.children:
            if not child.closed:
                for dimension, value in child.live().items():
                    totals[dimension] += value
        return totals

    def view(self) -> dict[str, dict[str, float]]:
        live = self.live()
        shown: dict[str, dict[str, float]] = {
            dimension: {"used": live[dimension], "limit": self.limit[dimension]}
            for dimension in DIMENSIONS
        }
        shown["wall_s"] = {
            "used": round(max(0.0, self.wall_s - max(0.0, self.seconds_left())), 1),
            "limit": self.wall_s,
        }
        return shown
