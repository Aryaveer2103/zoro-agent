"""Hosted Phase T finding 6: harness pacing must not spend the task timeout (D130).

Four recorded runs ended at the 150 s deadline with 88-94% of it asleep in the harness's 20 s
start-to-start pacing (for example `capability.select_option` R2: model 15.9 s, pacing 134 s,
8 calls). The pacing sleep ran inside the provider call, inside the runtime's deadline. A profile
run now paces in the runtime's checkpoint, which the runtime keeps outside its deadline, so the
timeout applies to time excluding pacing; model, tool and pacing time are reported separately.
These tests scale that run down (0.2 s pacing, 0.5 s budget) and use real clocks.
"""

import json
import os
from pathlib import Path

import pytest

from zoro.agent.runtime import AgentRuntime, RuntimeConfig
from zoro.agent.state import AgentState, Status
from zoro.contracts import Model
from zoro.evals import profile
from zoro.intelligence.generative.base import Generation
from zoro.policy.approvals import PolicyEngine
from zoro.policy.risk import ActionRisk
from zoro.tools.base import Tool

RECORDED = Path(os.environ.get("ZORO_RECORDED_RUN", "no-recorded-run"))  # One run's folder.
INTERVAL, BUDGET, CALLS = 0.2, 0.5, 6


class Empty(Model):
    n: int = 0  # Varied: an identical call is stopped by the repeat guard (D132).


class Out(Model):
    text: str


class Planner:
    """CALLS - 1 reads, then a finish; `think` seconds of model time per call."""

    def __init__(self, think=0.0):
        self.think, self.calls = think, 0

    async def generate(self, request):
        import asyncio

        self.calls += 1
        if self.think:
            await asyncio.sleep(self.think)
        if self.calls < CALLS:
            return Generation(
                data={"kind": "tool", "call": {"name": "read", "arguments": {"n": self.calls}}}
            )
        return Generation(data={"kind": "finish", "result": "done"})


def _registry(trace):
    async def read(args):
        return Out(text="x")

    registry = profile.MeasuredRegistry(trace)
    registry.register(Tool("read", "read", Empty, Out, ActionRisk.READ, read))
    return registry


async def _profiled(paced, *, harness):
    trace = profile.Trace(max_steps=CALLS + 2)
    config = RuntimeConfig(max_iterations=CALLS + 2, timeout_seconds=BUDGET)
    if harness:
        runtime = profile.profile_runtime(
            paced, trace, _registry(trace), policy=PolicyEngine(), config=config
        )
    else:  # The baseline wiring: pacing inside the provider call, inside the deadline.
        runtime = AgentRuntime(
            profile.MeasuredProvider(paced, trace), _registry(trace), config=config
        )
    state = AgentState(goal="g")
    trace.begin_runtime()
    await runtime.run(state)
    trace.end_runtime()
    return state, trace.export(state, total_ms=trace.runtime_ms)


async def test_baseline_wiring_lets_pacing_end_the_run():
    # Control: reproduces the recorded failure class. (CALLS - 1) x 0.2 s of sleep > 0.5 s.
    state, data = await _profiled(
        profile.PacedProvider(Planner(), min_call_interval=INTERVAL), harness=False
    )
    assert state.status == Status.TIMED_OUT
    assert data["pacing_ms"] >= BUDGET * 1000 * 0.8


async def test_profile_runs_apply_the_timeout_to_time_excluding_pacing():
    state, data = await _profiled(
        profile.PacedProvider(Planner(), min_call_interval=INTERVAL), harness=True
    )
    assert state.status == Status.COMPLETED and state.model_calls == CALLS
    assert data["pacing_ms"] >= (CALLS - 1) * INTERVAL * 1000 * 0.95  # Pacing really happened...
    assert data["pacing_ms"] > BUDGET * 1000  # ...for longer than the whole budget...
    assert data["active_ms"] < BUDGET * 1000  # ...and only the active time was timed.
    assert data["active_ms"] == pytest.approx(data["run_ms"] - data["pacing_ms"])


async def test_model_tool_and_pacing_time_are_reported_separately_per_step():
    state, data = await _profiled(
        profile.PacedProvider(Planner(think=0.01), min_call_interval=INTERVAL), harness=True
    )
    assert state.status == Status.COMPLETED
    for row in data["steps"]:
        assert row["wall_ms"] == pytest.approx(
            row["model_ms"]
            + row["pacing_ms"]
            + row["capture_ms"]
            + row["tool_ms"]
            + row["overhead_ms"]
        )
        assert row["model_ms"] >= 9 and row["overhead_ms"] < 50  # Pacing is not overhead.
    assert data["steps"][0]["pacing_ms"] < 1  # Nothing to wait for before the first call.
    assert all(row["pacing_ms"] >= INTERVAL * 1000 * 0.5 for row in data["steps"][1:])
    assert "pacing" in profile.time_split(data) and "active" in profile.time_split(data)


async def test_the_timeout_still_ends_a_run_whose_active_time_is_too_long():
    slow = profile.PacedProvider(Planner(think=0.2), min_call_interval=INTERVAL)
    state, data = await _profiled(slow, harness=True)
    assert state.status == Status.TIMED_OUT
    assert state.failures[-1].code == "timeout"
    assert data["active_ms"] >= BUDGET * 1000 * 0.95


async def test_a_caller_that_does_not_pace_first_is_still_paced():
    # The write gate's extra model call goes straight to generate(): pacing is kept there.
    paced = profile.PacedProvider(Planner(), min_call_interval=INTERVAL)
    await paced.generate(None)
    await paced.generate(None)
    assert paced.pacing_ms >= INTERVAL * 1000 * 0.9


def test_the_recorded_select_option_r2_was_pacing_bound():
    if not (RECORDED / "profile.json").is_file():
        pytest.skip("recorded campaign folder not on this machine")
    data = json.loads((RECORDED / "profile.json").read_text("utf-8"))
    assert data["result"]["failure_code"] == "timeout" and data["model_calls"] == 8
    active = data["run_ms"] - data["pacing_ms"]
    assert data["pacing_ms"] > 0.85 * data["run_ms"] and active < 150_000 * 0.15
