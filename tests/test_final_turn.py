"""D5: one final model turn, with tools withdrawn, when the consecutive-failure limit is hit."""

import itertools
import json

import httpx
import pytest
from test_tools import EchoArgs, EchoResult, echo_tool

from zoro.agent.context import build_request
from zoro.agent.decisions import NextAction
from zoro.agent.runtime import AgentRuntime, RuntimeConfig
from zoro.agent.state import AgentState, Status
from zoro.intelligence.generative.base import Generation
from zoro.intelligence.generative.compatible import CompatibleProvider
from zoro.policy.risk import ActionRisk
from zoro.tools.base import Tool, ToolError
from zoro.tools.registry import ToolRegistry

FINAL_MESSAGE = (
    "Several tool calls in a row failed. No tools are available now. "
    "Choose fail and state what blocked the goal. Choose finish only if an earlier "
    "successful result already satisfies the goal, and cite it."
)
FINAL_TURN = {"code": "failure_limit", "message": FINAL_MESSAGE}


class Script:
    """Scripted model that keeps a snapshot of every request it receives."""

    def __init__(self, *steps):
        self.steps = list(steps)
        self.contexts = []

    async def generate(self, request):
        self.contexts.append(json.loads(json.dumps(request.context)))
        step = self.steps[len(self.contexts) - 1]
        return Generation(data=step(request) if callable(step) else step)


def call(name, **arguments):
    return {"kind": "tool", "call": {"name": name, "arguments": arguments}}


def build(model, **config):
    ran = []

    async def explode(args):
        ran.append(args.text)
        raise ToolError("boom", "flaky tool failed")

    registry = ToolRegistry()
    registry.register(echo_tool())
    registry.register(Tool("flaky", "Always fails", EchoArgs, EchoResult, ActionRisk.READ, explode))
    return AgentRuntime(model, registry, config=RuntimeConfig(**config)), ran


_FRESH = itertools.count()


def flaky():
    # A new argument each time: an identical failing call is stopped earlier (D132).
    return call("flaky", text=f"x{next(_FRESH)}")


async def test_fail_on_the_final_turn_is_model_stopped_with_the_models_reason():
    model = Script(flaky(), flaky(), flaky(), {"kind": "fail", "reason": "site is down"})
    agent, ran = build(model)
    state = AgentState(goal="g")
    await agent.run(state)
    assert state.status == Status.FAILED
    assert (state.failures[-1].code, state.failures[-1].message) == (
        "model_stopped",
        "site is down",
    )
    assert state.model_calls == 4 and len(ran) == 3
    assert [("final_turn" in c) for c in model.contexts] == [False, False, False, True]
    assert model.contexts[3]["tools"] == []
    assert model.contexts[3]["final_turn"] == FINAL_TURN
    assert all(c["tools"] for c in model.contexts[:3])


async def test_tool_call_on_the_final_turn_is_not_prepared_or_executed():
    model = Script(flaky(), flaky(), flaky(), flaky())
    agent, ran = build(model)
    state = AgentState(goal="g")
    await agent.run(state)
    assert state.status == Status.FAILED
    assert state.failures[-1].code == "failure_limit"
    assert state.model_calls == 4
    assert len(ran) == 3
    assert len(state.tool_calls) == 3 and len(state.observations) == 3


async def test_final_turn_finish_citing_a_valid_earlier_call_completes_evidence_bound():
    def finish(request):
        ids = request.context["available_evidence_call_ids"]
        assert len(ids) == 1
        return {"kind": "finish", "result": "hello", "evidence_call_ids": ids}

    model = Script(call("echo", text="hello"), flaky(), flaky(), flaky(), finish)
    agent, _ = build(model)
    state = AgentState(goal="g")
    await agent.run(state)
    assert state.status == Status.COMPLETED
    assert state.completion.verification == "evidence_bound"
    assert state.completion.evidence_call_ids == [state.tool_calls[0].call.id]
    assert state.model_calls == 5
    assert "final_turn" in model.contexts[4] and "final_turn" not in model.contexts[3]


@pytest.mark.parametrize("evidence", [[], ["no-such-call"]], ids=["uncited", "invalid"])
async def test_final_turn_finish_without_valid_citation_fails_with_one_attempt(evidence):
    finish = {"kind": "finish", "result": "done", "evidence_call_ids": evidence}
    model = Script(call("echo", text="hello"), flaky(), flaky(), flaky(), finish, finish)
    agent, _ = build(model)
    state = AgentState(goal="g")
    await agent.run(state)
    assert state.status == Status.FAILED
    assert state.failures[-1].code == "failure_limit"
    assert state.model_calls == 5
    assert len(model.contexts) == 5


async def test_earlier_rejected_finish_does_not_change_the_final_turn_outcome():
    bad = {"kind": "finish", "result": "x", "evidence_call_ids": ["no-such-call"]}
    model = Script(bad, flaky(), flaky(), flaky(), bad)
    agent, _ = build(model)
    state = AgentState(goal="g")
    await agent.run(state)
    assert state.status == Status.FAILED
    assert state.failures[-1].code == "failure_limit"
    assert state.model_calls == 5


async def test_third_failing_call_on_the_last_iteration_is_not_run_because_that_turn_has_no_tools():
    # D6: the last iteration is itself a final turn, so the failure limit cannot be reached on it.
    model = Script(flaky(), flaky(), flaky())
    agent, ran = build(model, max_iterations=3)
    state = AgentState(goal="g")
    await agent.run(state)
    assert state.status == Status.FAILED
    assert state.failures[-1].code == "iteration_limit"
    assert state.model_calls == 3 and len(ran) == 2 and len(state.tool_calls) == 2
    assert [c.get("final_turn", {}).get("code") for c in model.contexts] == [
        None,
        None,
        "iteration_limit",
    ]


async def test_a_success_between_failures_resets_the_count():
    done = {"kind": "finish", "result": "ok"}
    model = Script(flaky(), flaky(), call("echo", text="a"), flaky(), flaky(), done)
    agent, _ = build(model)
    state = AgentState(goal="g")
    await agent.run(state)
    assert state.status == Status.COMPLETED
    assert state.model_calls == 6
    assert all("final_turn" not in c for c in model.contexts)
    assert all(c["tools"] for c in model.contexts)


def tools_provider(seen):
    def respond(wire):
        seen.append(json.loads(wire.content))
        message = {
            "tool_calls": [
                {
                    "type": "function",
                    "function": {"name": "fail", "arguments": '{"reason": "r"}'},
                }
            ]
        }
        return httpx.Response(200, json={"choices": [{"message": message}]})

    client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    return client, CompatibleProvider(
        client, base_url="http://local", model="test", action_format="tools"
    )


async def test_tools_mode_with_an_empty_catalog_offers_exactly_finish_and_fail():
    seen = []
    request = build_request(
        AgentState(goal="g"),
        instructions="i",
        tools=[],
        iteration=4,
        max_iterations=12,
        available_evidence_call_ids=[],
        finish_feedback=None,
        max_input_bytes=24000,
        final_turn=FINAL_TURN,
    )
    client, provider = tools_provider(seen)
    async with client:
        generation = await provider.generate(request)
    assert generation.data == {"kind": "fail", "reason": "r"}
    payload = seen[0]
    assert [t["function"]["name"] for t in payload["tools"]] == ["finish", "fail"]
    assert payload["tool_choice"] == "required"
    user = json.loads(payload["messages"][1]["content"])
    assert user["final_turn"] == FINAL_TURN and "tools" not in user


def ordinary_request(**extra):
    return build_request(
        AgentState(goal="g"),
        instructions="i",
        tools=[{"name": "echo"}],
        iteration=1,
        max_iterations=12,
        available_evidence_call_ids=[],
        finish_feedback=None,
        max_input_bytes=24000,
        **extra,
    )


def test_an_ordinary_request_has_no_final_turn_key():
    plain = ordinary_request()
    assert "final_turn" not in plain.context
    assert ordinary_request(final_turn=None).model_dump_json() == plain.model_dump_json()
    assert ordinary_request(final_turn=FINAL_TURN).context["final_turn"] == FINAL_TURN
    assert plain.output_schema == NextAction.json_schema()
