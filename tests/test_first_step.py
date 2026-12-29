"""D183: the first step of a plan runs while the model still writes, only if it is a free read."""

import asyncio
import json

import httpx
import pytest

from zoro.agent.runtime import AgentRuntime, RuntimeConfig
from zoro.agent.state import AgentState, Status
from zoro.contracts import Model, Usage
from zoro.intelligence.generative.base import Generation, ProviderError
from zoro.intelligence.generative.compatible import CompatibleProvider
from zoro.intelligence.generative.writing import FIRST_STEP, WRITING, first_of_plan
from zoro.policy.approvals import ApprovalDecision
from zoro.policy.risk import ActionRisk
from zoro.tools.base import Tool
from zoro.tools.registry import ToolRegistry


class Word(Model):
    text: str = ""


def step(name, text):
    return {"name": name, "arguments": {"text": text}}


class Rig:
    """A model that gives its first step early, then waits, then gives `whole`."""

    def __init__(self, early, whole, **options):
        self.early, self.answers = early, [whole, {"kind": "finish", "result": "ok"}]
        self.ran, self.when_done, self.asked, self.contexts = [], None, [], []
        registry = ToolRegistry()
        for name, risk in (
            ("page.read", ActionRisk.READ),
            ("page.send", ActionRisk.EXTERNAL_WRITE),
        ):
            registry.register(Tool(name, name, Word, Word, risk, self.tool))
        config = RuntimeConfig(fewer_tools=False)
        self.runtime = AgentRuntime(self, registry, config=config, approval=self.approve, **options)
        self.state = AgentState(goal="Read two pages")

    async def tool(self, word):
        self.ran.append(word.text)
        return word

    async def approve(self, pending):
        self.asked.append(pending.call.name)
        return ApprovalDecision(call_id=pending.call.id, approved=True)

    async def generate(self, request):
        self.contexts.append(request.context)
        offer = FIRST_STEP.get()
        if self.early is not None and offer is not None:
            offer({"kind": "tool", "call": self.early})
            offer({"kind": "tool", "call": step("page.read", "a second offer")})
            self.early = None
            await asyncio.sleep(0.05)
            self.when_done = list(self.ran)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return Generation(data=answer, usage=Usage(provider="x", model="y"))

    async def run(self):
        await self.runtime.run(self.state)
        return self.state


def plan(*steps):
    return {"kind": "plan", "calls": list(steps)}


async def test_a_read_runs_early_and_only_once():
    one, two = step("page.read", "one"), step("page.read", "two")
    rig = Rig(one, plan(one, two))
    state = await rig.run()
    assert rig.when_done == ["one"] and rig.ran == ["one", "two"]
    assert state.status is Status.COMPLETED and len(state.tool_calls) == 2
    assert [o.data["text"] for o in state.observations] == ["one", "two"]


async def test_a_change_never_runs_early_and_still_asks():
    write = step("page.send", "x")
    rig = Rig(write, plan(write, step("page.read", "y")))
    await rig.run()
    assert rig.when_done == [] and rig.asked == ["page.send"]


async def test_an_address_that_could_carry_data_out_does_not_run_early():
    secret = "my private note about the 47 blue lamps"
    rig = Rig(None, plan(step("page.read", secret), step("page.read", "b")))
    rig.runtime.signed_in = lambda: True
    calls = []
    import zoro.agent.runtime as module

    original = module.carries_out
    try:
        module.carries_out = lambda call, *a, **k: calls.append(call) or ["it leaves"]
        rig.early = step("page.read", secret)
        await rig.run()
    finally:
        module.carries_out = original
    assert rig.when_done == [] and calls


async def test_nothing_starts_while_the_person_has_the_wheel():
    held = asyncio.Event()
    held.set()

    async def checkpoint():
        await held.wait()

    one = step("page.read", "one")
    rig = Rig(
        one,
        plan(one, step("page.read", "two")),
        checkpoint=checkpoint,
        taken_over=lambda: not held.is_set(),
    )
    generate = rig.generate

    async def taken_over(request):
        held.clear()
        try:
            return await generate(request)
        finally:
            held.set()

    rig.generate = taken_over
    await rig.run()
    assert rig.when_done == [] and rig.ran == ["one", "two"]


async def test_an_invalid_plan_stops_and_says_what_already_ran():
    rig = Rig(step("page.read", "one"), {"kind": "nonsense"})
    rig.answers.insert(1, {"kind": "finish", "result": "ok"})
    state = await rig.run()
    assert rig.ran == ["one"] and state.status is Status.COMPLETED
    told = json.dumps(rig.contexts[1])
    assert "page.read, had already run" in told and state.observations[0].data == {"text": "one"}


async def test_another_plan_than_announced_keeps_the_reading_as_an_extra_look():
    rig = Rig(step("page.read", "one"), plan(step("page.read", "two"), step("page.read", "three")))
    state = await rig.run()
    assert rig.ran == ["one", "two", "three"] and len(state.tool_calls) == 3


async def test_a_lost_connection_leaves_nothing_running():
    slow = asyncio.Event()
    rig = Rig(step("page.read", "one"), ProviderError("provider_unavailable", "gone"))

    async def hang(word):
        slow.set()
        await asyncio.sleep(30)

    registry = ToolRegistry()
    registry.register(Tool("page.read", "r", Word, Word, ActionRisk.READ, hang))
    rig.runtime.tools = registry
    state = await asyncio.wait_for(rig.run(), 5)
    assert slow.is_set() and state.status is Status.FAILED
    assert state.tool_calls[0].status == "cancelled"


async def test_a_doubt_is_told_once_and_does_not_block_the_answer():
    asked = []

    async def doubts(state):
        asked.append(1)
        return "Before you finish: the page is still loading something."

    rig = Rig(None, step_of("page.read"), doubts=doubts)
    rig.answers += [{"kind": "finish", "result": "ok"}] * 2
    state = await rig.run()
    assert state.status is Status.COMPLETED and asked == [1] and state.finish_attempts == 1
    assert "still loading" in json.dumps(rig.contexts[2])


def step_of(name):
    return {"kind": "tool", "call": step(name, "a")}


@pytest.mark.parametrize(
    ("half", "whole"),
    [
        ('{"steps": [{"tool": "a", "arguments": {"t": "}"', None),
        ('{"steps": [{"tool": "a", "arguments": {"t": "}"}}', True),
        ('{"steps": [{"tool": "a", "arguments": {}}, {"tool": "b"', True),
        ('{"steps": [', None),
        ('{"why": "x", "steps": [{"tool": "a"}', None),
    ],
)
def test_only_a_complete_first_step_is_taken(half, whole):
    found = first_of_plan(half)
    assert (found is not None) is (whole is not None)
    if found is not None:
        assert [s["tool"] for s in json.loads(found)["steps"]] == ["a"]


async def test_a_streamed_plan_gives_its_first_step_before_the_end():
    from test_providers import action_request

    told, order = [], []
    pieces = [
        '{"steps": [{"tool": "TOOL", "arg',
        'uments": {}}',
        ', {"tool": "TOOL", "arguments": {}}]}',
    ]

    async def body(name):
        for index, piece in enumerate(pieces):
            order.append(index)
            function = {"arguments": piece.replace("TOOL", name)}
            if not index:
                function["name"] = "plan"
            delta = {"tool_calls": [{"index": 0, "function": function}]}
            yield f"data: {json.dumps({'choices': [{'delta': delta}]})}\n\n".encode()
        yield b'data: {"choices": [{"delta": {}, "finish_reason": "stop"}]}\n\ndata: [DONE]\n\n'

    def answer(asked):
        names = [f["function"]["name"] for f in json.loads(asked.content)["tools"]]
        name = next(n for n in names if n not in ("plan", "finish", "fail"))
        return httpx.Response(200, content=body(name))

    async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
        provider = CompatibleProvider(
            client, base_url="http://x/v1", model="m", api_key="", action_format="tools"
        )
        provider.streams = True
        writing = WRITING.set(lambda _: None)
        first = FIRST_STEP.set(lambda data: told.append((data["kind"], len(order))))
        try:
            whole = await provider.generate(action_request())
        finally:
            FIRST_STEP.reset(first)
            WRITING.reset(writing)
    assert told == [("tool", 2)] and whole.data["kind"] == "plan"
