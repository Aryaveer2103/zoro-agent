"""Deterministic fakes for Phase K tests: scripted knight brains, fake per-knight tools with an
independent effect log, a fake isolation that tracks live processes, and a fake owner.

Nothing here calls a model, the network or a real desktop. The effect log is the test's own
independent observer of what actually happened; it is never read by the code under test.
"""

import asyncio
import json
from collections.abc import Callable
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from typing import Any

from pydantic import Field

from zoro.contracts import Model, Usage
from zoro.intelligence.generative.base import Generation, GenerationRequest
from zoro.isolation.models import RunRequest, RunResult
from zoro.knights.runtime import KnightContext, KnightResources
from zoro.persona import templates
from zoro.policy.risk import ActionRisk
from zoro.tools.base import ApprovalDisplay, Tool, ToolError
from zoro.tools.registry import ToolRegistry

Step = dict[str, Any] | Callable[[GenerationRequest], dict[str, Any]]


def tool(name: str, **arguments: Any) -> dict[str, Any]:
    return {"kind": "tool", "call": {"name": name, "arguments": arguments}}


def finish(text: str = "done", cite: bool = False) -> Step:
    if not cite:
        return {"kind": "finish", "result": text}

    def cited(request: GenerationRequest) -> dict[str, Any]:
        ids = request.context.get("available_evidence_call_ids") or []
        return {"kind": "finish", "result": text, "evidence_call_ids": list(ids)[-2:]}

    return cited


class Brain:
    """A scripted knight brain. `hold` blocks inside generate until released (to cancel a knight
    during a model call). Usage tokens stay UNKNOWN unless `tokens` is given."""

    def __init__(self, *steps: Step, hold: asyncio.Event | None = None, tokens: int | None = None):
        self.steps = list(steps)
        self.calls = 0
        self.hold = hold
        self.tokens = tokens
        self.entered = asyncio.Event()
        self.requests: list[GenerationRequest] = []

    async def generate(self, request: GenerationRequest) -> Generation:
        self.calls += 1
        self.requests.append(request)
        self.entered.set()
        if self.hold is not None:
            await self.hold.wait()
        step = self.steps.pop(0) if self.steps else {"kind": "fail", "reason": "script ended"}
        data = step(request) if callable(step) else step
        usage = Usage(provider="fake", model="fake-brain")
        if self.tokens is not None:
            usage = Usage(
                provider="fake", model="fake-brain", input_tokens=self.tokens, output_tokens=0
            )
        return Generation(data=data, usage=usage)


class TextArgs(Model):
    text: str = Field(default="", max_length=2000)


class TextResult(Model):
    text: str


@dataclass
class Effects:
    """The test's independent observer: every real effect any fake tool performed."""

    rows: list[tuple[str, str, str]] = field(default_factory=list)
    started: list[tuple[str, str]] = field(default_factory=list)
    live_processes: set[str] = field(default_factory=set)
    torn_down: list[str] = field(default_factory=list)
    lease_violations: list[str] = field(default_factory=list)
    holders: dict[str, str] = field(default_factory=dict)

    def of(self, tool: str) -> list[tuple[str, str, str]]:
        return [row for row in self.rows if row[1] == tool]


_TEMPLATES = (
    "fake.write",
    "fake.send",
    "fake.slow_write",
    "desktop.fake_click",
    "voice.fake_record",
)


def register_fake_templates() -> None:
    for name in _TEMPLATES:
        if name not in templates.registered():
            templates.register(
                name,
                {},
                "run this test action",
                "yeh test action chalana",
                lambda pending, view: {},
            )


def display(name: str, args: TextArgs) -> ApprovalDisplay:
    return ApprovalDisplay(
        fields=(("Target", json.dumps(args.text)),),
        consequence=f"Test fixture effect for {name}",
    )


def fake_registry(
    effects: Effects,
    owner: str,
    *,
    slow: asyncio.Event | None = None,
    slow_started: asyncio.Event | None = None,
    leases: Any = None,
) -> ToolRegistry:
    """A registry built per knight. `owner` tags each effect with the knight that caused it."""
    register_fake_templates()
    registry = ToolRegistry()

    async def read(args: TextArgs) -> TextResult:
        return TextResult(text=f"read by {owner}: {args.text}")

    async def write(args: TextArgs) -> TextResult:
        effects.rows.append((owner, "fake.write", args.text))
        return TextResult(text="written")

    async def send(args: TextArgs) -> TextResult:
        effects.rows.append((owner, "fake.send", args.text))
        return TextResult(text="sent")

    async def slow_write(args: TextArgs) -> TextResult:
        effects.started.append((owner, args.text))
        if slow_started is not None:
            slow_started.set()
        if slow is not None:
            await slow.wait()
        effects.rows.append((owner, "fake.slow_write", args.text))
        return TextResult(text="written slowly")

    def exclusive(resource: str, name: str) -> Callable[[TextArgs], Any]:
        async def act(args: TextArgs) -> TextResult:
            # Independent check: is any OTHER knight inside this resource right now?
            other = effects.holders.get(resource)
            if other is not None and other != owner:
                effects.lease_violations.append(f"{owner} used {resource} held by {other}")
            effects.holders[resource] = owner
            try:
                await asyncio.sleep(0.02)
                effects.rows.append((owner, name, args.text))
            finally:
                if effects.holders.get(resource) == owner:
                    del effects.holders[resource]
            return TextResult(text="done")

        return act

    specs = (
        ("fake.read", ActionRisk.READ, read),
        ("fake.write", ActionRisk.LOCAL_WRITE, write),
        ("fake.send", ActionRisk.EXTERNAL_WRITE, send),
        ("fake.slow_write", ActionRisk.LOCAL_WRITE, slow_write),
        ("desktop.fake_click", ActionRisk.LOCAL_WRITE, exclusive("desktop", "desktop.fake_click")),
        ("desktop.fake_observe", ActionRisk.READ, exclusive("desktop", "desktop.fake_observe")),
        ("voice.fake_record", ActionRisk.LOCAL_WRITE, exclusive("microphone", "voice.fake_record")),
        ("voice.fake_listen", ActionRisk.READ, exclusive("microphone", "voice.fake_listen")),
    )
    for name, risk, handler in specs:
        registry.register(
            Tool(
                name,
                f"Fixture tool {name}",
                TextArgs,
                TextResult,
                risk,
                handler,
                None if risk == ActionRisk.READ else (lambda a, n=name: display(n, a)),
            )
        )
    return registry


class FakeIsolation:
    """Tracks live 'processes' independently; a run blocks until released or cancelled."""

    def __init__(self, effects: Effects, owner: str, release: asyncio.Event | None = None):
        self.effects, self.owner, self.release = effects, owner, release
        self.scope = f"fixture:{owner}"
        self.runs = 0

    async def run(self, request: RunRequest) -> RunResult:
        self.runs += 1
        tag = f"{self.owner}:{self.runs}"
        self.effects.live_processes.add(tag)
        try:
            if self.release is not None:
                await self.release.wait()
            return RunResult(exit_code=0, stdout="ok", stderr="", truncated=False)
        finally:
            self.effects.live_processes.discard(tag)

    async def close(self) -> None:
        self.effects.torn_down.append(self.owner)


def factory_for(
    brains: dict[str, Brain],
    effects: Effects,
    **registry_kwargs: Any,
) -> Callable[[KnightContext], Any]:
    """A trusted per-knight factory: fresh registry and isolation per call; teardown recorded."""
    made: list[KnightContext] = []

    async def make(ctx: KnightContext) -> KnightResources:
        made.append(ctx)
        stack = AsyncExitStack()
        isolation = FakeIsolation(effects, ctx.name)
        stack.push_async_callback(isolation.close)
        registry = fake_registry(effects, ctx.name, **registry_kwargs)
        return KnightResources(registry=registry, model=brains[ctx.spec.subgoal_id], stack=stack)

    make.made = made  # type: ignore[attr-defined]
    return make


class Owner:
    """The person, answering tickets on the normal card path (a click). `decide(ticket)` returns
    True/False, or None to leave the ticket open."""

    def __init__(self, broker: Any, decide: Callable[[Any], bool | None]):
        self.broker, self.decide = broker, decide
        self.answered: list[tuple[str, str, bool]] = []
        self._task: asyncio.Task[None] | None = None

    def start(self) -> "Owner":
        self._task = asyncio.get_running_loop().create_task(self._serve())
        return self

    async def _serve(self) -> None:
        while True:
            change = self.broker.watch()
            for ticket in self.broker.open_tickets():
                verdict = self.decide(ticket)
                if verdict is not None and self.broker.answer(
                    ticket.ticket_id, verdict, source="click"
                ):
                    self.answered.append(
                        (ticket.label.knight_name, ticket.pending.call.name, verdict)
                    )
            await change.wait()

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)


def approve_all(ticket: Any) -> bool:
    return True


def deny_all(ticket: Any) -> bool:
    return False


def refuse(code: str) -> ToolError:
    return ToolError(code, code)


async def until(predicate: Callable[[], bool], limit: float = 5.0) -> None:
    """Wait (bounded) for a condition in a test; a wrong expectation fails instead of hanging."""
    async with asyncio.timeout(limit):
        while not predicate():  # noqa: ASYNC110 (test-only wait on fake state)
            await asyncio.sleep(0.005)
