"""Phase 7.3: away mode is read-only in code. A write an unattended run proposes cannot run,
whatever the policy, the approval or the model says; it waits for the person (D101)."""

import json

import pytest
from autonomy_fakes import AllowEverything, ScriptedBrain, World, create, finish
from replay_fakes import CART, FakeBrowser
from test_tools import EchoArgs, EchoResult

from zoro.agent.runtime import AgentRuntime
from zoro.agent.state import AgentState, Status
from zoro.autonomy import away as away_module
from zoro.autonomy import queue as queue_module
from zoro.autonomy.away import AwayApproval, AwayRegistry, Scope
from zoro.autonomy.queue import ApprovalQueue, QueueFull
from zoro.evals.scripted import Click, Go, ScriptedAgent
from zoro.policy.approvals import ApprovalDecision
from zoro.tools.base import Tool
from zoro.tools.browser.tools import register_browser_tools
from zoro.tools.registry import ToolRegistry

SCOPE = Scope(name="Morning check", tools=["workspace.create", "echo"])


def echo_registry(world: World) -> ToolRegistry:
    registry = world.registry()

    async def echo(args):
        return EchoResult(text=args.text)

    from zoro.policy.risk import ActionRisk

    registry.register(Tool("echo", "echo", EchoArgs, EchoResult, ActionRisk.READ, echo))
    return registry


async def away_run(
    tmp_path, world, brain, *, policy=None, approval=None, scope=SCOPE, registry=None
):
    queue = ApprovalQueue(tmp_path / "queue.jsonl")
    state = AgentState(goal="check the folder")
    registry = AwayRegistry(registry or echo_registry(world), scope, state)
    ask = approval or AwayApproval(
        queue, state, schedule_id="s" * 32, schedule_name="Morning check"
    )
    await AgentRuntime(brain, registry, approval=ask, policy=policy).run(state)
    return queue, state, ask


async def test_a_read_runs_and_a_write_waits_as_an_item_instead_of_running(tmp_path):
    world = World()
    brain = ScriptedBrain(
        {"kind": "tool", "call": {"name": "echo", "arguments": {"text": "hi"}}},
        create("a.txt", "hello"),
        finish(),
    )
    queue, state, ask = await away_run(tmp_path, world, brain)
    assert world.effects == [] and state.status == Status.COMPLETED
    assert [r.status for r in state.tool_calls] == ["succeeded", "denied"]
    items = await queue.list()
    assert len(items) == 1
    item = items[0]
    assert item.tool == "workspace.create" and item.args == {"path": "a.txt", "content": "hello"}
    assert item.resumable and item.schedule_name == "Morning check"
    assert ask.queued == 1
    await queue.close()


async def test_even_an_allow_everything_policy_cannot_make_a_write_run(tmp_path):
    world = World()
    brain = ScriptedBrain(create("a.txt"), finish())
    queue, state, _ = await away_run(tmp_path, world, brain, policy=AllowEverything())
    assert world.effects == []
    assert [o.error.code for o in state.observations if o.error] == ["away_write_blocked"]
    await queue.close()


async def test_even_a_yes_from_the_approval_callback_cannot_make_a_write_run(tmp_path):
    world = World()

    async def yes(pending):
        return ApprovalDecision(call_id=pending.call.id, approved=True)

    brain = ScriptedBrain(create("a.txt"), finish())
    queue, state, _ = await away_run(tmp_path, world, brain, approval=yes)
    assert world.effects == []
    assert [o.error.code for o in state.observations if o.error] == ["away_write_blocked"]
    await queue.close()


async def test_a_tool_outside_the_scope_does_not_exist_for_the_run(tmp_path):
    world = World()
    scope = Scope(name="Reads only", tools=["echo"])
    registry = AwayRegistry(echo_registry(world), scope, AgentState(goal="g"))
    assert [spec.name for spec in registry.specs()] == ["echo"]
    brain = ScriptedBrain(create("a.txt"), finish())
    queue, state, _ = await away_run(tmp_path, world, brain, scope=scope)
    assert world.effects == [] and await queue.list() == []
    assert [o.error.code for o in state.observations if o.error] == ["tool_not_in_scope"]
    await queue.close()


async def test_a_scope_can_list_a_write_tool_only_to_propose_it(tmp_path):
    world = World()
    registry = AwayRegistry(echo_registry(world), SCOPE, AgentState(goal="g"))
    specs = {spec.name: spec for spec in registry.specs()}
    assert set(specs) == {"workspace.create", "echo"}
    assert specs["workspace.create"].risk == "local_write"  # still labelled as a write


async def test_a_browser_click_waits_with_its_target_and_page_and_never_clicks(tmp_path):
    browser = FakeBrowser()
    inner = ToolRegistry()
    register_browser_tools(inner, browser)
    scope = Scope(
        name="Shop", tools=["browser.navigate", "browser.get_page_state", "browser.click"]
    )
    agent = ScriptedAgent([Go(CART), Click("Send order")])
    queue, state, _ = await away_run(tmp_path, World(), agent, scope=scope, registry=inner)
    assert browser.acted() == []
    (item,) = await queue.list()
    assert item.tool == "browser.click" and item.target == {"role": "button", "name": "Send order"}
    assert item.page == "https://shop.example.com/cart"
    assert "element_id" not in json.dumps(item.args)
    await queue.close()


async def test_the_same_proposal_twice_is_one_item(tmp_path):
    world = World()
    brain = ScriptedBrain(create("a.txt"), create("a.txt"), finish())
    queue, state, ask = await away_run(tmp_path, world, brain)
    # D133: the refused call proposed again is answered by the runtime; the queue is not asked.
    assert len(await queue.list()) == 1 and ask.queued == 1 and ask.duplicates == 0
    assert state.observations[-1].error.code == "already_declined"
    await queue.close()


async def test_a_full_queue_stops_the_run_from_adding_more(tmp_path, monkeypatch):
    monkeypatch.setattr(queue_module, "MAX_PENDING", 4)
    world = World()
    queue = ApprovalQueue(tmp_path / "queue.jsonl")
    state = AgentState(goal="g")
    ask = AwayApproval(queue, state, schedule_id="s" * 32, schedule_name="n")
    from zoro.autonomy.queue import NewItem

    for number in range(queue_module.MAX_PENDING):
        await queue.add(
            NewItem(
                key=f"k{number}",
                schedule_id="s" * 32,
                schedule_name="n",
                run_id="r",
                tool="workspace.create",
                risk="local_write",
                summary="{}",
                resumable=True,
                why=None,
                args={},
                target=None,
                page=None,
            )
        )
    with pytest.raises(QueueFull):
        await queue.add(
            NewItem(
                key="one more",
                schedule_id="s" * 32,
                schedule_name="n",
                run_id="r",
                tool="t",
                risk="local_write",
                summary="{}",
                resumable=False,
                why="x",
                args=None,
                target=None,
                page=None,
            )
        )
    registry = AwayRegistry(echo_registry(world), SCOPE, state)
    brain = ScriptedBrain(create("z.txt"), finish())
    await AgentRuntime(brain, registry, approval=ask).run(state)
    assert world.effects == [] and len(await queue.list()) == queue_module.MAX_PENDING
    await queue.close()


async def test_a_secret_in_a_waiting_write_is_never_stored(tmp_path):
    world = World()
    brain = ScriptedBrain(create("a.txt", "my password is hunter2abc"), finish())
    queue, state, _ = await away_run(tmp_path, world, brain)
    (item,) = await queue.list()
    assert item.args is None and item.resumable is False
    raw = (tmp_path / "queue.jsonl").read_bytes()
    assert b"hunter2abc" not in raw
    await queue.close()


def test_scope_names_and_tools_are_plain_and_bounded():
    for bad in ({"name": ""}, {"name": "x" * 41}, {"tools": ["Not A Tool"]}, {"tools": ["a"] * 31}):
        with pytest.raises(ValueError):
            Scope(**{"name": "ok", "tools": ["echo"], **bad})
    with pytest.raises(ValueError):
        Scope(name="ok", tools=["echo"], allow_writes=True)  # type: ignore[call-arg]


def test_the_module_has_no_way_to_execute_a_write():
    source = open(away_module.__file__, encoding="utf-8").read()
    assert "away_write_blocked" in source
    assert "approved=True" not in source
