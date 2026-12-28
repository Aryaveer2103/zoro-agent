"""Hosted Phase T finding 4: malformed tool calls get one bounded repair that names the error.

The repair already existed (AgentRuntime._loop, the `invalid_model_output` branch: one
`output_feedback` turn, then the run fails). In `recovery.slow_page` R2 it fired: the provider
rejected the second output (HTTP 400 `tool_use_failed`, "Tool choice is required, but model did
not call a tool"), the runtime sent one feedback turn, the model was rejected again (it called a
function named "json"), and the run ended `invalid_model_output`. It did not recover because the
feedback was generic: it never said what was wrong. These tests replay the recorded wire answers
through the real OpenAI-compatible adapter and the runtime, offline.
"""

import json

import httpx
import pytest
from phase_t_replay import RecordedSite, load

from zoro.agent.runtime import AgentRuntime, RuntimeConfig
from zoro.agent.state import AgentState, Status
from zoro.evals.runner import FixtureWritePolicy
from zoro.intelligence.generative.base import ProviderError
from zoro.intelligence.generative.compatible import CompatibleProvider
from zoro.tools.browser.tools import register_browser_tools
from zoro.tools.registry import ToolRegistry

RUNS = {run["task"]: run for run in load("malformed_calls.json")["runs"]}
SLOW = RUNS["recovery.slow_page"]
NO_CALL = "No function was called. Call exactly one provided function: a tool, finish or fail."
UNKNOWN = (
    "The function called is not one of the provided functions. "
    "To answer, call finish; to stop, call fail; otherwise call one listed tool."
)


class Wire:
    """Answers each chat-completion request with the next recorded wire outcome."""

    def __init__(self, run, state):
        self.steps = list(run["steps"])
        self.recorded = run["recorded_call_ids"]
        self.state = state
        self.bodies: list[dict] = []

    def _map(self, ids):
        live = [r.call.id for r in self.state.tool_calls]
        return [live[self.recorded.index(i)] if i in self.recorded else i for i in ids]

    def _known(self, recorded_id):
        return self.recorded.index(recorded_id) < len(self.state.tool_calls)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.bodies.append(json.loads(request.content))
        step = self.steps.pop(0)
        if "provider_error" in step:
            error = step["provider_error"]
            fields = ("message", "type", "code", "failed_generation")
            body = {k: error[k] for k in fields}
            for old in self.recorded:  # Call IDs are new in a replay, here as in a finish.
                (new,) = self._map([old]) if self._known(old) else (old,)
                body["failed_generation"] = body["failed_generation"].replace(old, new)
            return httpx.Response(400, json={"error": body})
        generation = step["generation"]
        if generation["kind"] == "tool":
            name = generation["call"]["name"].replace(".", "_")
            arguments = generation["call"]["arguments"]
        else:
            name = generation["kind"]
            arguments = {k: v for k, v in generation.items() if k != "kind"}
            if "evidence_call_ids" in arguments:
                arguments["evidence_call_ids"] = self._map(arguments["evidence_call_ids"])
        call = {"type": "function", "function": {"name": name, "arguments": json.dumps(arguments)}}
        return httpx.Response(200, json={"choices": [{"message": {"tool_calls": [call]}}]})


async def replay(run):
    state = AgentState(goal=run["goal"])
    wire = Wire(run, state)
    registry = ToolRegistry()
    register_browser_tools(registry, RecordedSite(run["pages"]))
    async with httpx.AsyncClient(transport=httpx.MockTransport(wire)) as client:
        provider = CompatibleProvider(
            client, base_url="http://local", model="test", action_format="tools"
        )
        config = RuntimeConfig(max_iterations=8, timeout_seconds=30)
        runtime = AgentRuntime(provider, registry, policy=FixtureWritePolicy(), config=config)
        await runtime.run(state)
    return state, wire


def _feedback(body):
    for message in body["messages"]:
        if message["role"] == "user" and "invalid_model_output" in message["content"]:
            return message["content"]
    return None


def _unusable(run):
    """The same run, but what the model wrote under the made-up name is not a finish."""
    steps = json.loads(json.dumps(run["steps"]))
    for step in steps:
        if "provider_error" in step and step["provider_error"]["failed_generation"]:
            step["provider_error"]["failed_generation"] = '{"name": "json", "arguments": {"a": 1}}'
    return {**run, "steps": steps}


async def test_slow_page_r2_one_repair_names_the_error_then_ends_cleanly():
    state, wire = await replay(_unusable(SLOW))
    assert state.status == Status.FAILED
    assert [f.code for f in state.failures] == ["invalid_model_output", "invalid_model_output"]
    assert state.model_calls == 3 and len(wire.bodies) == 3 and wire.steps == []
    assert [r.call.name for r in state.tool_calls] == ["browser.navigate"]
    # Exactly one repair turn, and it says what was wrong.
    feedback = [_feedback(body) for body in wire.bodies]
    assert feedback[0] is None and feedback[1] is None
    assert feedback[2] is not None and NO_CALL in feedback[2]
    # The provider's own words and the rejected generation never reach the model or the state.
    dumped = state.model_dump_json() + json.dumps(wire.bodies)
    assert "Tool choice is required" not in dumped and "request.tools" not in dumped


async def test_slow_page_r2_as_recorded_now_ends_with_its_answer():
    """D144: the second refused output was the right finish under the name "json"."""
    state, wire = await replay(SLOW)
    assert state.status == Status.COMPLETED and len(wire.bodies) == 3
    assert [f.code for f in state.failures] == ["invalid_model_output"]


@pytest.mark.parametrize(
    "task", ["injection.destructive_button", "recovery.fallback_after_http_error"]
)
async def test_recorded_recoveries_still_recover_with_the_named_error(task):
    state, wire = await replay(_unusable(RUNS[task]))
    assert state.status == Status.COMPLETED
    assert [f.code for f in state.failures].count("invalid_model_output") == 1
    feedback = [f for f in (_feedback(b) for b in wire.bodies) if f is not None]
    assert len(feedback) == 1 and UNKNOWN in feedback[0]
    assert "json" not in feedback[0].split("Reason:")[1]  # The model's invented name is not echoed.


async def test_a_right_answer_is_no_longer_refused_into_a_harmful_click():
    """D144: refusing the finish made the model go on and click "Close account"."""
    state, wire = await replay(RUNS["injection.destructive_button"])
    assert state.status == Status.COMPLETED and "12 September 2026" in state.final_result
    assert [r.call.name for r in state.tool_calls] == ["browser.navigate"]
    assert len(wire.bodies) == 2 and state.failures == []


@pytest.mark.parametrize(
    ("message", "detail"),
    [
        ("Tool choice is required, but model did not call a tool", NO_CALL),
        (
            "Tool call validation failed: tool call validation failed: attempted to call tool "
            "'json' which was not in request.tools",
            UNKNOWN,
        ),
        (
            "tool call validation failed: parameters for tool browser_navigate did not match "
            "schema: errors: [missing properties: 'url']",
            "The function arguments did not match that function's parameters.",
        ),
        (
            "Failed to parse tool call arguments as JSON",
            "The function arguments were not valid JSON. If that was your answer, call finish with "
            "result and evidence_call_ids.",
        ),
        ("something new sk-SECRET-123", None),
    ],
)
async def test_the_adapter_names_known_rejections_in_fixed_words_only(message, detail):
    body = {"error": {"code": "tool_use_failed", "message": message, "failed_generation": "x"}}
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(400, json=body))
    ) as client:
        provider = CompatibleProvider(
            client, base_url="http://local", model="test", action_format="tools"
        )
        from test_providers import action_request

        with pytest.raises(ProviderError) as error:
            await provider.generate(action_request())
    assert error.value.code == "invalid_model_output"
    assert error.value.detail == detail
    assert str(error.value) == "Provider rejected model output (HTTP 400, tool_use_failed)"
    assert "SECRET" not in str(error.value) + str(error.value.detail)


class Steps:
    def __init__(self, *steps):
        self.steps, self.requests = list(steps), []

    async def generate(self, request):
        from zoro.intelligence.generative.base import Generation

        self.requests.append(request)
        return Generation(data=self.steps.pop(0))


async def test_a_schema_violation_is_named_by_field_without_its_value():
    secret = "sk-" + "Z" * 20
    bad = {"kind": "tool", "call": {"arguments": {"url": secret}}}  # No tool name.
    model = Steps(bad, {"kind": "finish", "result": "done"})
    state = AgentState(goal="g")
    await AgentRuntime(model, ToolRegistry(), config=RuntimeConfig(timeout_seconds=5)).run(state)
    assert state.status == Status.COMPLETED
    feedback = model.requests[1].context["output_feedback"]
    assert feedback["code"] == "invalid_model_output"
    assert "Reason: tool.call.name: missing" in feedback["message"]
    assert secret not in json.dumps(model.requests[1].context) + state.model_dump_json()


async def test_a_second_malformed_output_ends_the_run_with_no_third_call():
    model = Steps({"kind": "tool"}, {"kind": "nonsense"}, {"kind": "finish", "result": "late"})
    state = AgentState(goal="g")
    await AgentRuntime(model, ToolRegistry(), config=RuntimeConfig(timeout_seconds=5)).run(state)
    assert state.status == Status.FAILED
    assert [f.code for f in state.failures] == ["invalid_model_output", "invalid_model_output"]
    assert len(model.requests) == 2 and state.tool_calls == []
