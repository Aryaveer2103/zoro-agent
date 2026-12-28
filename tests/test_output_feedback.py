"""D7: one visible feedback turn per run; rejected actions never execute."""

import json

import httpx
import pytest
from test_final_turn import FINAL_TURN, build, call, flaky, ordinary_request, tools_provider
from test_iteration_limit_turn import LAST_TURN

from zoro.agent.state import AgentState, Status
from zoro.evals import profile
from zoro.intelligence.generative.base import Generation, ProviderError
from zoro.intelligence.generative.compatible import CompatibleProvider

OUTPUT_FEEDBACK = {
    "code": "invalid_model_output",
    "message": (
        "Your previous output was rejected and discarded. It was not exactly one valid action. "
        "Choose exactly one action now: one provided tool, finish, or fail."
    ),
}
DONE = {"kind": "finish", "result": "done"}
STOP = {"kind": "fail", "reason": "cannot proceed"}


class Script:
    def __init__(self, *steps):
        self.steps = iter(steps)
        self.requests = []

    async def generate(self, request):
        self.requests.append(request)
        step = next(self.steps)
        if isinstance(step, Exception):
            raise step
        return Generation(data=step)


@pytest.fixture(params=["provider", "schema"])
def rejected(request):
    if request.param == "provider":
        return ProviderError(
            "invalid_model_output", "Provider rejected the model output (HTTP 400)"
        )
    return {"kind": "invented", "private-output": "must never reach context"}


def expected_feedback(rejected):
    """D129.4: a schema violation is named by field path and error type, never by value."""
    if isinstance(rejected, Exception):
        return OUTPUT_FEEDBACK
    message = OUTPUT_FEEDBACK["message"] + " Reason: action: union_tag_invalid"
    return {**OUTPUT_FEEDBACK, "message": message}


def rejection_message(rejected):
    return (
        str(rejected)
        if isinstance(rejected, Exception)
        else "Model output violated the action schema"
    )


async def test_one_rejection_then_tool_then_finish_completes_with_one_feedback_turn(rejected):
    model = Script(rejected, call("echo", text="hello"), DONE)
    agent, _ = build(model)
    state = await agent.run(AgentState(goal="g"))
    assert state.status == Status.COMPLETED
    assert [(f.code, f.message) for f in state.failures] == [
        ("invalid_model_output", rejection_message(rejected))
    ]
    assert state.model_calls == state.iteration == len(model.requests) == 3
    assert len(state.tool_calls) == len(state.observations) == 1
    assert state.tool_calls[0].status == "succeeded"
    first, second, third = [r.context for r in model.requests]
    assert "output_feedback" not in first and "output_feedback" not in third
    assert second["output_feedback"] == expected_feedback(rejected)
    assert all("private-output" not in r.model_dump_json() for r in model.requests)
    assert rejection_message(rejected) not in json.dumps(second)


async def test_a_second_rejection_in_a_row_ends_the_run_without_another_call(rejected):
    # D132: a valid action in between makes one more repair available (test_plan_steps).
    model = Script(call("echo", text="hello"), rejected, rejected, DONE)
    agent, _ = build(model)
    state = await agent.run(AgentState(goal="g"))
    assert state.status == Status.FAILED
    assert [f.code for f in state.failures] == ["invalid_model_output"] * 2
    assert state.failures[-1].message == rejection_message(rejected)
    assert state.model_calls == len(model.requests) == 3
    assert len(state.tool_calls) == len(state.observations) == 1
    assert "output_feedback" not in model.requests[1].context
    assert "output_feedback" in model.requests[2].context


@pytest.mark.parametrize("limit", ["failure", "iteration"])
async def test_rejection_on_a_final_turn_ends_without_feedback_or_an_extra_call(rejected, limit):
    steps = [flaky() for _ in range(3)] if limit == "failure" else [call("echo", text="x")]
    model = Script(*steps, rejected, DONE)
    config = {} if limit == "failure" else {"max_iterations": 2}
    agent, _ = build(model, **config)
    state = await agent.run(AgentState(goal="g"))
    assert state.status == Status.FAILED
    assert state.failures[-1].code == "invalid_model_output"
    assert state.failures[-1].message == rejection_message(rejected)
    assert state.model_calls == len(model.requests) == len(steps) + 1
    assert len(state.tool_calls) == len(steps)
    assert model.requests[-1].context["final_turn"] == (
        FINAL_TURN if limit == "failure" else LAST_TURN
    )
    assert all("output_feedback" not in r.context for r in model.requests)


async def test_rejection_before_last_iteration_combines_feedback_and_iteration_final_turn(rejected):
    model = Script(rejected, STOP, DONE)
    agent, _ = build(model, max_iterations=2)
    state = await agent.run(AgentState(goal="g"))
    assert state.status == Status.FAILED
    assert [f.code for f in state.failures] == ["invalid_model_output", "model_stopped"]
    assert state.model_calls == len(model.requests) == 2
    assert model.requests[1].context["output_feedback"] == expected_feedback(rejected)
    assert model.requests[1].context["final_turn"] == LAST_TURN
    assert model.requests[1].context["tools"] == []


@pytest.mark.parametrize("prior_failures", [1, 2])
async def test_rejection_neither_increments_nor_resets_consecutive_tool_failures(
    rejected, prior_failures
):
    model = Script(*[flaky() for _ in range(prior_failures)], rejected, flaky(), STOP)
    agent, ran = build(model, max_failures=3)
    state = await agent.run(AgentState(goal="g"))
    assert state.failures[-1].code == "model_stopped"
    assert state.model_calls == len(model.requests) == prior_failures + 3
    assert len(ran) == prior_failures + 1
    after_rejection, last = model.requests[-2:]
    assert after_rejection.context["output_feedback"] == expected_feedback(rejected)
    assert "final_turn" not in after_rejection.context
    assert "output_feedback" not in last.context
    if prior_failures == 2:
        assert last.context["final_turn"] == FINAL_TURN and last.context["tools"] == []
    else:
        assert "final_turn" not in last.context and last.context["tools"]


@pytest.mark.parametrize(
    "code",
    [
        "provider_timeout",
        "provider_http_error",
        "provider_unavailable",
        "provider_bad_response",
        "provider_context_rejected",
        "provider_rate_limited",
    ],
)
async def test_other_provider_errors_end_immediately_without_feedback(code):
    model = Script(ProviderError(code, "fixed safe message"), DONE)
    agent, _ = build(model)
    state = await agent.run(AgentState(goal="g"))
    assert state.status == Status.FAILED
    assert [(f.code, f.message) for f in state.failures] == [(code, "fixed safe message")]
    assert state.model_calls == len(model.requests) == 1
    assert "output_feedback" not in model.requests[0].context


def test_ordinary_request_omits_feedback_and_preserves_serialized_bytes():
    plain = ordinary_request()
    assert "output_feedback" not in plain.context
    assert ordinary_request(output_feedback=None).model_dump_json() == plain.model_dump_json()
    assert ordinary_request(output_feedback=OUTPUT_FEEDBACK).context["output_feedback"] == (
        OUTPUT_FEEDBACK
    )


async def test_tools_mode_passes_feedback_to_the_user_message_unchanged():
    seen = []
    # This helper's echo catalog is only a name; the final-turn empty catalog is valid wire input.
    request = ordinary_request(output_feedback=OUTPUT_FEEDBACK, final_turn=LAST_TURN)
    request.context["tools"] = []
    before = request.model_dump_json()
    client, provider = tools_provider(seen)
    async with client:
        await provider.generate(request)
    user = json.loads(seen[0]["messages"][1]["content"])
    assert user["output_feedback"] == OUTPUT_FEEDBACK
    assert user["final_turn"] == LAST_TURN
    assert request.model_dump_json() == before


async def test_real_tools_rejection_discards_private_body_and_gets_one_feedback_turn():
    seen = []

    def respond(wire):
        seen.append(json.loads(wire.content))
        if len(seen) == 1:
            return httpx.Response(
                400,
                json={
                    "error": {
                        "code": "tool_use_failed",
                        "message": "private-provider-text",
                        "failed_generation": "private-model-output",
                    }
                },
            )
        name, arguments = (
            ("echo", {"text": "hello"}) if len(seen) == 2 else ("finish", {"result": "done"})
        )
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "tool_calls": [
                                {"function": {"name": name, "arguments": json.dumps(arguments)}}
                            ]
                        }
                    }
                ]
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        agent, _ = build(
            CompatibleProvider(client, base_url="http://local", model="test", action_format="tools")
        )
        state = await agent.run(AgentState(goal="g"))
    assert state.status == Status.COMPLETED
    assert state.model_calls == len(seen) == 3
    contexts = [json.loads(p["messages"][1]["content"]) for p in seen]
    assert contexts[1]["output_feedback"] == OUTPUT_FEEDBACK
    assert "output_feedback" not in contexts[0] and "output_feedback" not in contexts[2]
    assert "private-provider-text" not in json.dumps(contexts)
    assert "private-model-output" not in json.dumps(contexts)


async def test_profiler_counts_feedback_attempt_within_iteration_cap_without_raw_context():
    trace = profile.Trace(max_steps=3)
    model = Script(
        ProviderError("invalid_model_output", "fixed rejection"), call("echo", text="hello"), DONE
    )
    agent, _ = build(profile.MeasuredProvider(model, trace), max_iterations=3)
    trace.begin_runtime()
    state = await agent.run(AgentState(goal="g"))
    trace.end_runtime()
    result = trace.export(state, total_ms=trace.runtime_ms)
    assert state.status == Status.COMPLETED
    assert result["model_calls"] == state.model_calls == len(result["steps"]) == 3
    assert [s["model_status"] for s in result["steps"]] == ["failed", "succeeded", "succeeded"]
    assert result["input_tokens"] is result["output_tokens"] is result["cost_usd"] is None
    assert all(
        s["context_bytes"] == profile.serialized_bytes(r.context)
        for s, r in zip(result["steps"], model.requests, strict=True)
    )
