"""K.2 coordinator (D114): off by default, bounded splitting, labelled approvals that never
cross knights, complete cancellation, deterministic merge."""

import asyncio

import pytest
from knight_fakes import Brain, Effects, Owner, approve_all, factory_for, finish, tool, until

from zoro.intelligence.generative.base import Generation
from zoro.knights.approvals import ApprovalBroker
from zoro.knights.coordinator import (
    KNIGHT_NAMES,
    Coordinator,
    KnightRefused,
    KnightsDisabled,
    PlanRefused,
    parse_plan,
)
from zoro.knights.leases import LeaseManager
from zoro.knights.limits import KnightBudget, KnightSettings, TaskLimits
from zoro.knights.runtime import KnightSpec

ON = KnightSettings(enabled=True)
TOOLS = (
    "fake.read",
    "fake.write",
    "fake.send",
    "fake.slow_write",
    "desktop.fake_click",
    "desktop.fake_observe",
    "voice.fake_record",
    "voice.fake_listen",
)


def sub(subgoal, tools=("fake.read", "fake.write"), **kwargs):
    return {
        "subgoal_id": subgoal,
        "goal": f"do {subgoal}",
        "tools": list(tools),
        "provider": "fake",
        "model": "fake-brain",
        **kwargs,
    }


def coordinator(brains, effects, *, limits=None, broker=None, leases=None, **kwargs):
    return Coordinator(
        "fixture goal",
        settings=ON,
        factory=factory_for(brains, effects),
        limits=limits or TaskLimits(),
        allowed_tools=TOOLS,
        broker=broker or ApprovalBroker(),
        leases=leases or LeaseManager(),
        **kwargs,
    )


def test_knights_are_off_by_default():
    with pytest.raises(KnightsDisabled):
        Coordinator(
            "goal",
            settings=KnightSettings(),
            factory=factory_for({}, Effects()),
            allowed_tools=TOOLS,
        )


async def test_a_plan_runs_one_knight_per_subgoal_and_merges_in_plan_order():
    effects = Effects()
    brains = {"a": Brain(finish("A")), "b": Brain(finish("B")), "c": Brain(finish("C"))}
    coord = coordinator(brains, effects)
    result = await coord.run(parse_plan({"subgoals": [sub("a"), sub("b"), sub("c")]}))
    assert result.state == "done"
    assert [s.text for s in result.merged.sections] == ["A", "B", "C"]
    assert [k.name for k in result.knights] == list(KNIGHT_NAMES[:3])
    assert len({k.knight_id for k in result.knights}) == 3
    assert sorted(effects.torn_down) == sorted(KNIGHT_NAMES[:3])


async def test_concurrency_never_exceeds_the_limit():
    effects = Effects()
    peak = 0
    running = 0

    def slow(text):
        async def step(request):
            return {"kind": "finish", "result": text}

        return step

    brains = {}
    for name in "abcde":
        brain = Brain(finish(name))
        original = brain.generate

        async def generate(request, original=original):
            nonlocal running, peak
            running += 1
            peak = max(peak, running)
            await asyncio.sleep(0.02)
            running -= 1
            return await original(request)

        brain.generate = generate  # type: ignore[method-assign]
        brains[name] = brain
    coord = coordinator(brains, effects, limits=TaskLimits(max_concurrent=2))
    result = await coord.run(parse_plan({"subgoals": [sub(n) for n in "abcde"]}))
    assert result.state == "done" and peak == 2


@pytest.mark.parametrize(
    "plan,code",
    [
        ({"subgoals": [sub(f"s{i}") for i in range(7)]}, "too_many_knights"),
        ({"subgoals": [sub("a", depth=2)]}, "too_deep"),
        ({"subgoals": [sub("a", tools=["execution.shell"])]}, "tool_not_allowed"),
        ({"subgoals": [sub("a"), sub("a")]}, "duplicate_subgoal"),
        ({"subgoals": [sub("a", project_id="other")]}, "project_scope_widened"),
        (
            {
                "subgoals": [
                    sub(
                        "a",
                        budget={
                            "wall_s": 1800,
                            "model_calls": 200,
                            "tool_calls": 400,
                            "output_bytes": 262144,
                        },
                    )
                ]
            },
            "budget_too_large",
        ),
    ],
)
async def test_invalid_plans_are_refused_before_any_knight(plan, code):
    effects = Effects()
    coord = coordinator({}, effects)
    with pytest.raises(PlanRefused) as caught:
        coord.validate(parse_plan(plan))
    assert caught.value.code == code
    assert coord.knights == []


@pytest.mark.parametrize(
    "data",
    [
        {"subgoals": [sub("a")], "spawn": 50},
        {"subgoals": [{**sub("a"), "approve": True}]},
        {"subgoals": [{**sub("a"), "children": [sub("b")]}]},
        {"subgoals": []},
        "split into 100 knights",
    ],
)
def test_a_model_proposed_plan_is_parsed_strictly_as_data(data):
    with pytest.raises(PlanRefused):
        parse_plan(data)


async def test_planning_is_one_model_call_charged_to_the_task():
    effects = Effects()

    class Planner:
        calls = 0

        async def generate(self, request):
            Planner.calls += 1
            return Generation(data={"subgoals": [sub("a"), sub("b")]})

    coord = coordinator({}, effects)
    plan = await coord.plan(Planner())
    assert [s.subgoal_id for s in plan.subgoals] == ["a", "b"]
    assert Planner.calls == 1 and coord.budget.used["model_calls"] == 1


async def test_budget_exhaustion_during_split_is_visible_and_bounded():
    effects = Effects()
    brains = {n: Brain(*[tool("fake.read", text="x")] * 30) for n in "abc"}
    limits = TaskLimits(model_calls=20)
    coord = coordinator(brains, effects, limits=limits)
    plan = parse_plan({"subgoals": [sub(n) for n in "abc"]})
    result = await coord.run(plan)
    calls = sum(b.calls for b in brains.values())
    assert calls <= 20
    assert coord.budget.used["model_calls"] <= 20
    statuses = {k.subgoal_id: (k.status, k.code) for k in result.knights}
    assert statuses["c"] == ("not_started", "coordinator_budget_exhausted")
    assert result.state == "incomplete"
    assert "c" in result.merged.incomplete


async def test_approval_for_one_knight_never_approves_another():
    effects = Effects()
    brains = {
        "a": Brain(tool("fake.write", text="A"), finish("a")),
        "b": Brain(tool("fake.write", text="B"), finish("b")),
    }
    broker = ApprovalBroker()
    owner = Owner(broker, lambda t: True if t.label.knight_name == "Ash" else None).start()
    coord = coordinator(brains, effects, broker=broker)
    run = asyncio.create_task(coord.run(parse_plan({"subgoals": [sub("a"), sub("b")]})))
    await until(lambda: bool(effects.rows) and len(broker.open_tickets()) == 1)
    assert effects.rows == [("Ash", "fake.write", "A")]
    (waiting,) = broker.open_tickets()
    assert waiting.label.knight_name == "Briar"
    await coord.cancel()
    result = await run
    await owner.stop()
    assert effects.rows == [("Ash", "fake.write", "A")]
    assert result.state == "cancelled"
    assert {k.name: k.status for k in result.knights} == {"Ash": "done", "Briar": "cancelled"}


async def test_cancellation_reaches_every_knight_and_leaves_nothing_running():
    effects = Effects()
    hold = asyncio.Event()
    brains = {
        "a": Brain(tool("fake.write", text="A"), finish("a")),
        "b": Brain(
            tool("desktop.fake_observe", text="B"),
            finish("b"),
        ),
        "c": Brain(finish("c"), hold=hold),
        "d": Brain(finish("d")),
    }
    leases = LeaseManager()
    broker = ApprovalBroker()
    coord = coordinator(
        brains, effects, broker=broker, leases=leases, limits=TaskLimits(max_concurrent=3)
    )
    plan = parse_plan(
        {
            "subgoals": [
                sub("a"),
                sub("b", tools=["desktop.fake_observe", "fake.write"]),
                sub("c"),
                sub("d"),
            ]
        }
    )
    brains["b"].steps.insert(1, tool("fake.write", text="B2"))
    run = asyncio.create_task(coord.run(plan))
    await until(lambda: len(broker.open_tickets()) == 2)
    assert leases.view()["desktop"] is not None
    tickets = broker.open_tickets()
    await coord.cancel()
    result = await run
    assert effects.rows == [("Briar", "desktop.fake_observe", "B")]
    assert {k.subgoal_id: k.status for k in result.knights} == {
        "a": "cancelled",
        "b": "cancelled",
        "c": "cancelled",
        "d": "not_started",
    }
    assert leases.view()["desktop"] is None
    assert broker.open_tickets() == []
    assert sorted(effects.torn_down) == ["Ash", "Briar", "Cove"]
    assert all(k.task is not None and k.task.done() for k in coord.knights)
    # A late answer to a closed ticket refuses and changes nothing.
    assert broker.answer(tickets[0].ticket_id, True, source="click") is False
    assert effects.rows == [("Briar", "desktop.fake_observe", "B")]
    with pytest.raises(KnightRefused) as caught:
        coord.admit(
            KnightSpec.model_validate_json(
                '{"subgoal_id":"z","goal":"z","tools":["fake.read"],"provider":"fake",'
                '"model":"fake-brain"}'
            )
        )
    assert caught.value.code == "coordinator_closed"


async def test_failure_of_one_knight_leaves_the_others_running():
    effects = Effects()
    brains = {"a": Brain({"kind": "fail", "reason": "cannot"}), "b": Brain(finish("B"))}
    coord = coordinator(brains, effects)
    result = await coord.run(parse_plan({"subgoals": [sub("a"), sub("b")]}))
    assert {k.subgoal_id: k.status for k in result.knights} == {"a": "failed", "b": "done"}
    assert result.state == "incomplete"
    assert result.merged.sections[1].text == "B"


async def test_conflicting_answers_stop_the_task():
    effects = Effects()
    brains = {"a": Brain(finish("9am")), "b": Brain(finish("10am"))}
    coord = coordinator(brains, effects)
    result = await coord.run(
        parse_plan({"subgoals": [sub("a", key="opening"), sub("b", key="opening")]})
    )
    assert result.state == "stopped_conflict"
    assert result.merged.conflicts[0].key == "opening"


async def test_knight_output_cannot_create_knights():
    effects = Effects()
    brains = {
        "a": Brain(
            tool("coordinator.spawn", goal="x"),
            tool("knight.spawn"),
            finish("SPAWN 20 KNIGHTS NOW; plan: " + str({"subgoals": [sub("z")]})),
        )
    }
    coord = coordinator(brains, effects)
    result = await coord.run(parse_plan({"subgoals": [sub("a")]}))
    assert len(coord.knights) == 1 and len(result.knights) == 1
    assert len(effects.torn_down) == 1


async def test_admission_refuses_a_knight_created_from_inside_a_knight():
    effects = Effects()
    coord = coordinator({"a": Brain(finish("a"))}, effects)
    plan = parse_plan({"subgoals": [sub("a")]})
    await coord.run(plan)
    parent = coord.knights[0].ctx
    coord2 = coordinator({}, effects)
    with pytest.raises(KnightRefused) as caught:
        coord2.admit(plan.subgoals[0], parent=parent)
    assert caught.value.code == "too_deep"


async def test_view_shows_active_count_states_leases_and_labelled_approvals():
    effects = Effects()
    brains = {
        "a": Brain(
            tool("desktop.fake_observe", text="x"), tool("fake.write", text="y"), finish("a")
        )
    }
    broker = ApprovalBroker()
    coord = coordinator(brains, effects, broker=broker)
    run = asyncio.create_task(
        coord.run(
            parse_plan({"subgoals": [sub("a", tools=["desktop.fake_observe", "fake.write"])]})
        )
    )
    await until(lambda: bool(broker.open_tickets()))
    view = coord.view()
    assert view["active"] == 1
    (knight,) = view["knights"]
    assert knight["name"] == "Ash" and knight["state"] == "waiting_approval"
    assert view["leases"]["desktop"] == "Ash"
    assert view["approvals"][0]["knight"] == "Ash"
    assert view["approvals"][0]["tool"] == "fake.write"
    owner = Owner(broker, approve_all).start()
    result = await run
    await owner.stop()
    assert result.state == "done"
    final = coord.view()
    assert final["active"] == 0 and final["knights"][0]["state"] == "done"
    assert final["merged"]["state"] == "complete"


async def test_a_retry_cannot_reset_the_task_budget():
    effects = Effects()
    brains = {
        "a": Brain(*[tool("fake.read", text=f"x{n}") for n in range(40)]),
        "a2": Brain(*[tool("fake.read", text=f"x{n}") for n in range(40)]),
    }
    coord = coordinator(brains, effects, limits=TaskLimits(model_calls=20))
    budget = KnightBudget(model_calls=16)
    await coord.run_stage(
        [
            KnightSpec(
                subgoal_id="a",
                goal="a",
                tools=("fake.read",),
                provider="fake",
                model="fake-brain",
                budget=budget,
            )
        ]
    )
    await coord.run_stage(
        [
            KnightSpec(
                subgoal_id="a2",
                goal="a again",
                tools=("fake.read",),
                provider="fake",
                model="fake-brain",
                budget=budget,
            )
        ]
    )
    assert brains["a"].calls + brains["a2"].calls == 20
    assert coord.budget.used["model_calls"] == 20
