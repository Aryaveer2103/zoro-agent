import asyncio
import copy
import json
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

from zoro.agent.decisions import NextAction
from zoro.intelligence.generative.base import GenerationRequest, ProviderError
from zoro.intelligence.generative.native import AnthropicProvider, ResponsesProvider

FIXTURES = Path(__file__).parent / "fixtures/model_hub"
REQUEST = GenerationRequest(
    instructions="fixed",
    context={
        "goal": "read",
        "tools": [
            {
                "name": "browser.navigate",
                "description": "Navigate",
                "risk": "read",
                "arguments": {
                    "type": "object",
                    "properties": {"url": {"type": "string"}},
                    "required": ["url"],
                },
            }
        ],
    },
    output_schema=NextAction.json_schema(),
)
ADAPTERS = [(AnthropicProvider, "anthropic"), (ResponsesProvider, "responses")]


def wire(kind):
    return json.loads((FIXTURES / f"{kind}.json").read_text())


@pytest.mark.parametrize("adapter,kind", ADAPTERS)
async def test_recorded_tool_response_maps_to_existing_action(adapter, kind):
    sent = []

    def respond(request):
        sent.append(request)
        return httpx.Response(200, json=wire(kind))

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        result = await adapter(client, base_url="https://example.test/v1", model="test").generate(
            REQUEST
        )
    assert result.data == {
        "kind": "tool",
        "call": {"name": "browser.navigate", "arguments": {"url": "https://example.org/"}},
    }
    NextAction.validate_python(result.data)
    assert (result.usage.input_tokens, result.usage.output_tokens) == (42, 12)
    payload = json.loads(sent[0].content)
    assert "tools" in payload
    assert sent[0].url.path.endswith("/messages" if kind == "anthropic" else "/responses")
    assert "browser.navigate" not in json.dumps(payload["tools"])


@pytest.mark.parametrize("adapter,kind", ADAPTERS)
@pytest.mark.parametrize(
    "mutation", ["unknown", "multiple", "missing", "nonobject", "kind", "incomplete"]
)
async def test_native_negative_controls(adapter, kind, mutation):
    body = copy.deepcopy(wire(kind))
    field = "content" if kind == "anthropic" else "output"
    calls = body[field]
    item = calls[0] if kind == "anthropic" else calls[1]
    if mutation == "unknown":
        item["name"] = "approve"
    elif mutation == "multiple":
        # Two endings are ambiguous. Two tool calls are a plan (D131).
        item["name"] = "finish"
        item["input" if kind == "anthropic" else "arguments"] = (
            {"result": "x"} if kind == "anthropic" else '{"result":"x"}'
        )
        calls.append(copy.deepcopy(item))
    elif mutation == "missing":
        body[field] = []
    elif mutation == "nonobject":
        item["input" if kind == "anthropic" else "arguments"] = [] if kind == "anthropic" else "[]"
    elif mutation == "kind":
        item["name"] = "finish"
        item["input" if kind == "anthropic" else "arguments"] = (
            {"kind": "finish", "result": "x"}
            if kind == "anthropic"
            else '{"kind":"finish","result":"x"}'
        )
    elif mutation == "incomplete":
        body["stop_reason" if kind == "anthropic" else "status"] = (
            "max_tokens" if kind == "anthropic" else "incomplete"
        )
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, json=body))
    ) as client:
        with pytest.raises(ProviderError) as error:
            await adapter(client, base_url="https://example.test", model="test").generate(REQUEST)
    assert error.value.code == "invalid_model_output"


@pytest.mark.parametrize("adapter,kind", ADAPTERS)
@pytest.mark.parametrize("wait", [0, 30])
async def test_every_native_adapter_preserves_d25(adapter, kind, wait, monkeypatch):
    sent, sleeps = [], []

    async def sleep(value):
        sleeps.append(value)

    monkeypatch.setattr(asyncio, "sleep", sleep)

    def respond(request):
        sent.append(request)
        return httpx.Response(
            429 if len(sent) == 1 else 200, headers={"Retry-After": "2"}, json=wire(kind)
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        provider = adapter(
            client, base_url="https://example.test", model="test", rate_limit_wait_s=wait
        )
        if wait:
            await provider.generate(REQUEST)
        else:
            with pytest.raises(ProviderError):
                await provider.generate(REQUEST)
    assert len(sent) == (2 if wait else 1)
    assert sleeps == ([2] if wait else [])
    if wait:
        assert sent[0].content == sent[1].content


@pytest.mark.parametrize("adapter,kind", ADAPTERS)
async def test_credentials_not_in_exception_or_response(adapter, kind):
    key = uuid4().hex
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda r: httpx.Response(403, json={"error": {"message": key}})
        )
    ) as client:
        with pytest.raises(ProviderError) as error:
            await adapter(
                client, base_url="https://example.test", model="test", api_key=key
            ).generate(REQUEST)
    assert key not in str(error.value)
    assert error.value.__cause__ is None
    assert error.value.__suppress_context__


@pytest.mark.parametrize("adapter,kind", ADAPTERS)
async def test_gzip_response_is_decoded_once(adapter, kind):
    import gzip

    body = gzip.compress(json.dumps(wire(kind)).encode())
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda r: httpx.Response(200, headers={"Content-Encoding": "gzip"}, content=body)
        )
    ) as client:
        assert (
            await adapter(client, base_url="https://example.test", model="test").generate(REQUEST)
        ).data["kind"] == "tool"


@pytest.mark.parametrize("adapter,kind", ADAPTERS)
async def test_native_rate_limit_wait_is_cancellable(adapter, kind, monkeypatch):
    entered = asyncio.Event()

    async def wait(seconds):
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(asyncio, "sleep", wait)
    sent = []

    def respond(request):
        sent.append(request)
        return httpx.Response(429, headers={"Retry-After": "30"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        task = asyncio.create_task(
            adapter(
                client, base_url="https://example.test", model="test", rate_limit_wait_s=30
            ).generate(REQUEST)
        )
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert len(sent) == 1
