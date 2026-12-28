"""D119.3: a route's model comes from the Phase M hub without switching the person's selection,
with the same key checks, scrubbing and error handling as `ModelHub.generate`."""

import json
from uuid import uuid4

import httpx
import pytest
from test_model_credentials import Vault

from zoro.agent.decisions import NextAction
from zoro.intelligence.generative.base import GenerationRequest, ProviderError
from zoro.intelligence.generative.credentials import CredentialStore
from zoro.intelligence.generative.hub import ModelHub
from zoro.intelligence.generative.registry import ModelChoice


def body(result):
    return {
        "choices": [
            {
                "message": {
                    "tool_calls": [
                        {
                            "function": {
                                "name": "finish",
                                "arguments": json.dumps({"result": result}),
                            }
                        }
                    ]
                }
            }
        ],
        "usage": {"prompt_tokens": 7, "completion_tokens": 3},
    }


def req():
    return GenerationRequest(instructions="x", context={}, output_schema=NextAction.json_schema())


async def _hub(tmp_path, respond, keys=("groq", "openai")):
    store = CredentialStore(backend=Vault())
    stored = {}
    for provider in keys:
        stored[provider] = uuid4().hex
        await store.set(provider, stored[provider])
    client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    hub = ModelHub(client, store=store, verified_path=tmp_path / "verified.json")
    await hub.initialize(ModelChoice.parse("groq:default-model" if keys else "ollama:local"))
    return hub, store, stored, client


async def test_provider_for_builds_another_choice_without_switching_the_selection(tmp_path):
    sent = []

    def respond(request):
        sent.append((str(request.url), json.loads(request.content)["model"]))
        return httpx.Response(200, json=body("ok"))

    hub, _, _, client = await _hub(tmp_path, respond)
    async with client:
        hub._choices[ModelChoice.parse("openai:fast-one").id] = ModelChoice.parse("openai:fast-one")
        assert hub.available("openai:fast-one")
        routed = await hub.provider_for("openai:fast-one")
        generation = await routed.generate(req())
        assert generation.data["result"] == "ok"
        assert hub.view()["selected"] == "groq:default-model"  # D43: no switch mid-task.
        assert sent == [("https://api.openai.com/v1/chat/completions", "fast-one")]
        await hub.generate(req())
        assert sent[-1][1] == "default-model"


async def test_provider_for_refuses_unknown_or_keyless_choices(tmp_path):
    hub, _, _, client = await _hub(tmp_path, lambda r: httpx.Response(200, json=body("ok")), ())
    async with client:
        assert not hub.available("anthropic:claude-haiku-5-5")
        assert not hub.available("nope:model")
        with pytest.raises(ValueError):
            await hub.provider_for("nope:model")
        with pytest.raises(ValueError):
            await hub.provider_for("anthropic:claude-haiku-5-5")


async def test_a_removed_key_stops_the_routed_provider_like_the_selected_one(tmp_path):
    sent = []

    def respond(request):
        sent.append(request)
        return httpx.Response(200, json=body("ok"))

    hub, store, _, client = await _hub(tmp_path, respond)
    async with client:
        routed = await hub.provider_for("groq:default-model")
        await store.remove("groq")
        with pytest.raises(ProviderError) as error:
            await routed.generate(req())
    assert error.value.code == "provider_unavailable" and sent == []


async def test_routed_output_is_scrubbed_of_every_stored_key(tmp_path):
    holder = {}

    def respond(request):
        return httpx.Response(200, json=body("leak " + " ".join(holder["keys"])))

    hub, _, stored, client = await _hub(tmp_path, respond)
    holder["keys"] = list(stored.values())
    async with client:
        generation = await (await hub.provider_for("groq:default-model")).generate(req())
    text = json.dumps(generation.data)
    assert all(key not in text for key in stored.values())
    assert "[redacted]" in text


async def test_selected_generate_is_unchanged_by_the_refactor(tmp_path):
    sent = []

    def respond(request):
        sent.append(request.content)
        return httpx.Response(200, json=body("same"))

    hub, _, _, client = await _hub(tmp_path, respond)
    async with client:
        a = await hub.generate(req())
        b = await (await hub.provider_for("groq:default-model")).generate(req())
    assert a.data == b.data and a.usage.input_tokens == b.usage.input_tokens
    assert sent[0] == sent[1]
