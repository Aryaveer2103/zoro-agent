"""Owner-requested Phase 9 follow-ups: refuse unbounded cost and compound commands."""

import pytest
from routing_fakes import Recorder, finish
from test_routing_shell import RHarness

from zoro.intelligence.generative.base import ProviderError
from zoro.routing.budget import BudgetedProvider, TaskBudget
from zoro.routing.fast_path import classify
from zoro.routing.settings import RouteBudget, load


def test_cost_cap_without_token_cap_refuses_at_load_with_plain_reason(tmp_path):
    path = tmp_path / "routing.json"
    path.write_text('{"budget":{"cost_usd":1.0}}', encoding="utf-8")
    with pytest.raises(ValueError, match="cost cap needs a token cap"):
        load(path)
    assert path.read_text() == '{"budget":{"cost_usd":1.0}}'


@pytest.mark.parametrize(
    "command",
    [
        "launch app Notepad and Calculator",
        "launch app Notepad THEN Calculator",
        "read file a;b.txt",
        'read file "a and b.txt"',
        'summarise file "a then b.txt"',
        "open https://example.test/a;b",
        "launch app Notepad and ",
        " then list windows",
    ],
)
def test_compound_command_always_uses_normal_path(command):
    result = classify(command, ("desktop.launch_app", "workspace.read", "browser.navigate"))
    assert result.match is None and result.reason == "not_simple"


async def test_crossing_cost_call_is_last_and_has_token_output_bound():
    from test_routing_budget import request

    inner = Recorder(*[finish()] * 5, cost=0.6)
    budget = TaskBudget(RouteBudget(cost_usd=1.0, tokens=100_000))
    provider = BudgetedProvider(inner, budget)
    await provider.generate(request())
    await provider.generate(request())
    with pytest.raises(ProviderError):
        await provider.generate(request())
    assert inner.calls == 2 and all(limit is not None for limit in inner.limits)
    assert "crossing call is the last" in budget.line()
    assert "size is bounded by the token cap" in budget.line()


async def test_cost_explanation_is_on_the_card(tmp_path):
    from test_routing_shell import ON

    settings = ON.model_copy(update={"budget": RouteBudget(cost_usd=1.0, tokens=100_000)})
    h = RHarness(tmp_path, Recorder(), settings=settings)
    await h.start()
    try:
        h.core.submit("launch app Notepad")
        await h.until(lambda: h.view()["approval"] is not None)
        facts = str(h.view()["approval"]["facts"])
        assert "crossing call is the last" in facts
        assert "size is bounded by the token cap" in facts
    finally:
        await h.stop()
