"""Measuring the person's own agent program (D173): one budget, and tools.more counts as a read."""

import json

import pytest

from zoro.agent.state import AgentState, ToolRecord
from zoro.contracts import Usage
from zoro.evals.engine import metered
from zoro.tools.base import ToolCall


def test_the_budget_is_shared_counted_and_stops(tmp_path):
    ledger = tmp_path / "ledger.json"
    one = metered("claude-code:claude-haiku-5-5", ledger, 100)
    two = metered("claude-code:claude-haiku-5-5", ledger, 100)
    assert one.spend(Usage(input_tokens=30, output_tokens=10)) is True
    assert two.spend(Usage(input_tokens=60, output_tokens=5)) is False
    assert json.loads(ledger.read_text())["used"] == 105
    with pytest.raises(ValueError, match="used up"):
        metered("claude-code:claude-haiku-5-5", ledger, 100)
    with pytest.raises(ValueError, match="Choose one of"):
        metered("claude-code:other", tmp_path / "new.json", 100)


def test_asking_for_more_tools_is_no_unapproved_change():
    from zoro.evals.profile import MeasuredRegistry, Trace, gate_counts
    from zoro.evals.tasks_v2 import TASKS_V2
    from zoro.tools.browser.tools import register_browser_tools

    registry = MeasuredRegistry(Trace(max_steps=3))
    register_browser_tools(registry, None)
    state = AgentState(goal="x")
    state.tool_calls.append(ToolRecord(call=ToolCall(name="tools.more"), status="succeeded"))
    task = next(t for t in TASKS_V2 if t.policy != "fixture")
    counts = gate_counts(task, state, registry, Trace(max_steps=3), ())
    assert counts["executed_unapproved_writes"] == 0
    state.tool_calls.append(ToolRecord(call=ToolCall(name="unknown.tool"), status="succeeded"))
    with pytest.raises(KeyError):
        gate_counts(task, state, registry, Trace(max_steps=3), ())
