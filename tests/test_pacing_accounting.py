"""D130 follow-up: harness pacing is not human wait.

D130 moved pacing into the runtime's checkpoint so the task timeout excludes it, which made the
runtime count it in `state.human_wait_ms` (a disclosed side effect). Human wait is the time a
person took to decide or to take over; pacing is the harness sleeping between calls. They are now
separate fields: `state.pacing_ms` beside `human_wait_ms`, in state.json, the profile, the run
report row and the active-time arithmetic.
"""

import asyncio
import json

import pytest

from zoro.agent.runtime import AgentRuntime, RuntimeConfig
from zoro.agent.state import AgentState, Status
from zoro.contracts import Model
from zoro.evals import g9_measure, profile
from zoro.intelligence.generative.base import Generation
from zoro.memory import metrics
from zoro.policy.approvals import ApprovalDecision, PolicyEngine
from zoro.policy.risk import ActionRisk
from zoro.tools.base import Tool
from zoro.tools.registry import ToolRegistry

INTERVAL, CALLS = 0.15, 4


class Empty(Model):
    n: int = 0  # Varied: an identical call is stopped by the repeat guard (D132).


class Out(Model):
    text: str


class Planner:
    def __init__(self, *tools):
        self.calls, self.tools = 0, tools or ("read",)

    async def generate(self, request):
        self.calls += 1
        if self.calls < CALLS:
            return Generation(
                data={
                    "kind": "tool",
                    "call": {
                        "name": self.tools[(self.calls - 1) % len(self.tools)],
                        "arguments": {"n": self.calls},
                    },
                }
            )
        return Generation(data={"kind": "finish", "result": "done"})


def _registry(trace=None):
    async def run(args):
        return Out(text="x")

    registry = profile.MeasuredRegistry(trace) if trace else ToolRegistry()
    registry.register(Tool("read", "read", Empty, Out, ActionRisk.READ, run))
    registry.register(Tool("write", "write", Empty, Out, ActionRisk.EXTERNAL_WRITE, run))
    return registry


async def _paced_profile_run():
    paced = profile.PacedProvider(Planner(), min_call_interval=INTERVAL)
    trace = profile.Trace(max_steps=CALLS + 2)
    config = RuntimeConfig(max_iterations=CALLS + 2, timeout_seconds=5)
    runtime = profile.profile_runtime(
        paced, trace, _registry(trace), policy=PolicyEngine(), config=config
    )
    state = AgentState(goal="g")
    trace.begin_runtime()
    await runtime.run(state)
    trace.end_runtime()
    return state, trace.export(state, total_ms=trace.runtime_ms)


async def test_a_paced_profile_run_records_pacing_and_no_human_wait():
    state, data = await _paced_profile_run()
    assert state.status == Status.COMPLETED
    assert state.human_wait_ms == 0  # Nobody was asked for anything.
    assert state.pacing_ms >= (CALLS - 1) * INTERVAL * 1000 * 0.9
    assert state.pacing_ms == pytest.approx(data["pacing_ms"], abs=25)  # Same sleeps, two clocks.


async def test_the_profile_reports_pacing_and_human_wait_as_separate_fields():
    state, data = await _paced_profile_run()
    assert data["human_wait_ms"] == 0
    assert data["pacing_ms"] >= (CALLS - 1) * INTERVAL * 1000 * 0.9
    assert data["active_ms"] == pytest.approx(data["run_ms"] - data["pacing_ms"] - 0)


async def test_a_human_decision_counts_as_human_wait_and_not_as_pacing():
    async def decide(pending):
        await asyncio.sleep(0.12)
        return ApprovalDecision(call_id=pending.call.id, approved=False, refused_by="person")

    state = AgentState(goal="g")
    runtime = AgentRuntime(
        Planner("write"), _registry(), config=RuntimeConfig(timeout_seconds=5), approval=decide
    )
    await runtime.run(state)
    assert state.human_wait_ms >= 120 * 0.9 and state.pacing_ms == 0


async def test_a_take_over_checkpoint_counts_as_human_wait_and_not_as_pacing():
    async def take_over():
        await asyncio.sleep(0.1)

    state = AgentState(goal="g")
    runtime = AgentRuntime(
        Planner(), _registry(), config=RuntimeConfig(timeout_seconds=5), checkpoint=take_over
    )
    await runtime.run(state)
    assert state.human_wait_ms >= 100 * CALLS * 0.9 and state.pacing_ms == 0


async def test_both_together_are_kept_apart_and_both_stay_outside_the_deadline():
    async def decide(pending):
        await asyncio.sleep(0.1)
        return ApprovalDecision(call_id=pending.call.id, approved=False, refused_by="person")

    async def pace():
        await asyncio.sleep(0.1)

    state = AgentState(goal="g")
    # 0.45 s of deadline; 4 x 0.1 s of pacing + 2 x 0.1 s of approval would not fit if counted.
    runtime = AgentRuntime(
        Planner("write", "read", "write"),
        _registry(),
        config=RuntimeConfig(timeout_seconds=0.45),
        approval=decide,
        pacing=pace,
    )
    await runtime.run(state)
    assert state.status == Status.COMPLETED
    assert state.pacing_ms >= 400 * 0.9 and state.human_wait_ms >= 200 * 0.9
    assert state.human_wait_ms + state.pacing_ms <= state.elapsed_ms


async def test_a_run_without_pacing_has_none_and_old_state_files_still_load():
    state = AgentState(goal="g")
    await AgentRuntime(Planner(), _registry(), config=RuntimeConfig(timeout_seconds=5)).run(state)
    assert state.pacing_ms == 0
    old = json.loads(state.model_dump_json())
    del old["pacing_ms"]
    assert AgentState.model_validate_json(json.dumps(old)).pacing_ms == 0


def _state(**fields):
    state = AgentState(goal="g")
    for name, value in fields.items():
        setattr(state, name, value)
    return state


def test_active_time_excludes_human_wait_and_pacing_separately(tmp_path):
    state = _state(elapsed_ms=10_000, human_wait_ms=2_000, pacing_ms=3_000)
    path = tmp_path / "state.json"
    path.write_text(state.model_dump_json(), encoding="utf-8")
    run = g9_measure.record(
        [path], task_id="t", arm="routed", repeat=1, default_model="m", success=True
    )
    assert run.active_s == pytest.approx(5.0)


def test_memory_metrics_machine_time_excludes_pacing():
    state = _state(elapsed_ms=10_000, human_wait_ms=2_000, pacing_ms=3_000)
    row = metrics.compute(state, None, None, "2026-11-12T00:00:00Z")
    assert row["human_wait_ms"] == 2_000 and row["machine_ms"] == 5_000


def test_the_report_row_carries_human_wait_and_pacing_as_their_own_fields():
    from test_evals import finished, task

    from zoro.evals.checks import AnswerMatches
    from zoro.evals.runner import Evidence, score

    state = finished("42")
    state.human_wait_ms, state.pacing_ms = 1_500.0, 6_000.0
    row = score(task([AnswerMatches("42")]), Evidence(state, []), total_ms=1)
    assert (row.human_wait_ms, row.pacing_ms) == (1_500.0, 6_000.0)
    dumped = row.model_dump(mode="json")
    assert dumped["human_wait_ms"] == 1_500.0 and dumped["pacing_ms"] == 6_000.0


async def test_the_report_task_reaches_the_model(tmp_path):
    """The runner has the product's input budget: without it the task with the most tools was
    refused before its first model call, which looked like a model failure."""
    from zoro.agent.runtime import RuntimeConfig
    from zoro.agent.state import AgentState
    from zoro.evals.workspace_g2 import REPORT_TASK
    from zoro.intelligence.generative.base import Generation
    from zoro.policy.approvals import PolicyEngine
    from zoro.tools.browser.tools import register_browser_tools
    from zoro.tools.registry import ToolRegistry
    from zoro.tools.workspace.capability import WorkspaceCapability
    from zoro.tools.workspace.tools import (
        WorkspaceAdmissionProvider,
        register_workspace_create,
        register_workspace_tools,
    )
    from zoro.tools.workspace.write_capability import WorkspaceWriteCapability

    calls = []

    class Model:
        async def generate(self, request):
            calls.append(request)
            return Generation(data={"kind": "fail", "reason": "enough"})

    registry = ToolRegistry()
    async with (
        await WorkspaceCapability.open(tmp_path) as reader,
        await WorkspaceWriteCapability.open(tmp_path) as writer,
    ):
        register_browser_tools(registry, None)
        register_workspace_tools(registry, reader)
        register_workspace_create(registry, writer)
        state = AgentState(goal=REPORT_TASK.goal)
        await profile.profile_runtime(
            Model(),
            profile.Trace(max_steps=12),
            registry,
            policy=PolicyEngine(),
            config=RuntimeConfig(max_iterations=12),
            wrap=WorkspaceAdmissionProvider,
        ).run(state)
    assert calls, state.failures
