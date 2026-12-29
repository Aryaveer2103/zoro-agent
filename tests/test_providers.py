import json

import httpx
import pytest

from zoro.intelligence.generative.base import GenerationRequest
from zoro.intelligence.generative.compatible import CompatibleProvider, ProviderError

TOOLS_INSTRUCTIONS = (
    "\n\nActions are function calls in this session. "
    "Call one provided function and write no action as text. "
    "When the next steps are already certain from what you can see now (for example filling "
    "several fields of one form), send them together: several calls at once, or one plan call. "
    "They run in order and stop at the first surprise. "
    "Never combine finish or fail with other calls. "
    "When a file change ends the task, give the final answer in its done argument, always, "
    "worded as already done. "
    "Never call again for something that a result already shows: finish. "
    "Call finish to end with the answer and its evidence call IDs. "
    "Call fail to end when the goal cannot be completed."
)


def action_request(names=("browser.navigate",)):
    from zoro.agent.decisions import NextAction

    return GenerationRequest(
        instructions="fixed instructions",
        context={
            "goal": "test",
            "tools": [
                {
                    "name": name,
                    "description": "Navigate",
                    "risk": "read",
                    "arguments": {
                        "type": "object",
                        "properties": {"url": {"type": "string"}},
                        "required": ["url"],
                        "additionalProperties": False,
                    },
                }
                for name in names
            ],
            "iteration": 1,
            "observations": [{"text": "untrusted"}],
        },
        output_schema=NextAction.json_schema(),
    )


@pytest.mark.parametrize("explicit", [False, True])
async def test_action_format_default_preserves_exact_json_request_bytes(explicit):
    request = action_request()
    legacy = {
        "model": "test",
        "messages": [
            {
                "role": "system",
                "content": request.instructions
                + "\nReturn one JSON action matching the output schema."
                + "\noutput_schema: "
                + json.dumps(request.output_schema),
            },
            {"role": "user", "content": json.dumps(request.context)},
        ],
        "response_format": {"type": "json_object"},
        "reasoning_effort": "low",
    }

    def respond(wire):
        assert wire.content == httpx.Request("POST", "http://local", json=legacy).content
        assert wire.headers["authorization"] == "Bearer test-only"
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        options = {"action_format": "json_object"} if explicit else {}
        await CompatibleProvider(
            client,
            base_url="http://local",
            model="test",
            api_key="test-only",
            reasoning_effort="low",
            **options,
        ).generate(request)


@pytest.mark.parametrize(
    "name, arguments, expected",
    [
        (
            "browser_navigate",
            {"url": "https://example.invalid"},
            {
                "kind": "tool",
                "call": {
                    "name": "browser.navigate",
                    "arguments": {"url": "https://example.invalid"},
                },
            },
        ),
        (
            "finish",
            {"result": "done", "evidence_call_ids": ["evidence"]},
            {"kind": "finish", "result": "done", "evidence_call_ids": ["evidence"]},
        ),
        ("fail", {"reason": "cannot proceed"}, {"kind": "fail", "reason": "cannot proceed"}),
    ],
)
async def test_tools_wire_contract_and_action_mapping(name, arguments, expected):
    from zoro.agent.decisions import NextAction

    request = action_request()
    before = request.model_dump_json()

    def respond(wire):
        payload = json.loads(wire.content)
        assert "response_format" not in payload
        assert payload["tool_choice"] == "required"
        assert payload["reasoning_effort"] == "low"
        assert payload["messages"] == [
            {"role": "system", "content": request.instructions + TOOLS_INSTRUCTIONS},
            {
                "role": "user",
                "content": json.dumps(
                    {k: v for k, v in request.context.items() if k != "tools"},
                    separators=(",", ":"),
                ),
            },
        ]
        functions = [t["function"] for t in payload["tools"]]
        assert [f["name"] for f in functions] == ["browser_navigate", "plan", "finish", "fail"]
        assert functions[0]["parameters"] == request.context["tools"][0]["arguments"]
        assert "Navigate" in functions[0]["description"]
        assert "read" in functions[0]["description"]
        for function, definition in zip(functions[2:], ["Finish", "Stop"], strict=True):
            assert (
                function["description"]
                == {
                    "finish": "End with the answer and its evidence call IDs.",
                    "fail": (
                        "End when the goal cannot be completed. "
                        "That something is not there is an answer: finish."
                    ),
                }[function["name"]]
            )
            source = request.output_schema["$defs"][definition]
            params = function["parameters"]
            assert params["properties"] == {
                k: v for k, v in source["properties"].items() if k != "kind"
            }
            assert params["required"] == [k for k in source["required"] if k != "kind"]
            assert params["additionalProperties"] is False
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": None,
                            "tool_calls": [
                                {
                                    "type": "function",
                                    "function": {
                                        "name": name,
                                        "arguments": json.dumps(arguments),
                                    },
                                }
                            ],
                        }
                    }
                ],
                "usage": {"prompt_tokens": 20, "completion_tokens": 5},
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        result = await CompatibleProvider(
            client,
            base_url="http://local",
            model="test",
            action_format="tools",
            reasoning_effort="low",
        ).generate(request)
    assert result.data == expected
    NextAction.validate_python(result.data)
    assert result.usage.input_tokens == 20
    assert result.usage.output_tokens == 5
    assert request.model_dump_json() == before


async def test_tools_maps_only_observation_tool_fields_without_mutation():
    request = action_request(("browser.navigate", "browser.type", "workspace.read"))
    request.context["goal"] = "Explain browser.type"
    request.context["browser.type"] = "browser.type"
    request.context["observations"] = [
        {
            "tool": "browser.type",
            "call_id": "evidence-id",
            "text": "Page text mentions browser.type",
            "error": {"message": "browser.type failed after browser.navigate"},
            "data": {"workspace.read": ["Use workspace.read", None, 3, True]},
        },
        {"tool": "browser.navigate", "context_truncated": True},
    ]
    request.context["finish_feedback"] = {"message": "Cite browser.navigate"}
    before = request.model_dump_json()

    def respond(wire):
        payload = json.loads(wire.content)
        context = json.loads(payload["messages"][1]["content"])
        assert "tools" not in context
        assert context["observations"] == [
            {
                "tool": "browser_type",
                "call_id": "evidence-id",
                "text": "Page text mentions browser.type",
                "error": {"message": "browser.type failed after browser.navigate"},
                "data": {"workspace.read": ["Use workspace.read", None, 3, True]},
            },
            {"tool": "browser_navigate", "context_truncated": True},
        ]
        assert context["finish_feedback"] == {"message": "Cite browser.navigate"}
        assert context["goal"] == "Explain browser.type"
        assert context["browser.type"] == "browser.type"
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "tool_calls": [
                                {"function": {"name": "browser_type", "arguments": "{}"}}
                            ]
                        }
                    }
                ]
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        result = await CompatibleProvider(
            client, base_url="http://local", model="test", action_format="tools"
        ).generate(request)
    assert result.data == {"kind": "tool", "call": {"name": "browser.type", "arguments": {}}}
    assert request.model_dump_json() == before


@pytest.mark.parametrize("mode", ["json_object", "tools"])
@pytest.mark.parametrize("code", ["tool_use_failed", "json_validate_failed"])
async def test_http_400_output_codes_are_sanitized_invalid_output(mode, code):
    attempts = []

    def respond(wire):
        attempts.append(wire)
        return httpx.Response(
            400,
            json={
                "error": {
                    "code": code,
                    "message": "private body",
                    "failed_generation": "private generation",
                }
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        with pytest.raises(ProviderError) as error:
            await CompatibleProvider(
                client, base_url="http://local", model="test", action_format=mode
            ).generate(action_request())
    assert error.value.code == "invalid_model_output"
    assert str(error.value) == f"Provider rejected model output (HTTP 400, {code})"
    assert isinstance(error.value.__cause__, httpx.HTTPStatusError)
    assert len(attempts) == 1


@pytest.mark.parametrize("mode", ["json_object", "tools"])
@pytest.mark.parametrize(
    "status, body",
    [
        (400, b'{"error":{"code":"other"}}'),
        (400, b'{"error":{"code":400}}'),
        (400, b'{"error":"tool_use_failed"}'),
        (400, b'{"code":"tool_use_failed"}'),
        (400, b"[]"),
        (400, b"not JSON private body"),
        (400, b"\xff"),
        (400, b"[" * 20000 + b"]" * 20000),
        (401, b'{"error":{"code":"tool_use_failed"}}'),
        (429, b'{"error":{"code":"json_validate_failed"}}'),
        (500, b'{"error":{"code":"tool_use_failed"}}'),
        (413, b'{"error":{"code":"tool_use_failed"}}'),
        (400, b'{"error":{"code":"tool_use_failed"}}' + b" " * 65536),
        (400, b" " * 65536 + b'{"error":{"code":"tool_use_failed"}}'),
    ],
    ids=[
        "other-code",
        "numeric-code",
        "non-object-error",
        "wrong-level",
        "array",
        "malformed",
        "invalid-encoding",
        "deeply-nested",
        "401",
        "429",
        "500",
        "413",
        "oversized-valid-prefix",
        "code-after-limit",
    ],
)
async def test_other_http_errors_keep_classification_and_body_cap(mode, status, body):
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda wire: httpx.Response(status, content=body))
    ) as client:
        with pytest.raises(ProviderError) as error:
            await CompatibleProvider(
                client, base_url="http://local", model="test", action_format=mode
            ).generate(action_request())
    if status == 413:
        assert error.value.code == "provider_context_rejected"
        assert str(error.value) == "Provider rejected the request size (HTTP 413, tool_use_failed)"
    else:
        assert error.value.code == "provider_http_error"
        code = {
            (400, b'{"error":{"code":"other"}}'): "other",
            (401, b'{"error":{"code":"tool_use_failed"}}'): "tool_use_failed",
            (429, b'{"error":{"code":"json_validate_failed"}}'): "json_validate_failed",
        }.get((status, body))
        assert str(error.value) == f"Provider returned HTTP {status}" + (
            f" ({code})" if code else ""
        )


async def test_http_400_output_code_at_exact_body_limit_is_classified():
    body = b'{"error":{"code":"tool_use_failed"}}'
    body += b" " * (65536 - len(body))
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda wire: httpx.Response(400, content=body))
    ) as client:
        with pytest.raises(ProviderError) as error:
            await CompatibleProvider(client, base_url="http://local", model="test").generate(
                action_request()
            )
    assert error.value.code == "invalid_model_output"


@pytest.mark.parametrize(
    "calls",
    [
        None,
        [],
        [{"function": {"name": "finish", "arguments": "{}"}}] * 2,
        [{"function": {"name": "unknown", "arguments": "{}"}}],
        [{"function": {"name": "finish", "arguments": "[]"}}],
        [{"function": {"name": "finish", "arguments": "null"}}],
        [{"function": {"name": "finish", "arguments": "not JSON"}}],
        [{"function": {"name": "finish", "arguments": {}}}],
        [{"function": {"arguments": "{}"}}],
        [{"function": {"name": "finish", "arguments": '{"kind":"fail","reason":"x"}'}}],
        [{"type": "other", "function": {"name": "finish", "arguments": "{}"}}],
        [None],
    ],
)
async def test_tools_reject_bad_calls_with_fixed_error_without_retry(calls):
    attempts = []

    def respond(wire):
        attempts.append(wire)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": '{"kind":"finish","result":"ignored"}',
                            "tool_calls": calls,
                        }
                    }
                ]
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        with pytest.raises(ProviderError) as error:
            await CompatibleProvider(
                client,
                base_url="http://local",
                model="test",
                action_format="tools",
            ).generate(action_request())
    assert error.value.code == "invalid_model_output"
    assert str(error.value) == "Model output was not a valid call of the provided functions"
    assert len(attempts) == 1


@pytest.mark.parametrize(
    "names",
    [
        ("browser.navigate", "browser_navigate"),
        ("finish",),
        ("fail",),
        ("read", "read"),
    ],
)
async def test_tools_name_collision_raises_before_http(names):
    def respond(wire):
        pytest.fail("collision must be rejected before HTTP")

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        with pytest.raises(ValueError, match="collision"):
            await CompatibleProvider(
                client,
                base_url="http://local",
                model="test",
                action_format="tools",
            ).generate(action_request(names))


async def test_tools_leaves_action_validation_to_unchanged_runtime():
    from zoro.agent.runtime import AgentRuntime
    from zoro.agent.state import AgentState
    from zoro.tools.registry import ToolRegistry

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda wire: httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "tool_calls": [
                                    {
                                        "function": {
                                            "name": "finish",
                                            "arguments": '{"result":""}',
                                        },
                                    }
                                ]
                            }
                        }
                    ]
                },
            )
        )
    ) as client:
        state = await AgentRuntime(
            CompatibleProvider(
                client,
                base_url="http://local",
                model="test",
                action_format="tools",
            ),
            ToolRegistry(),
        ).run(AgentState(goal="test"))
    assert state.failures[-1].code == "invalid_model_output"
    assert state.model_calls == 2


@pytest.mark.parametrize(
    "effort", [None, "none", "minimal", "low", "medium", "high", "xhigh", "max"]
)
async def test_reasoning_effort_only_adds_top_level_field_and_none_preserves_bytes(effort):
    legacy_payload = {
        "model": "test",
        "messages": [
            {
                "role": "system",
                "content": "test\nReturn one JSON action matching the output schema."
                '\noutput_schema: {"type": "object"}',
            },
            {"role": "user", "content": '{"text": "\\u00e9"}'},
        ],
        "response_format": {"type": "json_object"},
    }
    legacy_bytes = httpx.Request(
        "POST", "http://local/v1/chat/completions", json=legacy_payload
    ).content

    def respond(request):
        if effort is None:
            assert request.content == legacy_bytes
        else:
            assert json.loads(request.content) == {**legacy_payload, "reasoning_effort": effort}
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        provider = CompatibleProvider(
            client, base_url="http://local/v1", model="test", reasoning_effort=effort
        )
        await provider.generate(
            GenerationRequest(
                instructions="test", context={"text": "é"}, output_schema={"type": "object"}
            )
        )


async def test_http_generation_validates_json_and_records_usage():
    def respond(request):
        payload = json.loads(request.content)
        assert payload["model"] == "test-model"
        assert "output_schema" in payload["messages"][0]["content"]
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": '{"kind":"finish","result":"hello"}'}}],
                "usage": {"prompt_tokens": 20, "completion_tokens": 5},
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        provider = CompatibleProvider(client, base_url="http://local/v1", model="test-model")
        result = await provider.generate(
            GenerationRequest(
                instructions="test",
                context={},
                output_schema={"type": "object"},
            )
        )
    assert result.data["result"] == "hello"
    assert result.usage.input_tokens == 20
    assert result.usage.cost_usd is None


@pytest.mark.parametrize(
    "body",
    [
        {"choices": []},
        {"choices": [{"message": {"content": "not JSON"}}]},
        {"choices": [{"message": {"content": "[]"}}]},
    ],
)
async def test_malformed_http_responses_are_explicit(body):
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json=body)),
    ) as client:
        provider = CompatibleProvider(client, base_url="http://local/v1", model="test")
        with pytest.raises(ProviderError):
            await provider.generate(
                GenerationRequest(instructions="x", context={}, output_schema={})
            )


async def test_provider_error_preserves_cause_without_exposing_raw_details():
    cause = httpx.ReadTimeout("private response or credential material")

    def fail(request):
        raise cause

    async with httpx.AsyncClient(transport=httpx.MockTransport(fail)) as client:
        provider = CompatibleProvider(client, base_url="http://local/v1", model="test")
        with pytest.raises(ProviderError) as error:
            await provider.generate(
                GenerationRequest(instructions="x", context={}, output_schema={})
            )

    assert "ReadTimeout" in str(error.value)
    assert "private response or credential material" not in str(error.value)
    assert error.value.__cause__ is cause


async def test_provider_413_is_a_sanitized_context_rejection_without_retry():
    attempts = 0

    def reject(request):
        nonlocal attempts
        attempts += 1
        return httpx.Response(413, text="private request or credential material")

    async with httpx.AsyncClient(transport=httpx.MockTransport(reject)) as client:
        provider = CompatibleProvider(client, base_url="http://local/v1", model="test")
        with pytest.raises(ProviderError) as error:
            await provider.generate(
                GenerationRequest(instructions="x", context={}, output_schema={})
            )
    assert error.value.code == "provider_context_rejected"
    assert "private request" not in str(error.value)
    assert attempts == 1


async def test_jev_adapter_maps_official_sdk_results():
    sdk = pytest.importorskip("typesafe_sdk")
    httpx2 = pytest.importorskip("httpx2")
    from zoro.intelligence.decision.base import ChoiceRequest, DecisionRequest, ScoreRequest
    from zoro.intelligence.decision.jev import JevDecisionProvider

    def respond(request):
        payload = json.loads(request.content)
        question = payload["questions"]["decision"]
        answers = {
            "noul": {"type": "noul", "noul": 0.8},
            "choice": {
                "type": "choice",
                "choice": "a",
                "probabilities": {"a": 0.8, "b": 0.2},
                "confidence": 0.6,
            },
            "score": {
                "type": "score",
                "score": 0.7,
                "confidence": 0.5,
                "probabilities": {"0": 0.3, "1": 0.7},
                "legend": {"0": "low", "1": "high"},
            },
        }
        return httpx2.Response(
            200,
            json={
                "model": "test-jev",
                "answers": {"decision": answers[question["type"]]},
                "usage": {"input_tokens": 12, "output_tokens": 0},
            },
        )

    async with sdk.AsyncTypeSafeClient(
        api_key="test-key",
        transport=httpx2.MockTransport(respond),
        retry=sdk.RetryPolicy(max_retries=0),
    ) as client:
        provider = JevDecisionProvider(client)
        judgment = await provider.judge(DecisionRequest(question="Relevant?", context={}))
        choice = await provider.choose(
            ChoiceRequest(
                question="Which?",
                context={},
                options={
                    "a": "first",
                    "b": "second",
                },
            )
        )
        score = await provider.score(
            ScoreRequest(question="Rate", context={}, levels=["low", "high"])
        )
    assert judgment.probability == 0.8
    assert judgment.usage.input_tokens == 12
    assert choice.value == "a"
    assert choice.confidence == 0.6
    assert score.value == 0.7
