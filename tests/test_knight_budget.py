"""K.1 budgets (D113.4-5): trusted counters, parent bounds the aggregate, no reset."""

import pytest
from pydantic import ValidationError

from zoro.knights.limits import (
    CEILINGS,
    Budget,
    BudgetExhausted,
    KnightBudget,
    KnightSettings,
    TaskLimits,
)


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def task_budget(clock: Clock, **overrides: float) -> Budget:
    values = {"wall_s": 100.0, "model_calls": 10, "tool_calls": 20, "output_bytes": 4096}
    values.update(overrides)
    return Budget(clock=clock, **values)  # type: ignore[arg-type]


def test_defaults_are_conservative_and_knights_are_off():
    limits = TaskLimits()
    assert (limits.max_concurrent, limits.max_knights, limits.max_depth) == (3, 6, 1)
    assert (limits.wall_s, limits.model_calls, limits.tool_calls) == (900, 60, 120)
    assert limits.output_bytes == 65536
    knight = KnightBudget()
    assert (knight.wall_s, knight.model_calls, knight.tool_calls, knight.output_bytes) == (
        300,
        16,
        32,
        16384,
    )
    assert KnightSettings().enabled is False


@pytest.mark.parametrize(
    "field,value",
    [
        ("max_concurrent", CEILINGS["max_concurrent"] + 1),
        ("max_knights", CEILINGS["max_knights"] + 1),
        ("max_depth", 2),
        ("wall_s", CEILINGS["wall_s"] + 1),
        ("model_calls", CEILINGS["model_calls"] + 1),
        ("tool_calls", CEILINGS["tool_calls"] + 1),
        ("output_bytes", CEILINGS["output_bytes"] + 1),
        ("max_concurrent", 0),
    ],
)
def test_configuration_cannot_exceed_code_ceilings(field, value):
    with pytest.raises(ValidationError):
        TaskLimits(**{field: value})


def test_limits_refuse_unknown_fields_such_as_a_retry_count():
    with pytest.raises(ValidationError):
        TaskLimits(retries=3)  # type: ignore[call-arg]


def test_charge_refuses_past_the_limit_and_says_which_dimension():
    clock = Clock()
    budget = task_budget(clock, model_calls=2)
    budget.charge("model_calls")
    budget.charge("model_calls")
    with pytest.raises(BudgetExhausted) as caught:
        budget.charge("model_calls")
    assert caught.value.dimension == "model_calls"
    assert budget.exhausted == "model_calls"
    assert budget.used["model_calls"] == 2  # The refused charge is not counted as used.


def test_child_reservation_is_bounded_by_what_the_parent_has_left():
    clock = Clock()
    parent = task_budget(clock)
    first = parent.reserve(KnightBudget(model_calls=7, tool_calls=5, output_bytes=1024), "a")
    assert first.limit["model_calls"] == 7
    second = parent.reserve(KnightBudget(model_calls=7, tool_calls=5, output_bytes=1024), "b")
    # Only 3 model calls remained: the child gets min(asked, remaining), never more.
    assert second.limit["model_calls"] == 3
    assert parent.remaining("model_calls") == 0
    with pytest.raises(BudgetExhausted):
        parent.reserve(KnightBudget(), "c")


def test_aggregate_child_use_never_exceeds_the_parent():
    clock = Clock()
    parent = task_budget(clock, model_calls=10)
    children = [
        parent.reserve(KnightBudget(model_calls=4, tool_calls=4, output_bytes=1024), name)
        for name in "abc"
    ]
    spent = 0
    for child in children:
        while True:
            try:
                child.charge("model_calls")
            except BudgetExhausted:
                break
            spent += 1
    assert spent == 10
    assert parent.live()["model_calls"] <= parent.limit["model_calls"]


def test_closing_a_child_returns_the_unused_reservation_but_never_resets_use():
    clock = Clock()
    parent = task_budget(clock, model_calls=10)
    child = parent.reserve(KnightBudget(model_calls=6), "a")
    child.charge("model_calls", 4)
    child.close()
    assert parent.used["model_calls"] == 4
    assert parent.remaining("model_calls") == 6
    retry = parent.reserve(KnightBudget(model_calls=16), "a-retry")
    assert retry.limit["model_calls"] == 6  # A retry starts from what is left, not afresh.
    child.close()  # Closing twice changes nothing.
    assert parent.used["model_calls"] == 4


def test_a_closed_child_cannot_be_charged_or_reopened():
    clock = Clock()
    parent = task_budget(clock)
    child = parent.reserve(KnightBudget(), "a")
    child.close()
    with pytest.raises(BudgetExhausted):
        child.charge("tool_calls")
    assert not hasattr(child, "reset")
    assert not hasattr(parent, "reset")


def test_child_wall_deadline_never_passes_the_parent_deadline():
    clock = Clock()
    parent = task_budget(clock, wall_s=100)
    clock.now += 90
    child = parent.reserve(KnightBudget(wall_s=300), "late")
    assert child.deadline == parent.deadline
    assert child.seconds_left() == pytest.approx(10)
    clock.now += 11
    with pytest.raises(BudgetExhausted) as caught:
        parent.reserve(KnightBudget(), "too-late")
    assert caught.value.dimension == "wall_s"


def test_a_child_cannot_reserve_a_grandchild_beyond_its_own_limit():
    clock = Clock()
    parent = task_budget(clock, tool_calls=20)
    child = parent.reserve(KnightBudget(tool_calls=5), "a")
    grandchild = child.reserve(KnightBudget(tool_calls=50), "a.1")
    assert grandchild.limit["tool_calls"] == 5
    assert parent.remaining("tool_calls") == 15


def test_tokens_are_unknown_until_reported_never_zero():
    clock = Clock()
    budget = task_budget(clock)
    assert budget.tokens is None
    budget.add_tokens(None)
    assert budget.tokens is None
    budget.add_tokens(12)
    budget.add_tokens(None)
    assert budget.tokens is None  # One unknown makes the total unknown.


def test_view_reports_used_and_limit_per_dimension():
    clock = Clock()
    budget = task_budget(clock)
    budget.charge("tool_calls", 3)
    view = budget.view()
    assert view["tool_calls"] == {"used": 3, "limit": 20}
    assert view["wall_s"]["limit"] == 100
