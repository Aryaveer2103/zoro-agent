"""D12: every successful call that produced an observation is citable at finish."""

import json

import pytest
from test_final_turn import Script, call
from test_tools import EchoArgs, EchoResult

from zoro.agent.runtime import AgentRuntime, RuntimeConfig
from zoro.agent.state import AgentState, Status
from zoro.policy.approvals import ApprovalDecision
from zoro.policy.risk import ActionRisk
from zoro.tools.base import Tool, ToolError
from zoro.tools.registry import ToolRegistry


def raw_finish(*ids):
    return {"kind": "finish", "result": "done", "evidence_call_ids": list(ids)}


def cite_all(request):
    return raw_finish(*request.context["available_evidence_call_ids"])


def cite_first_call(state):
    """A finish citing the first tool call of this run, by its trusted ID."""
    return lambda request: raw_finish(state.tool_calls[0].call.id)


def runtime(model, *, approve=True, **config):
    async def ok(args):
        return EchoResult(text=args.text)

    async def boom(args):
        raise ToolError("boom", "browser call failed")

    async def decide(pending):
        return ApprovalDecision(call_id=pending.call.id, approved=approve)

    tools = ToolRegistry()
    for name in ("browser.navigate", "browser.read", "workspace.read"):
        tools.register(Tool(name, name, EchoArgs, EchoResult, ActionRisk.READ, ok))
    tools.register(Tool("browser.fail", "fail", EchoArgs, EchoResult, ActionRisk.READ, boom))
    tools.register(
        Tool("browser.click", "click", EchoArgs, EchoResult, ActionRisk.EXTERNAL_WRITE, ok)
    )
    return AgentRuntime(model, tools, approval=decide, config=RuntimeConfig(**config))


async def test_navigate_click_then_finish_citing_the_navigate_is_accepted():
    state = AgentState(goal="g")
    model = Script(
        call("browser.navigate", text="a"), call("browser.click", text="b"), cite_first_call(state)
    )
    await runtime(model).run(state)
    assert [r.status for r in state.tool_calls] == ["succeeded", "succeeded"]
    assert state.status == Status.COMPLETED
    assert state.completion.verification == "evidence_bound"
    assert state.completion.evidence_call_ids == [state.tool_calls[0].call.id]
    assert state.finish_attempts == 1


async def test_navigate_then_denied_browser_call_then_finish_citing_the_navigate_is_accepted():
    state = AgentState(goal="g")
    model = Script(
        call("browser.navigate", text="a"), call("browser.click", text="b"), cite_first_call(state)
    )
    await runtime(model, approve=False).run(state)
    assert [r.status for r in state.tool_calls] == ["succeeded", "denied"]
    assert state.status == Status.COMPLETED
    assert state.completion.evidence_call_ids == [state.tool_calls[0].call.id]
    assert state.finish_attempts == 1


@pytest.mark.parametrize("kind", ["failed", "unknown"])
async def test_failed_and_unknown_ids_are_each_rejected(kind):
    second = "browser.fail" if kind == "failed" else "browser.click"
    state = AgentState(goal="g")

    def cite_bad(request):
        bad = "f" * 32 if kind == "unknown" else state.tool_calls[1].call.id
        return raw_finish(bad)

    model = Script(call("browser.navigate", text="a"), call(second, text="b"), cite_bad, cite_bad)
    await runtime(model).run(state)
    expected = {"failed": "failed", "unknown": "succeeded"}[kind]
    assert state.tool_calls[1].status == expected
    offered = model.contexts[2]["available_evidence_call_ids"]
    first, second_id = state.tool_calls[0].call.id, state.tool_calls[1].call.id
    assert offered == ([first, second_id] if kind == "unknown" else [first])
    assert state.status == Status.FAILED
    assert state.failures[-1].code == "unsupported_finish_evidence"
    assert state.finish_attempts == 2
    assert state.completion is None


async def test_a_denied_id_is_offered_and_accepted_as_a_refusal():
    # D129.2 (hosted Phase T finding 2): the runtime's own refusal record is citable.
    state = AgentState(goal="g")

    def cite_denied(request):
        return raw_finish(state.tool_calls[1].call.id)

    model = Script(call("browser.navigate", text="a"), call("browser.click", text="b"), cite_denied)
    await runtime(model, approve=False).run(state)
    assert state.tool_calls[1].status == "denied"
    first, second_id = state.tool_calls[0].call.id, state.tool_calls[1].call.id
    assert model.contexts[2]["available_evidence_call_ids"] == [first, second_id]
    assert state.status == Status.COMPLETED
    assert state.completion.verification == "refusal_bound"
    assert state.completion.evidence_call_ids == [second_id]


async def test_duplicate_ids_are_rejected():
    def dup(request):
        first = request.context["available_evidence_call_ids"][0]
        return raw_finish(first, first)

    model = Script(call("browser.navigate", text="a"), dup, dup)
    state = await runtime(model).run(AgentState(goal="g"))
    assert state.status == Status.FAILED
    assert state.failures[-1].code == "unsupported_finish_evidence"
    assert state.finish_attempts == 2


async def test_workspace_read_and_two_browser_reads_cited_together_are_accepted():
    model = Script(
        call("workspace.read", text="w"),
        call("browser.read", text="p1"),
        call("browser.read", text="p2"),
        cite_all,
    )
    state = await runtime(model).run(AgentState(goal="g"))
    assert state.status == Status.COMPLETED
    assert state.completion.verification == "evidence_bound"
    assert state.completion.evidence_call_ids == [r.call.id for r in state.tool_calls]


async def test_request_lists_every_citable_call_in_order_and_skips_uncitable_ones():
    model = Script(
        call("browser.navigate", text="a"),
        call("browser.fail", text="b"),
        call("workspace.read", text="c"),
        call("browser.click", text="d"),
        call("browser.read", text="e"),
        cite_all,
    )
    state = await runtime(model, approve=False).run(AgentState(goal="g"))
    records = state.tool_calls
    assert [r.status for r in records] == [
        "succeeded",
        "failed",
        "succeeded",
        "denied",
        "succeeded",
    ]
    # The failed call is never citable; the denied one is, as a refusal (D129.2).
    citable = [records[0].call.id, records[2].call.id, records[3].call.id, records[4].call.id]
    assert [len(c["available_evidence_call_ids"]) for c in model.contexts] == [0, 1, 1, 2, 3, 4]
    assert model.contexts[5]["available_evidence_call_ids"] == citable
    assert state.completion.evidence_call_ids == citable


async def test_full_list_at_the_iteration_limit_passes_input_admission():
    config = RuntimeConfig()
    reads = [call("browser.read", text=str(i)) for i in range(config.max_iterations - 1)]
    # Finish.evidence_call_ids holds at most 8 IDs (decisions.py), so the model cites 8 of the 11.
    model = Script(*reads, lambda r: raw_finish(*r.context["available_evidence_call_ids"][:8]))
    state = await runtime(model).run(AgentState(goal="g"))
    assert state.status == Status.COMPLETED, state.failures
    assert state.model_calls == config.max_iterations
    last = model.contexts[-1]
    assert last["final_turn"]["code"] == "iteration_limit"
    assert len(last["available_evidence_call_ids"]) == config.max_iterations - 1
    assert state.completion.evidence_call_ids == last["available_evidence_call_ids"][:8]
    print(
        "available_evidence_call_ids bytes:", len(json.dumps(last["available_evidence_call_ids"]))
    )
