"""Phase K review repairs (independently reproduced findings 2-4, 6-9, 11).

Each test reproduces one reviewed defect at the boundary where it happened: a lease that expired
under a running effect, an outer cancellation that erased finished children, a second
cancellation that abandoned cleanup, a parent charge that spent its children's reservations, a
nested coding agent with its own fresh allowance, duplicate pipeline IDs, a failed reviewer
reported as owner_commit_required, and a placeholder model identity. Nothing calls a model.
"""

import asyncio
from contextlib import AsyncExitStack

import pytest
from knight_fakes import (
    Brain,
    Effects,
    Owner,
    TextArgs,
    TextResult,
    approve_all,
    display,
    factory_for,
    fake_registry,
    finish,
    register_fake_templates,
    tool,
    until,
)

import zoro.knights.leases as leases_module
import zoro.knights.runtime as runtime_module
from zoro.agent_tools.tools import AgentRegistration
from zoro.agent_tools.workflow import BuildReviewWorkflow
from zoro.isolation import guest
from zoro.isolation.models import AgentLimits, RunRequest, RunResult
from zoro.knights.approvals import ApprovalBroker
from zoro.knights.coordinator import Coordinator, PlanRefused, parse_plan
from zoro.knights.leases import LeaseManager, LeaseRefused
from zoro.knights.limits import Budget, BudgetExhausted, KnightBudget, KnightSettings, TaskLimits
from zoro.knights.pipelines import (
    BuilderReviewerPipeline,
    CaretakerPipeline,
    PipelineError,
    ResearchWritePipeline,
)
from zoro.knights.runtime import KnightResources, KnightSpec
from zoro.policy.risk import ActionRisk
from zoro.tools.base import Tool
from zoro.tools.registry import ToolRegistry

ON = KnightSettings(enabled=True)
TOOLS = ("fake.read", "fake.write", "fake.slow_write", "desktop.fake_click", "voice.fake_record")
BUILDER = AgentRegistration("claude", "claude-builder-5")
REVIEWER = AgentRegistration("claude", "claude-reviewer-5")


def plan(*names, tools=("fake.read",), **extra):
    return parse_plan(
        {
            "subgoals": [
                {
                    "subgoal_id": n,
                    "goal": f"do {n}",
                    "tools": list(tools),
                    "provider": "fake",
                    "model": "fake-brain",
                    **extra,
                }
                for n in names
            ]
        }
    )


def spec(subgoal, tools=("fake.read",), **kwargs):
    return KnightSpec(
        subgoal_id=subgoal,
        goal=f"do {subgoal}",
        tools=tuple(tools),
        provider="fake",
        model="fake-brain",
        **kwargs,
    )


# ------------------------------------------------------------------ 2. lease expiry never overlaps


def slow_resource_factory(effects: Effects, brains, *, resource_tool: str, hold: float):
    """Per-knight registry whose resource effect outlives the lease and takes time to stop."""
    register_fake_templates()
    resource = "desktop" if resource_tool.startswith("desktop.") else "microphone"

    async def make(ctx):
        registry = fake_registry(effects, ctx.name)
        owner = ctx.name

        async def act(args: TextArgs) -> TextResult:
            other = effects.holders.get(resource)
            if other is not None and other != owner:
                effects.lease_violations.append(f"{owner} used {resource} held by {other}")
            effects.holders[resource] = owner
            try:
                await asyncio.sleep(hold)  # Still running when the lease expires.
                effects.rows.append((owner, resource_tool, args.text))
            finally:
                await asyncio.sleep(0.05)  # Stopping the device takes time, even when cancelled.
                if effects.holders.get(resource) == owner:
                    del effects.holders[resource]
            return TextResult(text="done")

        registry.register(
            Tool(
                resource_tool,
                "slow exclusive fixture",
                TextArgs,
                TextResult,
                ActionRisk.LOCAL_WRITE,
                act,
                lambda a, n=resource_tool: display(n, a),
            )
        )
        stack = AsyncExitStack()
        return KnightResources(registry=registry, model=brains[ctx.spec.subgoal_id], stack=stack)

    return make


@pytest.mark.parametrize("resource_tool", ["desktop.fake_slow", "voice.fake_slow"])
async def test_lease_expiry_during_an_effect_never_lets_another_knight_in(resource_tool):
    effects = Effects()
    brains = {
        "a": Brain(tool(resource_tool, text="a"), finish("a")),
        "b": Brain(tool(resource_tool, text="b"), finish("b")),
    }
    broker = ApprovalBroker()
    owner = Owner(broker, approve_all).start()
    c = Coordinator(
        "expiry race",
        settings=ON,
        factory=slow_resource_factory(effects, brains, resource_tool=resource_tool, hold=0.6),
        allowed_tools=(resource_tool,),
        limits=TaskLimits(lease_hold_s=0.15, lease_wait_s=5),
        broker=broker,
    )
    async with asyncio.timeout(10):
        result = await c.run(plan("a", "b", tools=(resource_tool,)))
    await owner.stop()
    assert effects.lease_violations == []
    # The expired effect was stopped, recorded as uncertain and never finished after hand-over.
    first = next(k for k in result.knights if k.subgoal_id == "a")
    assert first.uncertain == (resource_tool,)
    assert ("Ash", resource_tool, "a") not in effects.rows


@pytest.mark.parametrize("resource", ["desktop", "microphone"])
async def test_the_next_holder_is_granted_only_after_the_expired_effect_has_ended(resource):
    leases = LeaseManager()
    inside: list[str] = []
    late: list[str] = []
    first = await leases.acquire(resource, "ash", hold_s=0.05, wait_s=0)
    entered = asyncio.Event()

    async def effect_a() -> str:
        inside.append("ash")
        entered.set()
        try:
            await asyncio.sleep(5)
            late.append("ash finished after expiry")
            return "a"
        finally:
            await asyncio.sleep(0.05)
            inside.remove("ash")

    operation = asyncio.create_task(leases.run(first, effect_a))
    await entered.wait()
    second = await leases.acquire(resource, "briar", hold_s=5, wait_s=5)
    assert inside == []  # A was definitely unable to act before B was granted.
    with pytest.raises(LeaseRefused) as expired:
        await operation
    assert expired.value.code == "lease_expired"
    assert late == []
    # A's stale lease cannot act again, even though A still has the object.
    acted: list[str] = []

    async def stale() -> None:
        acted.append("ash again")

    with pytest.raises(LeaseRefused):
        await leases.run(first, stale)
    assert acted == []

    async def effect_b() -> str:
        return "b" if not inside else "overlap"

    assert await leases.run(second, effect_b) == "b"
    leases.release(second)
    leases.shutdown()


async def test_an_effect_that_ignores_cancellation_fails_closed_and_never_retains_forever(
    monkeypatch,
):
    monkeypatch.setattr(leases_module, "TEARDOWN_S", 0.1)
    leases = LeaseManager()
    lease = await leases.acquire("desktop", "ash", hold_s=0.05, wait_s=0)
    stop = asyncio.Event()

    async def stubborn() -> None:
        while not stop.is_set():
            try:
                await stop.wait()
            except asyncio.CancelledError:
                continue  # Ignores the stop request.

    operation = asyncio.create_task(leases.run(lease, stubborn))
    await asyncio.sleep(0.01)
    # While the stale effect may still act, nobody else gets the desktop: an explicit refusal.
    with pytest.raises(LeaseRefused) as refused:
        await leases.acquire("desktop", "briar", hold_s=5, wait_s=1)
    assert refused.value.code == "lease_resource_unsafe"
    assert leases.view()["desktop"]["state"] == "unsafe"
    stop.set()
    with pytest.raises(LeaseRefused):
        await operation
    # Once the stale effect has really ended, the resource is free again.
    regained = await leases.acquire("desktop", "briar", hold_s=5, wait_s=1)
    assert leases.holder("desktop") is regained
    leases.shutdown()


# ------------------------------------------------------------------ 3. outer cancel keeps reality


async def test_outer_cancellation_keeps_done_uncertain_and_queued_children_as_they_are():
    effects = Effects()
    slow, started = asyncio.Event(), asyncio.Event()
    broker = ApprovalBroker()
    owner = Owner(broker, approve_all).start()
    brains = {
        "a": Brain(finish("A found 4 euro", cite=False)),
        "b": Brain(tool("fake.slow_write", text="b"), finish("b")),
        "c": Brain(finish("c")),
    }
    c = Coordinator(
        "g",
        settings=ON,
        factory=factory_for(brains, effects, slow=slow, slow_started=started),
        allowed_tools=TOOLS,
        limits=TaskLimits(max_concurrent=1),
        broker=broker,
    )
    run = asyncio.create_task(c.run(plan("a", "b", "c", tools=("fake.slow_write",))))
    await asyncio.wait_for(started.wait(), 5)
    run.cancel()
    with pytest.raises(asyncio.CancelledError):
        await run
    await owner.stop()
    by_id = {r.subgoal_id: r for r in c.results.values()}
    assert by_id["a"].status == "done" and by_id["a"].answer == "A found 4 euro"
    assert by_id["a"].name == "Ash" and by_id["a"].knight_id
    assert by_id["b"].status == "cancelled" and by_id["b"].uncertain == ("fake.slow_write",)
    assert by_id["c"].status == "not_started"
    merged = c.merged
    assert merged is not None
    assert [(s.subgoal_id, s.status) for s in merged.sections] == [
        ("a", "done"),
        ("b", "cancelled"),
        ("c", "not_started"),
    ]
    assert merged.sections[0].text == "A found 4 euro" and merged.sections[0].knight == "Ash"
    assert merged.sections[1].uncertain == ("fake.slow_write",)
    assert c.state == "cancelled"


async def test_cancelling_a_pipeline_keeps_the_finished_researchers_answers():
    effects = Effects()
    hold = asyncio.Event()
    brains = {
        "r1": Brain(finish("first answer")),
        "r2": Brain(finish("never"), hold=hold),
        "w": Brain(finish("w")),
    }
    flow = ResearchWritePipeline(
        settings=ON,
        factory=factory_for(brains, effects),
        research=[spec("r1"), spec("r2")],
        writer=spec("w"),
    )
    run = asyncio.create_task(flow.start())
    await until(lambda: brains["r2"].entered.is_set() and brains["r1"].calls == 1)
    await until(lambda: any(k.finished for k in flow.coordinator.knights))
    run.cancel()
    with pytest.raises(asyncio.CancelledError):
        await run
    result = flow._result()
    statuses = {k.subgoal_id: (k.status, k.answer) for k in result.coordinator.knights}
    assert statuses["r1"] == ("done", "first answer")
    assert statuses["r2"][0] == "cancelled"
    assert result.stage == "cancelled"


# ------------------------------------------------------------------ 4. cancellation-safe teardown


async def test_a_second_cancellation_during_teardown_does_not_abandon_cleanup():
    effects = Effects()
    leases = LeaseManager()
    closing, release = asyncio.Event(), asyncio.Event()
    closed: list[str] = []
    blocked = asyncio.Event()
    brain = Brain(tool("desktop.fake_click", text="x"), finish("x"), hold=None)
    original = brain.generate

    async def generate(request):
        if brain.calls == 1:
            blocked.set()
            await asyncio.Event().wait()  # Blocks until cancelled.
        return await original(request)

    brain.generate = generate  # type: ignore[method-assign]

    async def factory(ctx):
        stack = AsyncExitStack()

        async def slow_close() -> None:
            closing.set()
            await release.wait()  # Closing the browser/isolation takes a while.
            closed.append(ctx.name)

        stack.push_async_callback(slow_close)
        return KnightResources(registry=fake_registry(effects, ctx.name), model=brain, stack=stack)

    broker = ApprovalBroker()
    owner = Owner(broker, approve_all).start()
    c = Coordinator(
        "g",
        settings=ON,
        factory=factory,
        allowed_tools=TOOLS,
        leases=leases,
        broker=broker,
    )
    run = asyncio.create_task(c.run(plan("a", tools=("desktop.fake_click",))))
    await asyncio.wait_for(blocked.wait(), 5)
    knight = c.knights[0]
    assert knight.task is not None
    knight.task.cancel()
    await asyncio.wait_for(closing.wait(), 5)
    assert leases.holder("desktop") is not None  # Not released before teardown has finished.
    knight.task.cancel()  # A second cancellation arrives inside the resource's __aexit__.
    await asyncio.sleep(0.05)
    assert closed == []
    release.set()
    async with asyncio.timeout(5):
        result = await run
    await owner.stop()
    assert closed == ["Ash"]
    assert leases.holder("desktop") is None
    assert result.knights[0].status == "cancelled"
    assert result.knights[0].teardown is None


async def test_teardown_that_never_finishes_ends_in_a_visible_bounded_failure(monkeypatch):
    monkeypatch.setattr(runtime_module, "TEARDOWN_S", 0.2)
    effects = Effects()

    async def factory(ctx):
        stack = AsyncExitStack()

        async def stuck() -> None:
            await asyncio.Event().wait()

        stack.push_async_callback(stuck)
        return KnightResources(
            registry=fake_registry(effects, ctx.name), model=Brain(finish("a")), stack=stack
        )

    c = Coordinator("g", settings=ON, factory=factory, allowed_tools=TOOLS)
    async with asyncio.timeout(5):
        result = await c.run(plan("a"))
    knight = result.knights[0]
    assert knight.status == "failed" and knight.code == "knight_teardown_failed"
    assert knight.teardown == "knight_teardown_timeout"
    assert knight.answer == ""


async def test_cancelling_the_coordinator_cancel_itself_still_waits_for_every_teardown():
    effects = Effects()
    release = asyncio.Event()
    closed: list[str] = []
    hold = asyncio.Event()

    async def factory(ctx):
        stack = AsyncExitStack()

        async def slow_close() -> None:
            await release.wait()
            closed.append(ctx.name)

        stack.push_async_callback(slow_close)
        return KnightResources(
            registry=fake_registry(effects, ctx.name),
            model=Brain(finish("x"), hold=hold),
            stack=stack,
        )

    c = Coordinator("g", settings=ON, factory=factory, allowed_tools=TOOLS)
    run = asyncio.create_task(c.run(plan("a", "b")))
    await until(lambda: len(c.knights) == 2 and all(k.state is not None for k in c.knights))
    stopping = asyncio.create_task(c.cancel())
    await asyncio.sleep(0.02)
    stopping.cancel()  # The owner's cancel is itself interrupted.
    await asyncio.sleep(0.02)
    assert not stopping.done()  # It keeps waiting for the knights' cleanup.
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await stopping
    assert sorted(closed) == ["Ash", "Briar"]
    await asyncio.gather(run, return_exceptions=True)


# ------------------------------------------------------------------ 6. aggregate budget


def test_a_parent_charge_cannot_spend_credits_its_children_have_reserved():
    parent = Budget(wall_s=60, model_calls=10, tool_calls=10, output_bytes=1024)
    child = parent.reserve(
        KnightBudget(wall_s=60, model_calls=10, tool_calls=10, output_bytes=1024), "c"
    )
    with pytest.raises(BudgetExhausted):
        parent.charge("model_calls")
    for _ in range(10):
        child.charge("model_calls")
    child.close()
    assert parent.used["model_calls"] == 10
    with pytest.raises(BudgetExhausted):
        parent.charge("model_calls")


class Planner:
    def __init__(self, data=None, *, hang: bool = False):
        self.calls = 0
        self.hang = hang
        self.cancelled = False
        self.data = data or {"subgoals": []}

    async def generate(self, request):
        from zoro.intelligence.generative.base import Generation

        self.calls += 1
        if self.hang:
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                self.cancelled = True
                raise
        return Generation(data=self.data)


async def test_planner_and_children_together_never_exceed_the_aggregate_cap():
    effects = Effects()
    hold = asyncio.Event()
    brains = {n: Brain(*[tool("fake.read", text="r")] * 8, finish(n), hold=hold) for n in "ab"}
    c = Coordinator(
        "g",
        settings=ON,
        factory=factory_for(brains, effects),
        allowed_tools=TOOLS,
        limits=TaskLimits(model_calls=10),
    )
    budget = {"model_calls": 5, "tool_calls": 10, "output_bytes": 1024, "wall_s": 60}
    stage = asyncio.create_task(c.run_stage(list(plan("a", "b", budget=budget).subgoals)))
    await until(lambda: all(b.entered.is_set() for b in brains.values()))
    planner = Planner(plan("x").model_dump(mode="json"))
    with pytest.raises(PlanRefused) as refused:
        await c.plan(planner)
    assert refused.value.code == "coordinator_budget_exhausted"
    hold.set()
    await stage
    spent = planner.calls + sum(b.calls for b in brains.values())
    assert spent <= 10
    assert c.budget.used["model_calls"] <= 10


async def test_the_planner_respects_the_task_deadline():
    c = Coordinator(
        "g",
        settings=ON,
        factory=factory_for({}, Effects()),
        allowed_tools=TOOLS,
        limits=TaskLimits(wall_s=0.2),
    )
    planner = Planner(hang=True)
    async with asyncio.timeout(3):
        with pytest.raises(PlanRefused) as refused:
            await c.plan(planner)
    assert refused.value.code == "coordinator_wall_budget_exhausted"
    assert planner.cancelled


async def test_coordinator_cancel_stops_a_running_planner():
    c = Coordinator("g", settings=ON, factory=factory_for({}, Effects()), allowed_tools=TOOLS)
    planner = Planner(hang=True)
    planning = asyncio.create_task(c.plan(planner))
    await until(lambda: planner.calls == 1)
    async with asyncio.timeout(3):
        await c.cancel()
        with pytest.raises(PlanRefused) as refused:
            await planning
    assert refused.value.code == "coordinator_closed"
    assert planner.cancelled
    with pytest.raises(PlanRefused):
        await c.plan(Planner())


# ------------------------------------------------------------------ 7. nested coding-agent budget


class RecordingIsolation:
    scope = "fixture:project"

    def __init__(self) -> None:
        self.requests: list[RunRequest] = []

    async def run(self, request: RunRequest) -> RunResult:
        self.requests.append(request)
        return RunResult(exit_code=0, stdout="report", stderr="", truncated=False)


def builder_pipeline(isolation, broker, **kwargs):
    workflow = BuildReviewWorkflow(isolation, BUILDER, REVIEWER)
    return BuilderReviewerPipeline(
        settings=ON, workflow=workflow, broker=broker, leases=LeaseManager(), **kwargs
    ), workflow


async def test_nested_agent_turns_and_tool_calls_come_out_of_the_knights_budget():
    isolation, broker = RecordingIsolation(), ApprovalBroker()
    owner = Owner(broker, approve_all).start()
    flow, workflow = builder_pipeline(isolation, broker)
    result = await flow.start("Implement")
    await owner.stop()
    assert result.stage == "owner_commit_required"
    built, reviewed = isolation.requests
    for request, knight in zip(isolation.requests, flow.coordinator.knights, strict=True):
        limits = request.agent_limits
        assert limits is not None
        # The controller is capped to exactly what the knight had left; never a fresh 12.
        assert request.argv[-2:] == ("--max-turns", str(limits.model_turns))
        assert knight.budget.used["model_calls"] >= limits.model_turns
        assert knight.budget.used["tool_calls"] >= limits.tool_calls + 1
        assert knight.budget.used["model_calls"] <= knight.budget.limit["model_calls"]
        assert knight.budget.used["tool_calls"] <= knight.budget.limit["tool_calls"]
    parent = flow.coordinator.budget
    nested = sum(r.agent_limits.model_turns for r in isolation.requests if r.agent_limits)
    assert parent.used["model_calls"] >= nested
    assert built.profile == "agent" and reviewed.profile == "reviewer"


async def test_a_knight_without_budget_for_nested_turns_refuses_before_isolation():
    isolation, broker = RecordingIsolation(), ApprovalBroker()
    owner = Owner(broker, approve_all).start()
    flow, workflow = builder_pipeline(isolation, broker)
    # Two model calls: the driver's proposal and its finish. Nothing is left for nested turns.
    flow.builder_spec = flow.builder_spec.model_copy(
        update={"budget": KnightBudget(model_calls=2, tool_calls=4)}
    )
    result = await flow.start("Implement")
    await owner.stop()
    assert isolation.requests == []
    assert result.stage == "failed"
    errors = [
        o.error.code for o in flow.coordinator.knights[0].state.observations if o.error is not None
    ]
    assert errors == ["knight_budget_exhausted"]


def test_controller_argv_carries_the_nested_turn_allowance_within_the_fixed_ceiling():
    assert guest.claude_controller_argv("claude-fixture", False)[-2:] == ("--max-turns", "12")
    assert guest.claude_controller_argv("claude-fixture", True, 5)[-2:] == ("--max-turns", "5")
    for bad in (0, 13, -1):
        with pytest.raises(ValueError):
            guest.claude_controller_argv("claude-fixture", False, bad)


def test_split_plane_admission_requires_the_turns_the_request_allowance_names():
    record = {"tool_surface_audit": "audit-1"}
    capped = AgentRegistration("claude", "claude-fixture").request("task")
    capped = capped.model_copy(
        update={
            "agent_limits": AgentLimits(model_turns=4, tool_calls=9),
            "argv": guest.claude_controller_argv("claude-fixture", False, 4),
        }
    )
    request = capped.model_dump(mode="json")
    assert guest.split_plane_request(request, record)
    # A request that names an allowance but carries the default (larger) cap is refused.
    request["argv"] = list(guest.claude_controller_argv("claude-fixture", False))
    assert not guest.split_plane_request(request, record)


def test_the_mediator_refuses_tool_calls_past_the_nested_allowance():
    calls: list[dict] = []

    def worker(operation):
        calls.append(operation)
        return {"ok": True, "text": "data"}

    budget = guest.ToolBudget(2)

    def call(name, arguments=None, ident=1):
        message = {
            "jsonrpc": "2.0",
            "id": ident,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments or {}},
        }
        return guest.mediate(message, "builder", "TASK", worker, budget)

    assert call("task")["result"]["isError"] is False
    assert call("list_files", {"path": "."})["result"]["isError"] is False
    refused = call("read_file", {"path": "a.txt"})
    assert refused["result"]["isError"] is True
    assert refused["result"]["content"][0]["text"] == "tool_budget_exhausted"
    assert len(calls) == 1


# ------------------------------------------------------------------ 8. pipeline IDs and provenance


async def test_two_researchers_with_the_same_id_are_refused_before_anything_runs():
    effects = Effects()
    brains = {"dup": Brain(finish("answer one")), "w": Brain(finish("w"))}
    made = factory_for(brains, effects)
    with pytest.raises(PipelineError) as caught:
        ResearchWritePipeline(
            settings=ON,
            factory=made,
            research=[spec("dup"), spec("dup")],
            writer=spec("w"),
        )
    assert caught.value.code == "duplicate_subgoal"
    assert made.made == []  # type: ignore[attr-defined]


async def test_a_writer_sharing_a_researchers_id_and_bad_stage_counts_are_refused():
    made = factory_for({}, Effects())
    with pytest.raises(PipelineError) as same:
        ResearchWritePipeline(settings=ON, factory=made, research=[spec("x")], writer=spec("x"))
    assert same.value.code == "duplicate_subgoal"
    with pytest.raises(PipelineError) as empty:
        ResearchWritePipeline(settings=ON, factory=made, research=[], writer=spec("w"))
    assert empty.value.code == "invalid_stage_count"
    with pytest.raises(PipelineError) as many:
        ResearchWritePipeline(
            settings=ON,
            factory=made,
            research=[spec(f"r{i}") for i in range(6)],
            writer=spec("w"),
        )
    assert many.value.code == "invalid_stage_count"
    with pytest.raises(PipelineError) as twins:
        CaretakerPipeline(
            settings=ON,
            factory=made,
            project_id="p",
            status=spec("same", project_id="p"),
            maintain=spec("same", project_id="p"),
        )
    assert twins.value.code == "duplicate_subgoal"
    assert made.made == []  # type: ignore[attr-defined]


async def test_a_stage_never_overwrites_an_earlier_childs_result_by_id():
    effects = Effects()
    brains = {"a": Brain(finish("first"))}
    c = Coordinator("g", settings=ON, factory=factory_for(brains, effects), allowed_tools=TOOLS)
    await c.run_stage([spec("a")])
    with pytest.raises(PlanRefused) as again:
        await c.run_stage([spec("a")])
    assert again.value.code == "duplicate_subgoal"
    with pytest.raises(PlanRefused) as twins:
        await c.run_stage([spec("b"), spec("b")])
    assert twins.value.code == "duplicate_subgoal"
    assert len(c.knights) == 1 and c.results["a"].answer == "first"


async def test_evidence_binds_to_each_researcher_by_identity():
    effects = Effects()
    seen = {}

    def read_pack(request):
        seen["pack"] = request.context["observations"][-1]["data"]
        return {"kind": "finish", "result": "written"}

    brains = {
        "slow": Brain(finish("slow answer")),
        "fast": Brain(finish("fast answer")),
        "w": Brain(tool("pipeline.evidence"), read_pack),
    }
    flow = ResearchWritePipeline(
        settings=ON,
        factory=factory_for(brains, effects),
        research=[spec("slow"), spec("fast")],
        writer=spec("w"),
    )
    result = await flow.start()
    assert result.stage == "done"
    knights = {k.ctx.spec.subgoal_id: k.ctx.knight_id for k in flow.coordinator.knights}
    items = {i["subgoal_id"]: i for i in seen["pack"]["items"]}
    assert items["slow"]["text"] == "slow answer" and items["slow"]["knight_id"] == knights["slow"]
    assert items["fast"]["text"] == "fast answer" and items["fast"]["knight_id"] == knights["fast"]


# ------------------------------------------------------------------ 9. failed reviewer


@pytest.mark.parametrize(
    "steps",
    [
        (tool("agent_workflow.review"), {"kind": "fail", "reason": "reviewer gave up"}),
        (tool("agent_workflow.review"), finish("x" * 20000)),
    ],
    ids=["reviewer-failed", "reviewer-output-budget"],
)
async def test_a_reviewer_knight_that_did_not_complete_never_reports_owner_commit_required(steps):
    isolation, broker = RecordingIsolation(), ApprovalBroker()
    owner = Owner(broker, approve_all).start()
    reviewer = Brain(*steps)
    flow, workflow = builder_pipeline(isolation, broker, drivers={"reviewer": lambda ctx: reviewer})
    result = await flow.start("Implement")
    await owner.stop()
    assert workflow.state == "stopped_owner_commit_required"  # The workflow itself got there.
    assert result.stage == "failed"
    assert result.stage != "owner_commit_required"


async def test_a_cancelled_reviewer_never_reports_owner_commit_required():
    isolation, broker = RecordingIsolation(), ApprovalBroker()
    owner = Owner(broker, approve_all).start()
    hold = asyncio.Event()
    reviewer = Brain(tool("agent_workflow.review"), finish("done"))
    original = reviewer.generate

    async def generate(request):
        if reviewer.calls == 1:
            await hold.wait()
        return await original(request)

    reviewer.generate = generate  # type: ignore[method-assign]
    flow, workflow = builder_pipeline(isolation, broker, drivers={"reviewer": lambda ctx: reviewer})
    run = asyncio.create_task(flow.start("Implement"))
    await until(lambda: workflow.state == "stopped_owner_commit_required")
    await flow.cancel()  # Races the pipeline's own end of the review stage.
    result = await run
    await owner.stop()
    assert result.stage == "cancelled" and flow.run.stage == "cancelled"
    assert result.coordinator.knights[1].status == "cancelled"


# ------------------------------------------------------------------ 11. actual model provenance


async def test_a_knight_records_the_model_identity_its_generations_reported():
    effects = Effects()
    c = Coordinator(
        "g",
        settings=ON,
        factory=factory_for({"a": Brain(finish("a"))}, effects),
        allowed_tools=TOOLS,
    )
    result = await c.run(plan("a"))
    knight = result.knights[0]
    assert knight.models_used == ("fake:fake-brain",)
    assert knight.cost_usd is None  # Unknown cost is UNKNOWN, never zero.


async def test_a_pipeline_given_the_phase7_journal_keeps_an_interrupted_write_uncertain(tmp_path):
    from zoro.autonomy.journal import ActionJournal
    from zoro.autonomy.resume import ResumeNotReady, plan_resume

    effects = Effects()
    slow, started = asyncio.Event(), asyncio.Event()
    brains = {
        "status": Brain(finish("all fine")),
        "maintain": Brain(tool("fake.slow_write", text="fix"), finish("fixed")),
    }
    journal = ActionJournal(tmp_path / "journal")
    broker = ApprovalBroker()
    owner = Owner(broker, approve_all).start()
    flow = CaretakerPipeline(
        settings=ON,
        factory=factory_for(brains, effects, slow=slow, slow_started=started),
        project_id="p",
        status=spec("status", project_id="p"),
        maintain=spec("maintain", ("fake.slow_write",), project_id="p"),
        broker=broker,
        journal=journal,
    )
    run = asyncio.create_task(flow.start())
    await asyncio.wait_for(started.wait(), 5)
    await flow.cancel()
    await asyncio.gather(run, return_exceptions=True)
    await owner.stop()
    await journal.close()
    reopened = ActionJournal(tmp_path / "journal")
    (view,) = await reopened.list_unfinished()
    assert [(a.tool, a.state) for a in view.actions] == [("fake.slow_write", "uncertain")]
    with pytest.raises(ResumeNotReady):
        plan_resume(view, {"fake.slow_write"})
    await reopened.close()


async def test_a_teardown_failure_is_visible_in_the_knights_view(monkeypatch):
    monkeypatch.setattr(runtime_module, "TEARDOWN_S", 0.1)
    effects = Effects()

    async def factory(ctx):
        stack = AsyncExitStack()

        async def stuck() -> None:
            await asyncio.Event().wait()

        stack.push_async_callback(stuck)
        return KnightResources(
            registry=fake_registry(effects, ctx.name), model=Brain(finish("a")), stack=stack
        )

    c = Coordinator("g", settings=ON, factory=factory, allowed_tools=TOOLS)
    await c.run(plan("a"))
    (row,) = c.view()["knights"]
    assert row["teardown"] == "knight_teardown_timeout"
    assert c.record()["knights"][0]["teardown"] == "knight_teardown_timeout"


def test_unused_names_are_real():
    assert ToolRegistry and Tool
