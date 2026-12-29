"""The answer that comes with the last change: used only when Zoro confirmed the change (D178)."""

from test_runtime import RecordingModel

from zoro.agent import done
from zoro.agent.runtime import AgentRuntime, RuntimeConfig
from zoro.agent.state import AgentState, Status
from zoro.contracts import Model
from zoro.policy.approvals import ApprovalDecision
from zoro.policy.risk import ActionRisk
from zoro.tools.base import Tool, ToolError
from zoro.tools.registry import ToolRegistry


class Args(Model):
    path: str = "a"


class Result(Model):
    status: str = "applied"


def world(outcome="applied", risk=ActionRisk.LOCAL_WRITE):
    ran = []
    registry = ToolRegistry()

    async def handler(args):
        ran.append(args.path)
        if outcome == "error":
            raise ToolError("broken", "It did not work")
        return Result(status=outcome)

    for name in ("workspace.create", "workspace.edit", "browser.click"):
        registry.register(Tool(name, name, Args, Result, risk, handler))
    return registry, ran


async def run(registry, *actions, yes=True):
    async def approve(pending):
        assert "done" not in pending.call.arguments
        return ApprovalDecision(call_id=pending.call.id, approved=yes)

    model = RecordingModel(*actions)
    state = AgentState(goal="write a file")
    config = RuntimeConfig(max_iterations=6)
    await AgentRuntime(model, registry, config=config, approval=approve).run(state)
    return state, model


def step(name="workspace.create", **arguments):
    return {"name": name, "arguments": arguments}


SAID = "I wrote the file."
END = {"kind": "fail", "reason": "asked again"}


async def test_one_call_is_enough_when_the_change_worked():
    registry, ran = world()
    action = {"kind": "tool", "call": step(path="x", done=SAID)}
    state, model = await run(registry, action)
    assert state.status is Status.COMPLETED and state.final_result == SAID
    assert state.completion.verification == "evidence_bound"
    assert state.completion.evidence_call_ids == [state.tool_calls[0].call.id]
    assert ran == ["x"] and len(model.requests) == 1
    shown = {t["name"]: t["arguments"]["properties"] for t in model.requests[0].context["tools"]}
    assert "done" in shown["workspace.create"] and "done" not in shown["browser.click"]


async def test_it_is_dropped_when_the_change_did_not_wholly_work():
    for outcome in ("error", "partial"):
        registry, _ = world(outcome)
        action = {"kind": "tool", "call": step(done=SAID)}
        state, model = await run(registry, action, END)
        assert state.failures[-1].message == "asked again" and len(model.requests) == 2, outcome


async def test_a_no_is_never_told_as_done():
    registry, ran = world()
    state, _ = await run(registry, {"kind": "tool", "call": step(done=SAID)}, END, yes=False)
    assert ran == [] and state.status is Status.FAILED


async def test_in_a_plan_every_step_must_have_worked():
    registry, ran = world()
    plan = {"kind": "plan", "calls": [step(path="1"), step(path="2", done=SAID)]}
    state, model = await run(registry, plan)
    assert ran == ["1", "2"] and state.final_result == SAID and len(model.requests) == 1
    early = {"kind": "plan", "calls": [step(path="1", done=SAID), step(path="2")]}
    registry, ran = world()
    state, model = await run(registry, early, END)
    assert ran == ["1", "2"] and len(model.requests) == 2  # Only the last step's counts.


async def test_a_click_cannot_claim_to_be_done():
    registry, _ = world()
    action = {"kind": "tool", "call": step("browser.click", done=SAID)}
    state, model = await run(registry, action, END)
    assert state.final_result is None and len(model.requests) == 2


def test_other_arguments_are_untouched():
    assert done.split("workspace.create", {"path": "a"}) == ({"path": "a"}, None)
    assert done.split("workspace.create", {"done": 3}) == ({}, None)


def test_the_sources_that_the_answer_names_are_cited_too():
    """A report was right, and its answer named the pages it came from; only the file was cited."""
    page, other, file = "a" * 32, "b" * 32, "c" * 32
    made = done.finish(f"Saved. Source: `{page}`, {'d' * 32}", {}, [file], [page, other, file])
    assert made.evidence_call_ids == [page, file]
    assert done.finish("Saved.", {}, [file], [page]).evidence_call_ids == [file]
