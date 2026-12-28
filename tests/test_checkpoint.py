"""D21: an optional checkpoint at the top of every iteration, for take over."""

import asyncio

import pytest
from test_browser import local_page  # noqa: F401  (fixture)
from test_runtime import ScriptedModel, action, runtime
from test_tools import echo_tool

from zoro.agent.runtime import AgentRuntime, RuntimeConfig
from zoro.agent.state import AgentState, Status
from zoro.tools.base import ToolError
from zoro.tools.browser.playwright_backend import PlaywrightBackend
from zoro.tools.registry import ToolRegistry


def steps():
    return ScriptedModel(action(text="a"), action(text="b"), {"kind": "finish", "result": "b"})


def agent(model, checkpoint=None, **config):
    registry = ToolRegistry()
    registry.register(echo_tool())
    return AgentRuntime(model, registry, config=RuntimeConfig(**config), checkpoint=checkpoint)


async def test_checkpoint_none_behaves_like_no_checkpoint():
    plain, explicit = AgentState(goal="echo"), AgentState(goal="echo")
    await runtime(steps()).run(plain)
    await agent(steps(), checkpoint=None).run(explicit)
    keys = {"status", "iteration", "final_result", "model_calls", "human_wait_ms", "failures"}
    assert plain.model_dump(include=keys) == explicit.model_dump(include=keys)
    assert explicit.status == Status.COMPLETED and explicit.human_wait_ms == 0


async def test_checkpoint_runs_before_every_model_request():
    order = []

    class Model:
        def __init__(self):
            self.inner = steps()

        async def generate(self, request):
            order.append(f"model {request.context['iteration']}")
            return await self.inner.generate(request)

    async def checkpoint():
        order.append("checkpoint")

    state = AgentState(goal="echo")
    await agent(Model(), checkpoint).run(state)
    assert state.status == Status.COMPLETED
    assert order == ["checkpoint", "model 1", "checkpoint", "model 2", "checkpoint", "model 3"]


async def test_time_inside_the_checkpoint_is_not_charged_to_the_deadline():
    calls = 0

    async def checkpoint():
        nonlocal calls
        calls += 1
        if calls == 2:
            await asyncio.sleep(0.12)

    state = AgentState(goal="echo")
    await agent(steps(), checkpoint, timeout_seconds=0.05).run(state)
    assert state.status == Status.COMPLETED
    assert state.human_wait_ms >= 100
    assert state.elapsed_ms >= state.human_wait_ms


async def test_checkpoint_keeps_only_the_remaining_budget():
    class Slow:
        def __init__(self):
            self.calls = 0

        async def generate(self, request):
            self.calls += 1
            await asyncio.sleep(0.12)
            return await steps().generate(request) if self.calls == 1 else None

    async def checkpoint():
        await asyncio.sleep(0.1)

    state = AgentState(goal="echo")
    await agent(Slow(), checkpoint, timeout_seconds=0.2).run(state)
    # A fresh budget per checkpoint would let the second 0.12 s call finish.
    assert state.status == Status.TIMED_OUT
    assert state.model_calls == 2 and state.human_wait_ms >= 180


async def test_cancellation_during_the_checkpoint_ends_cancelled():
    entered = asyncio.Event()
    generated = []

    class Model:
        async def generate(self, request):
            generated.append(request)
            raise AssertionError("no model call after take over was cancelled")

    async def checkpoint():
        entered.set()
        await asyncio.Event().wait()

    state = AgentState(goal="echo")
    task = asyncio.create_task(agent(Model(), checkpoint).run(state))
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert state.status == Status.CANCELLED and generated == []
    assert state.failures[-1].code == "cancelled"


async def test_invalidate_snapshot_forgets_every_element_without_a_capture(tmp_path):
    disposed = []

    class Handle:
        async def dispose(self):
            disposed.append(True)

    browser = PlaywrightBackend(artifact_dir=tmp_path)
    browser.representation._elements = {"s1e1": Handle()}
    browser._snapshot = 1
    await browser.invalidate_snapshot()
    assert browser._snapshot == 2 and disposed == [True]
    with pytest.raises(ToolError) as error:
        await browser.representation.resolve(None, "s1e1")
    assert error.value.code == "stale_element"


@pytest.mark.browser
async def test_old_element_id_is_stale_after_invalidate_snapshot(local_page, tmp_path):  # noqa: F811
    async with PlaywrightBackend(
        artifact_dir=tmp_path, trusted_destinations=(local_page,)
    ) as browser:
        before = await browser.navigate(local_page)
        button = next(element for element in before.elements if element.role == "button")
        await browser.invalidate_snapshot()
        with pytest.raises(ToolError) as error:
            await browser.click(button.id)
        assert error.value.code == "stale_element"
        after = await browser.get_page_state()
        assert all(element.id.startswith("s3e") for element in after.elements)
        await browser.click(next(e.id for e in after.elements if e.role == "button"))
