"""Phase K race fixtures: every interleaving ends deterministic and fail-closed, with no
duplicate effect and nothing left running."""

import asyncio
from contextlib import AsyncExitStack

from knight_fakes import (
    Brain,
    Effects,
    FakeIsolation,
    Owner,
    approve_all,
    factory_for,
    fake_registry,
    finish,
    tool,
    until,
)

from zoro.execution.tools import register_execution_tools
from zoro.knights.approvals import ApprovalBroker
from zoro.knights.coordinator import Coordinator, parse_plan
from zoro.knights.leases import LeaseManager
from zoro.knights.limits import KnightSettings, TaskLimits
from zoro.knights.runtime import KnightResources

ON = KnightSettings(enabled=True)
TOOLS = (
    "fake.read",
    "fake.write",
    "fake.slow_write",
    "desktop.fake_click",
    "desktop.fake_observe",
    "voice.fake_record",
    "voice.fake_listen",
    "execution.shell",
)


def sub(subgoal, tools, **kwargs):
    return {
        "subgoal_id": subgoal,
        "goal": f"do {subgoal}",
        "tools": list(tools),
        "provider": "fake",
        "model": "fake-brain",
        **kwargs,
    }


def make(brains, effects, *, broker=None, leases=None, factory=None, **kwargs):
    return Coordinator(
        "race fixture",
        settings=ON,
        factory=factory or factory_for(brains, effects, **kwargs),
        allowed_tools=TOOLS,
        broker=broker or ApprovalBroker(),
        leases=leases or LeaseManager(),
        limits=TaskLimits(lease_wait_s=5),
    )


async def test_two_knights_request_the_desktop_at_once_and_never_overlap():
    effects = Effects()
    brains = {
        n: Brain(*[tool("desktop.fake_observe", text=f"{n}{i}") for i in range(3)], finish(n))
        for n in "ab"
    }
    coord = make(brains, effects)
    result = await coord.run(
        parse_plan(
            {"subgoals": [sub("a", ["desktop.fake_observe"]), sub("b", ["desktop.fake_observe"])]}
        )
    )
    assert result.state == "done"
    assert effects.lease_violations == []
    owners = [row[0] for row in effects.rows]
    # One knight holds the desktop for all its calls, then the other: never interleaved.
    assert owners in (["Ash"] * 3 + ["Briar"] * 3, ["Briar"] * 3 + ["Ash"] * 3)


async def test_two_knights_request_the_microphone_at_once_and_never_overlap():
    effects = Effects()
    brains = {
        n: Brain(tool("voice.fake_listen", text=n), tool("voice.fake_listen", text=n), finish(n))
        for n in "ab"
    }
    coord = make(brains, effects)
    await coord.run(
        parse_plan({"subgoals": [sub("a", ["voice.fake_listen"]), sub("b", ["voice.fake_listen"])]})
    )
    assert effects.lease_violations == []
    assert len(effects.rows) == 4


async def test_owner_cancel_while_a_knight_waits_for_the_lease():
    effects = Effects()
    leases = LeaseManager()
    hold = asyncio.Event()
    brains = {
        "a": Brain(tool("desktop.fake_observe", text="a"), finish("a"), hold=None),
        "b": Brain(tool("desktop.fake_observe", text="b"), finish("b")),
    }
    first = brains["a"]
    original = first.generate

    async def blocking(request):
        if first.calls == 1:
            await hold.wait()  # Holds the desktop lease, then blocks in its second model call.
        return await original(request)

    first.generate = blocking  # type: ignore[method-assign]
    coord = make(brains, effects, leases=leases)
    run = asyncio.create_task(
        coord.run(
            parse_plan(
                {
                    "subgoals": [
                        sub("a", ["desktop.fake_observe"]),
                        sub("b", ["desktop.fake_observe"]),
                    ]
                }
            )
        )
    )
    await until(lambda: leases.view()["waiting"]["desktop"] != [] and bool(effects.rows))
    states = {k.ctx.name: k.status.state for k in coord.knights}
    assert states["Briar"] == "waiting_lease"
    await coord.cancel()
    result = await run
    assert {k.name: k.status for k in result.knights} == {"Ash": "cancelled", "Briar": "cancelled"}
    assert effects.rows == [("Ash", "desktop.fake_observe", "a")]
    assert leases.view()["desktop"] is None and leases.view()["waiting"]["desktop"] == []


async def test_cancel_during_a_tool_effect_is_uncertain_and_never_rerun():
    effects = Effects()
    slow, started = asyncio.Event(), asyncio.Event()
    brains = {"a": Brain(tool("fake.slow_write", text="x"), finish("a"))}
    broker = ApprovalBroker()
    owner = Owner(broker, approve_all).start()
    coord = make(brains, effects, broker=broker, slow=slow, slow_started=started)
    run = asyncio.create_task(coord.run(parse_plan({"subgoals": [sub("a", ["fake.slow_write"])]})))
    await asyncio.wait_for(started.wait(), 5)
    await coord.cancel()
    result = await run
    await owner.stop()
    (knight,) = result.knights
    assert knight.status == "cancelled" and knight.uncertain == ("fake.slow_write",)
    assert result.merged.sections[0].uncertain == ("fake.slow_write",)
    assert effects.started == [("Ash", "x")] and effects.rows == []
    slow.set()
    await asyncio.sleep(0.05)
    assert effects.rows == []  # Nothing resumed it after cancellation.


async def test_an_approval_arriving_after_cancellation_does_nothing():
    effects = Effects()
    brains = {"a": Brain(tool("fake.write", text="x"), finish("a"))}
    broker = ApprovalBroker()
    coord = make(brains, effects, broker=broker)
    run = asyncio.create_task(coord.run(parse_plan({"subgoals": [sub("a", ["fake.write"])]})))
    await until(lambda: bool(broker.open_tickets()))
    (ticket,) = broker.open_tickets()
    await coord.cancel()
    assert broker.answer(ticket.ticket_id, True, source="click") is False
    await run
    await asyncio.sleep(0.02)
    assert effects.rows == []


async def test_a_knight_finishing_while_the_coordinator_cancels_stays_done_once():
    effects = Effects()
    brains = {
        "a": Brain(tool("fake.write", text="x"), finish("a")),
        "b": Brain(finish("b"), hold=asyncio.Event()),
    }
    broker = ApprovalBroker()
    owner = Owner(broker, approve_all).start()
    coord = make(brains, effects, broker=broker)
    run = asyncio.create_task(
        coord.run(parse_plan({"subgoals": [sub("a", ["fake.write"]), sub("b", ["fake.read"])]}))
    )
    await until(lambda: coord.knights and coord.knights[0].status.state == "done")
    await coord.cancel()
    result = await run
    await owner.stop()
    assert {k.name: k.status for k in result.knights} == {"Ash": "done", "Briar": "cancelled"}
    assert effects.rows == [("Ash", "fake.write", "x")]
    assert result.state == "cancelled"


async def test_concurrent_admissions_racing_for_the_last_budget_stay_bounded():
    effects = Effects()
    brains = {n: Brain(*[tool("fake.read", text="r")] * 50) for n in "abcd"}
    coord = Coordinator(
        "race",
        settings=ON,
        factory=factory_for(brains, effects),
        allowed_tools=TOOLS,
        limits=TaskLimits(max_concurrent=4, model_calls=10),
    )
    small = {"model_calls": 4, "tool_calls": 40, "output_bytes": 1024, "wall_s": 60}
    result = await coord.run(
        parse_plan({"subgoals": [sub(n, ["fake.read"], budget=small) for n in "abcd"]})
    )
    assert sum(b.calls for b in brains.values()) <= 10
    assert coord.budget.used["model_calls"] <= 10
    assert any(k.status == "not_started" for k in result.knights)


async def test_results_arriving_in_opposite_orders_merge_identically():
    async def once(delays):
        effects = Effects()
        brains = {}
        for name, delay in zip("ab", delays, strict=True):
            brain = Brain(finish(name.upper()))
            original = brain.generate

            async def slow(request, original=original, delay=delay):
                await asyncio.sleep(delay)
                return await original(request)

            brain.generate = slow  # type: ignore[method-assign]
            brains[name] = brain
        coord = make(brains, effects)
        return await coord.run(
            parse_plan({"subgoals": [sub("a", ["fake.read"]), sub("b", ["fake.read"])]})
        )

    first, second = await once((0.0, 0.05)), await once((0.05, 0.0))
    assert first.merged.canonical() != ""
    strip = lambda r: [(s.subgoal_id, s.knight, s.text, s.status) for s in r.merged.sections]  # noqa: E731
    assert strip(first) == strip(second)


async def test_teardown_while_an_isolated_child_process_is_still_alive():
    effects = Effects()
    never = asyncio.Event()

    async def factory(ctx):
        stack = AsyncExitStack()
        registry = fake_registry(effects, ctx.name)
        isolation = FakeIsolation(effects, ctx.name, release=never)
        register_execution_tools(registry, isolation)
        stack.push_async_callback(isolation.close)
        steps = [tool("execution.shell", command="sleep 600"), finish("x")]
        return KnightResources(registry=registry, model=Brain(*steps), stack=stack)

    broker = ApprovalBroker()
    owner = Owner(broker, approve_all).start()
    coord = make({}, effects, broker=broker, factory=factory)
    run = asyncio.create_task(
        coord.run(
            parse_plan({"subgoals": [sub("a", ["execution.shell"]), sub("b", ["execution.shell"])]})
        )
    )
    await until(lambda: len(effects.live_processes) == 2)
    await coord.cancel()
    result = await run
    await owner.stop()
    assert effects.live_processes == set()
    assert sorted(effects.torn_down) == ["Ash", "Briar"]
    assert all(k.uncertain == ("execution.shell",) for k in result.knights)


async def test_owner_cancel_of_the_whole_task_propagates_through_run():
    effects = Effects()
    brains = {
        "a": Brain(finish("a"), hold=asyncio.Event()),
        "b": Brain(finish("b"), hold=asyncio.Event()),
    }
    coord = make(brains, effects)
    run = asyncio.create_task(
        coord.run(parse_plan({"subgoals": [sub("a", ["fake.read"]), sub("b", ["fake.read"])]}))
    )
    await until(lambda: all(b.entered.is_set() for b in brains.values()))
    run.cancel()  # The shell cancelling the task the coordinator runs in.
    await asyncio.gather(run, return_exceptions=True)
    assert all(k.task is not None and k.task.done() for k in coord.knights)
    assert sorted(effects.torn_down) == ["Ash", "Briar"]
    assert coord.state == "cancelled"
