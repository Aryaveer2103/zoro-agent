"""The fuel gauge (D152): an estimate before a task, live use, and a hard limit."""

import asyncio
from collections.abc import Sequence
from statistics import median

from zoro.agent.state import AgentState
from zoro.contracts import Usage
from zoro.intelligence.generative.base import (
    Generation,
    GenerationRequest,
    GenerativeModelProvider,
    ProviderError,
)

DEFAULT_LIMIT = 400_000
_CHARS_PER_TOKEN = 3  # Low on purpose: an estimate that is too high stops too early, not too late.
_ANSWER = 1500


def calls(state: AgentState) -> int:
    """How often a model was really asked. A step from a saved shortcut or an exact command asks
    none, and its usage says so."""
    return state.model_calls - sum(u.model_calls == 0 for u in state.usage)


def tokens(usage: Sequence[Usage]) -> int | None:
    """None when any call did not report: a partial sum would look like the whole."""
    counts = [(u.input_tokens, u.output_tokens) for u in usage if u.model_calls != 0]
    if any(i is None or o is None for i, o in counts):
        return None
    return sum((i or 0) + (o or 0) for i, o in counts)


def cost(usage: Sequence[Usage]) -> float | None:
    if any(u.cost_usd is None for u in usage):
        return None
    return sum(u.cost_usd or 0.0 for u in usage)


def estimate(past: Sequence[int], catalog_bytes: int, max_iterations: int) -> tuple[int, int, str]:
    """(low, high, where it comes from) in tokens. A guess, and called one."""
    known = sorted(n for n in past if n > 0)[-200:]
    if len(known) >= 5:
        low, high = known[len(known) // 4], known[(len(known) * 9) // 10]
        return low, max(high, low), f"your last {len(known)} tasks"
    one = catalog_bytes // _CHARS_PER_TOKEN + _ANSWER
    return one * 2, one * max(3, max_iterations // 2), "the size of the tools and a few steps"


def middle(past: Sequence[int]) -> int | None:
    return int(median(past)) if past else None


class Fuel:
    """Counts what one task has used. An unreported call is counted from its size, so a provider
    that reports nothing cannot run past the limit."""

    def __init__(self, limit: int = DEFAULT_LIMIT):
        if limit < 1000:
            raise ValueError("The limit must be at least 1,000 tokens")
        self.limit, self.used, self.guessed = limit, 0, False

    def add(self, usage: Usage, request_bytes: int) -> None:
        if usage.model_calls == 0:
            return  # Zoro's own code; no model was asked.
        if usage.input_tokens is None or usage.output_tokens is None:
            self.guessed = True
            self.used += request_bytes // _CHARS_PER_TOKEN + _ANSWER
        else:
            self.used += usage.input_tokens + usage.output_tokens

    def view(self, state: AgentState | None = None) -> dict[str, object]:
        return {
            "used": self.used,
            "limit": self.limit,
            "guessed": self.guessed,
            "calls": calls(state) if state is not None else 0,
        }


class FueledProvider:
    """Refuses the next call once the limit is reached; the running call is never cut off."""

    def __init__(self, inner: GenerativeModelProvider, fuel: Fuel):
        self.inner, self.fuel = inner, fuel

    def spend(self, usage: Usage) -> bool:
        """For an engine, which makes its own calls: False once the limit is reached."""
        self.fuel.add(usage, 0)
        return self.fuel.used < self.fuel.limit

    async def generate(self, request: GenerationRequest) -> Generation:
        size = len(request.model_dump_json(exclude={"pictures"}).encode("utf-8"))
        if self.fuel.used + size // _CHARS_PER_TOKEN > self.fuel.limit:
            raise ProviderError(
                "token_limit",
                f"This task reached its limit of {self.fuel.limit:,} tokens; nothing more was sent",
            )
        try:
            result = await self.inner.generate(request)
        except ProviderError as exc:
            if exc.code in {"invalid_model_output", "provider_bad_response", "provider_timeout"}:
                self.fuel.add(Usage(), size)  # An answer came, or may have: it was paid for.
            raise
        except asyncio.CancelledError:
            self.fuel.add(Usage(), size)  # Cut off by a time limit or a stop: it was sent.
            raise
        self.fuel.add(result.usage, size)
        return result
