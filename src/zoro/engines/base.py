"""What Zoro needs from an agent program, whoever made it.

An engine runs its own loop. It is never used as a plain model behind Zoro's loop. Everything it
says is untrusted: text is an answer to check, a tool call is a proposal, and neither is ever an
approval."""

from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol

from zoro.contracts import JsonObject, Picture, Usage
from zoro.intelligence.generative.base import Generation, GenerationRequest, ProviderError


class EngineError(Exception):
    """Fixed words only: the program's own output may hold anything."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class EngineStatus:
    """For the picker. `next` is the one thing to do when it is not ready."""

    installed: bool
    signed_in: bool = False
    version: str | None = None
    next: str = ""
    left: tuple[str, ...] = ()  # New names in its settings folder; it is off until they are seen.

    @property
    def ready(self) -> bool:
        return self.installed and self.signed_in and not self.next


@dataclass(frozen=True)
class ToolOffer:
    name: str
    description: str
    arguments: JsonObject
    reads: bool


@dataclass(frozen=True)
class ToolAnswer:
    text: str
    error: bool = False
    picture: Picture | None = None


# (tool name, arguments, the program's own ID of this use, if it gives one)
Call = Callable[[str, JsonObject, str | None], Awaitable[ToolAnswer]]


@dataclass(frozen=True)
class Job:
    """One task. `tools` is asked again whenever the offer changes."""

    model: str
    instructions: str
    tools: Callable[[], list[ToolOffer]]
    call: Call
    effort: Literal["low", "medium", "high"] | None = None
    # Every tool of the task, also those that are not described yet, for a program that reads the
    # list only once.
    every: Callable[[], list[ToolOffer]] | None = None


# What a running engine reports, in order.


@dataclass(frozen=True)
class Began:
    """A new model message: calls belonging to it were all chosen before any of them ran."""

    message: str


@dataclass(frozen=True)
class Uses:
    message: str
    use: str


@dataclass(frozen=True)
class Writes:
    """More text of the running message."""

    text: str


@dataclass(frozen=True)
class Spent:
    """The end of a model message. `whole`: every use of a tool in it was told before this."""

    message: str
    usage: Usage
    whole: bool = True


@dataclass(frozen=True)
class Answered:
    """The engine ended its turn. The text is its whole last message."""

    text: str


@dataclass(frozen=True)
class Refused:
    """The turn ended with an error. `limit`: the plan's allowance is used up."""

    code: str
    message: str
    limit: bool = False


Event = Began | Uses | Writes | Spent | Answered | Refused


class Running(Protocol):
    """One warm program for one job. After `Answered` it takes another message."""

    async def send(self, text: str) -> None: ...
    def events(self) -> AsyncIterator[Event]: ...
    async def tools_changed(self) -> None: ...
    async def stop(self) -> None: ...


class Engine(Protocol):
    @property
    def id(self) -> str: ...
    @property
    def name(self) -> str: ...
    @property
    def models(self) -> tuple[str, ...]: ...
    def find(self) -> Path | None: ...
    async def status(self) -> EngineStatus: ...
    def sign_in(self) -> list[str]:
        """The vendor's own sign-in command. Zoro may start it; it never sees what is typed."""
        ...

    def allow(self) -> None:
        """The person knows what appeared in the program's settings folder: it may run again."""
        ...

    def called(self, tool: str) -> str:
        """The name by which the program's model must call one of Zoro's tools."""
        ...

    async def start(self, job: Job) -> Running:
        """Begin a job. There is no hidden second try. To go on after the program ended, the
        runtime starts a new one and gives it Zoro's own record of what was done."""
        ...


@dataclass
class EngineModel:
    """What the model picker hands out for an engine. It has no `generate` that works: a
    subscription agent is not a plain model."""

    engine: Engine
    model: str
    effort: Literal["low", "medium", "high"] | None = None

    async def generate(self, request: GenerationRequest) -> Generation:
        raise ProviderError(
            "engine_only",
            f"{self.engine.name} works only as a whole assistant for a task. "
            "Choose an API key or a model on this computer for this",
        )


def engine_of(model: object) -> EngineModel | None:
    """The engine inside the wrappers that a session or a task puts around its model."""
    for _ in range(8):
        if isinstance(model, EngineModel):
            return model
        inner = next(
            (
                getattr(model, name)
                for name in ("provider", "inner", "current", "active")
                if getattr(model, name, None) is not None
            ),
            None,
        )
        if inner is None:
            return None
        model = inner
    return None
