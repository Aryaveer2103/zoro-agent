"""D6: the last iteration is a final turn with tools withdrawn.

Limit: with max_iterations=1 the only turn is the final turn, so a run can never use a tool.
"""

import pytest
from test_final_turn import FINAL_MESSAGE, FINAL_TURN, Script, build, call, flaky

from zoro.agent.state import AgentState, Status

LAST_MESSAGE = (
    "This is the last step of this run. No tools are available now. "
    "Choose finish with the answer and cite its evidence, or choose fail and state what is missing."
)
LAST_TURN = {"code": "iteration_limit", "message": LAST_MESSAGE}


def echo(text="a"):
    return call("echo", text=text)


def cited(request):
    ids = request.context["available_evidence_call_ids"]
    assert ids
    return {"kind": "finish", "result": "answer", "evidence_call_ids": ids}


async def test_fail_on_the_last_iteration_is_model_stopped_after_an_empty_catalog_request():
    model = Script(echo("a"), echo("b"), {"kind": "fail", "reason": "nothing found"})
    agent, _ = build(model, max_iterations=3)
    state = AgentState(goal="g")
    await agent.run(state)
    assert state.status == Status.FAILED
    assert (state.failures[-1].code, state.failures[-1].message) == (
        "model_stopped",
        "nothing found",
    )
    assert state.model_calls == 3 and len(state.tool_calls) == 2
    assert all("final_turn" not in c and c["tools"] for c in model.contexts[:2])
    assert model.contexts[2]["tools"] == []
    assert model.contexts[2]["final_turn"] == LAST_TURN


@pytest.mark.parametrize("tool", ["flaky", "echo"])
async def test_tool_call_on_the_last_iteration_is_not_prepared_executed_or_recorded(tool):
    step = flaky if tool == "flaky" else echo
    model = Script(step(), step(), step(), step())
    agent, ran = build(model, max_iterations=3)
    state = AgentState(goal="g")
    await agent.run(state)
    assert state.status == Status.FAILED
    assert state.failures[-1].code == "iteration_limit"
    assert state.model_calls == 3 and len(model.contexts) == 3
    assert len(state.tool_calls) == 2 and len(state.observations) == 2
    if tool == "flaky":
        assert len(ran) == 2


async def test_uncited_finish_on_the_last_iteration_completes_unverified():
    model = Script(echo(), echo(), {"kind": "finish", "result": "done"})
    agent, _ = build(model, max_iterations=3)
    state = AgentState(goal="g")
    await agent.run(state)
    assert state.status == Status.COMPLETED
    assert state.completion.verification == "unverified"
    assert state.completion.evidence_call_ids == []
    assert model.contexts[2]["final_turn"] == LAST_TURN


async def test_validly_cited_finish_on_the_last_iteration_completes_evidence_bound():
    model = Script(echo(), echo(), cited)
    agent, _ = build(model, max_iterations=3)
    state = AgentState(goal="g")
    await agent.run(state)
    assert state.status == Status.COMPLETED
    assert state.completion.verification == "evidence_bound"
    assert state.completion.evidence_call_ids == [t.call.id for t in state.tool_calls]


async def test_invalidly_cited_finish_on_the_last_iteration_fails_after_one_model_call():
    bad = {"kind": "finish", "result": "x", "evidence_call_ids": ["no-such-call"]}
    model = Script(echo(), echo(), bad, bad)
    agent, _ = build(model, max_iterations=3)
    state = AgentState(goal="g")
    await agent.run(state)
    assert state.status == Status.FAILED
    assert state.failures[-1].code == "unsupported_finish_evidence"
    assert state.model_calls == 3 and len(model.contexts) == 3


async def test_failure_limit_one_iteration_before_the_last_keeps_the_failure_limit_turn():
    model = Script(flaky(), flaky(), flaky(), {"kind": "finish", "result": "done"})
    agent, ran = build(model, max_iterations=4)
    state = AgentState(goal="g")
    await agent.run(state)
    assert len(ran) == 3
    assert [c.get("final_turn") for c in model.contexts] == [None, None, None, FINAL_TURN]
    assert model.contexts[3]["final_turn"]["message"] == FINAL_MESSAGE != LAST_MESSAGE
    assert model.contexts[3]["tools"] == []
    assert state.status == Status.FAILED
    assert state.failures[-1].code == "failure_limit"
    assert state.model_calls == 4


async def test_failure_limit_one_iteration_before_the_last_still_accepts_a_cited_finish():
    model = Script(echo(), flaky(), flaky(), flaky(), cited)
    agent, _ = build(model, max_iterations=5)
    state = AgentState(goal="g")
    await agent.run(state)
    assert model.contexts[4]["final_turn"] == FINAL_TURN
    assert state.status == Status.COMPLETED
    assert state.completion.verification == "evidence_bound"


async def test_one_iteration_run_is_a_single_final_turn_without_tools():
    model = Script({"kind": "finish", "result": "from the goal"})
    agent, _ = build(model, max_iterations=1)
    state = AgentState(goal="g")
    await agent.run(state)
    assert model.contexts[0]["tools"] == [] and model.contexts[0]["final_turn"] == LAST_TURN
    assert state.status == Status.COMPLETED
    assert state.completion.verification == "unverified"
    assert state.tool_calls == []


async def test_one_iteration_run_cannot_use_a_tool():
    model = Script(echo(), echo())
    agent, _ = build(model, max_iterations=1)
    state = AgentState(goal="g")
    await agent.run(state)
    assert state.status == Status.FAILED
    assert state.failures[-1].code == "iteration_limit"
    assert state.model_calls == 1 and state.tool_calls == [] and state.observations == []


async def test_run_five_shape_ends_with_a_model_stopped_fail_on_the_tenth_turn():
    # Run 5, failure.stuck_loading: fail, fail, success three times. The consecutive count
    # never reaches 3, so only the iteration limit can end the run, and it now gives a turn.
    steps = [s for n in range(3) for s in (flaky(), flaky(), echo(f"a{n}"))] + [
        {"kind": "fail", "reason": "page never loaded"}
    ]
    model = Script(*steps)
    agent, ran = build(model, max_iterations=10)
    state = AgentState(goal="g")
    await agent.run(state)
    assert state.status == Status.FAILED
    assert state.failures[-1].code == "model_stopped"
    assert state.failures[-1].message == "page never loaded"
    assert len(ran) == 6 and len(state.tool_calls) == 9 and state.model_calls == 10
    assert all("final_turn" not in c and c["tools"] for c in model.contexts[:9])
    assert model.contexts[9]["final_turn"]["code"] == "iteration_limit"
    assert model.contexts[9]["tools"] == []
