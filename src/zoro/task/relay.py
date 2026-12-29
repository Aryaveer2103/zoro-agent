"""Relay (D153): when a model reaches its limit, the same task goes on with the next model in the
person's own list. Off until they make that list, and always shown.

Only a refused model call is handed over. A model call changes nothing in the world, and the task's
record goes along, so no action is repeated: what may have happened stays recorded as it was."""

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass

from zoro.engines.base import engine_of
from zoro.intelligence.generative.base import (
    Generation,
    GenerationRequest,
    GenerativeModelProvider,
    ProviderError,
)
from zoro.intelligence.generative.vision import sees_images

MAX_MODELS = 5


@dataclass(frozen=True)
class Handover:
    before: str
    after: str
    why: str


class RelayProvider:
    """One task's models, in order. A model that reached its limit is not asked again."""

    def __init__(
        self,
        first: GenerativeModelProvider,
        name: str,
        others: Sequence[str],
        build: Callable[[str], Awaitable[GenerativeModelProvider]],
        tell: Callable[[Handover], None],
    ):
        self._current, self.name = first, name
        self._others = [o for o in dict.fromkeys(others) if o != name][:MAX_MODELS]
        self._build, self._tell = build, tell
        self.handovers: list[Handover] = []

    @property
    def active(self) -> GenerativeModelProvider:
        return self._current

    async def hand_over(self, why: str) -> bool:
        """An engine reached its limit: whether another model on the list goes on."""
        if not self._others:
            return False
        try:
            await self._next(why, engines=True)
        except ProviderError:
            return False
        return True

    async def generate(self, request: GenerationRequest) -> Generation:
        while True:
            asked = request
            if self.handovers and request.pictures and not sees_images(self.name):
                asked = request.model_copy(update={"pictures": []})
            try:
                return await self._current.generate(asked)
            except ProviderError as exc:
                if not exc.limit or not self._others:
                    raise
                why = str(exc)
            await self._next(why)

    async def _next(self, why: str, *, engines: bool = False) -> None:
        """An engine runs a loop of its own, so it cannot take over a step of Zoro's loop."""
        while self._others:
            name = self._others.pop(0)
            try:
                provider = await self._build(name)
            except (ValueError, ProviderError):
                continue  # Its key is gone or it is unknown: the one after it.
            if not engines and engine_of(provider) is not None:
                continue
            step = Handover(self.name, name, why)
            self._current, self.name = provider, name
            self.handovers.append(step)
            self._tell(step)
            return
        raise ProviderError("provider_rate_limited", f"{why}; no other model on your list is ready")
