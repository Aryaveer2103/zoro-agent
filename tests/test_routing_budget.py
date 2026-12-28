"""9.2 task budgets (D119.4-5): hard caps on model calls, machine time, tokens and cost; races,
cancellation, unknown usage and composition with the knight budgets."""

import asyncio

import pytest
from routing_fakes import Recorder, finish

from zoro.agent.runtime import AgentRuntime, RuntimeConfig
from zoro.agent.state import AgentState, Status
from zoro.intelligence.generative.base import GenerationRequest, ProviderError
from zoro.knights.limits import Budget, KnightBudget
from zoro.knights.runtime import BudgetedModel
from zoro.routing.budget import BudgetedProvider, TaskBudget
from zoro.routing.settings import CEILINGS, RouteBudget
from zoro.tools.registry import ToolRegistry


def request(size=100):
    return GenerationRequest(instructions="x" * size, context={}, output_schema={})


def budget(**caps):
    return TaskBudget(RouteBudget(**caps))


def test_defaults_are_conservative_and_ceilings_cannot_be_raised():
    caps = RouteBudget()
    assert (caps.model_calls, caps.machine_s, caps.tokens, caps.cost_usd) == (24, 300, None, None)
    with pytest.raises(ValueError):
        RouteBudget(model_calls=CEILINGS["model_calls"] + 1)
    with pytest.raises(ValueError):
        RouteBudget(machine_s=CEILINGS["machine_s"] + 1)
    with pytest.raises(ValueError):
        RouteBudget(model_calls=0)


async def test_model_call_cap_is_hard_and_charged_before_sending():
    inner = Recorder(*[finish()] * 10)
    provider = BudgetedProvider(inner, budget(model_calls=3))
    for _ in range(3):
        await provider.generate(request())
    with pytest.raises(ProviderError) as refused:
        await provider.generate(request())
    assert refused.value.code == "route_budget_exhausted"
    assert inner.calls == 3


async def test_concurrent_callers_never_overshoot_the_call_cap():
    inner = Recorder(*[finish()] * 50, delay=0.01)
    shared = budget(model_calls=5)
    provider = BudgetedProvider(inner, shared)
    results = await asyncio.gather(
        *(provider.generate(request()) for _ in range(20)), return_exceptions=True
    )
    assert inner.calls == 5
    assert sum(not isinstance(r, Exception) for r in results) == 5
    assert shared.used["model_calls"] == 5


async def test_token_cap_reserves_before_the_call_and_holds_under_a_race():
    from zoro.agent.context import input_bytes

    inner = Recorder(*[finish()] * 50, tokens=(100, 50), delay=0.01)
    need = input_bytes(request(300)) + 200
    shared = budget(tokens=2 * need + need // 2, output_reserve_tokens=200)
    provider = BudgetedProvider(inner, shared)
    # Each call reserves its input bytes + 200 output tokens: at most two fit at once.
    results = await asyncio.gather(
        *(provider.generate(request(300)) for _ in range(6)), return_exceptions=True
    )
    assert inner.calls == 2
    assert shared.tokens_used == 300
    assert all(isinstance(r, ProviderError) for r in results if not hasattr(r, "data"))


async def test_unknown_tokens_with_a_token_cap_refuse_the_next_call():
    inner = Recorder(finish(), finish(), tokens=None)
    shared = budget(tokens=100_000)
    provider = BudgetedProvider(inner, shared)
    await provider.generate(request())
    assert shared.tokens_used is None  # UNKNOWN, never zero.
    with pytest.raises(ProviderError) as refused:
        await provider.generate(request())
    assert refused.value.code == "route_budget_tokens_unknown"
    assert inner.calls == 1


async def test_unknown_tokens_without_a_cap_are_shown_unknown_and_do_not_stop():
    inner = Recorder(finish(), finish(), tokens=None)
    shared = budget()
    provider = BudgetedProvider(inner, shared)
    await provider.generate(request())
    await provider.generate(request())
    assert shared.tokens_used is None and inner.calls == 2
    assert "UNKNOWN" in shared.line()


async def test_cost_cap_stops_at_the_cap_and_unknown_cost_fails_closed():
    inner = Recorder(*[finish()] * 5, cost=0.4)
    shared = budget(cost_usd=1.0, tokens=100_000)
    provider = BudgetedProvider(inner, shared)
    await provider.generate(request())
    await provider.generate(request())
    await provider.generate(request())  # 1.2 >= 1.0 after this one: the call that crosses it
    with pytest.raises(ProviderError) as refused:
        await provider.generate(request())
    assert refused.value.code == "route_budget_exhausted" and inner.calls == 3
    unknown = Recorder(finish(), finish(), cost=None)
    capped = budget(cost_usd=5.0, tokens=100_000)
    guarded = BudgetedProvider(unknown, capped)
    await guarded.generate(request())
    with pytest.raises(ProviderError) as refused:
        await guarded.generate(request())
    assert refused.value.code == "route_budget_cost_unknown" and unknown.calls == 1


async def test_reported_output_beyond_the_reservation_is_recorded_and_stops_calls():
    inner = Recorder(finish(), finish(), tokens=(10, 5000))
    shared = budget(tokens=10_000, output_reserve_tokens=100)
    provider = BudgetedProvider(inner, shared)
    await provider.generate(request())
    assert shared.overshoot
    with pytest.raises(ProviderError) as refused:
        await provider.generate(request())
    assert refused.value.code == "route_budget_exhausted"


async def test_each_call_is_bounded_by_the_remaining_machine_time():
    inner = Recorder(finish(), delay=5.0)
    shared = budget(machine_s=0.05)
    provider = BudgetedProvider(inner, shared)
    with pytest.raises(ProviderError) as refused:
        await provider.generate(request())
    assert refused.value.code == "route_budget_exhausted"
    assert shared.exhausted == "machine_s"


async def test_cancellation_keeps_the_charge_and_makes_usage_unknown():
    inner = Recorder(finish(), finish(), delay=10.0)
    shared = budget(model_calls=2, tokens=100_000)
    provider = BudgetedProvider(inner, shared)
    task = asyncio.create_task(provider.generate(request()))
    await inner.started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert shared.used["model_calls"] == 1  # Never refunded: the call may have been sent.
    assert shared.tokens_used is None
    with pytest.raises(ProviderError) as refused:
        await provider.generate(request())
    assert refused.value.code == "route_budget_tokens_unknown"


async def test_a_failed_call_is_never_retried_by_the_routing_layer():
    inner = Recorder(error="provider_unavailable")
    provider = BudgetedProvider(inner, budget())
    with pytest.raises(ProviderError) as failed:
        await provider.generate(request())
    assert failed.value.code == "provider_unavailable"
    assert inner.calls == 1


async def test_attempt_machine_time_accumulates_and_never_resets():
    shared = budget(machine_s=10)
    shared.add_machine_s(4.0)
    shared.add_machine_s(4.0)
    assert shared.machine_left() == pytest.approx(2.0)
    shared.add_machine_s(5.0)
    assert shared.machine_left() == 0
    with pytest.raises(ProviderError):
        await BudgetedProvider(Recorder(finish()), shared).generate(request())


def test_view_and_line_show_every_cap_and_unknowns():
    shared = budget(model_calls=4, tokens=1000)
    view = shared.view()
    assert view["model_calls"] == {"used": 0, "limit": 4}
    assert view["tokens"]["limit"] == 1000 and view["cost_usd"]["limit"] is None
    line = shared.line()
    assert "0 of 4 model calls" in line and "no cost cap" in line


class _Knight:
    """The parts of KnightRuntime that BudgetedModel touches."""

    def __init__(self, knight_budget):
        self.budget, self.exhausted, self.models_used = knight_budget, None, []


async def test_route_budget_composes_with_a_knight_budget_the_tighter_wins():
    parent = Budget(wall_s=60, model_calls=20, tool_calls=100, output_bytes=65536)
    knight_budget = parent.reserve(KnightBudget(model_calls=3), "k1")
    route = TaskBudget.within(RouteBudget(model_calls=10), knight_budget)
    assert route.limit["model_calls"] == 3 and route.deadline == knight_budget.deadline
    inner = Recorder(*[finish()] * 10, cost=0.01)
    chain = BudgetedModel(BudgetedProvider(inner, route), _Knight(knight_budget))
    calls = 0
    for _ in range(5):
        try:
            await chain.generate(request())
            calls += 1
        except ProviderError:
            pass
    assert calls == inner.calls == 3
    assert knight_budget.cost_usd == pytest.approx(0.03)  # Reported cost reaches the knight.
    roomy = parent.reserve(KnightBudget(model_calls=6), "k2")
    tight = TaskBudget.within(RouteBudget(model_calls=2), roomy)
    inner2 = Recorder(*[finish()] * 10)
    guarded = BudgetedModel(BudgetedProvider(inner2, tight), _Knight(roomy))
    for _ in range(4):
        try:
            await guarded.generate(request())
        except ProviderError:
            pass
    assert inner2.calls == 2  # The route cap holds inside a knight with room to spare.


async def test_the_runtime_sees_an_exhausted_budget_as_a_provider_failure():
    inner = Recorder(*[{"kind": "tool", "call": {"name": "none", "arguments": {}}}] * 5)
    shared = budget(model_calls=2)
    state = AgentState(goal="loop")
    await AgentRuntime(
        BudgetedProvider(inner, shared), ToolRegistry(), config=RuntimeConfig(max_iterations=10)
    ).run(state)
    assert state.status == Status.FAILED
    assert state.failures[-1].code == "route_budget_exhausted"
    assert inner.calls == 2
