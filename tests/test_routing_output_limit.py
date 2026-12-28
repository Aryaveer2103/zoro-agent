"""F-9-tokens (D119.4, repaired by D122): under a token cap every call carries an output limit no
larger than what is left of the cap, every adapter puts that limit on the wire, and a provider
that cannot bound its output is refused while a token cap is set, with the reason shown."""

import json
from uuid import uuid4

import httpx
import pytest
from routing_fakes import Recorder, finish
from test_model_credentials import Vault
from test_routing_shell import RHarness

from zoro.agent.context import input_bytes
from zoro.agent.decisions import NextAction
from zoro.intelligence.generative.base import GenerationRequest, ProviderError
from zoro.intelligence.generative.compatible import CompatibleProvider
from zoro.intelligence.generative.credentials import CredentialStore
from zoro.intelligence.generative.hub import ModelHub
from zoro.intelligence.generative.native import AnthropicProvider, ResponsesProvider
from zoro.intelligence.generative.registry import ModelChoice
from zoro.routing.budget import BudgetedProvider, TaskBudget, bounds_output
from zoro.routing.settings import RouteBudget, RoutingSettings
from zoro.tools.workspace.tools import WorkspaceAdmissionProvider


def request(size=100, **extra):
    return GenerationRequest(instructions="x" * size, context={}, output_schema={}, **extra)


INPUT = input_bytes(request())
TOOLS_REQUEST = GenerationRequest(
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
LIMIT_FIELDS = ("max_tokens", "max_completion_tokens", "max_output_tokens")


# ---------------------------------------------------------------- the budget sets the limit


async def test_each_call_output_limit_is_at_most_what_is_left_of_the_token_cap():
    inner = Recorder(finish(), finish(), tokens=(10, 5))
    shared = TaskBudget(RouteBudget(tokens=INPUT + 250, output_reserve_tokens=400))
    provider = BudgetedProvider(inner, shared)
    await provider.generate(request())
    await provider.generate(request())
    # 250 left after the first input reservation; 15 tokens spent before the second call.
    assert inner.limits == [250, 235]
    assert shared.tokens_used == 30 and not shared.overshoot


async def test_the_output_reservation_caps_the_limit_when_the_cap_has_room():
    inner = Recorder(finish())
    provider = BudgetedProvider(
        inner, TaskBudget(RouteBudget(tokens=100_000, output_reserve_tokens=300))
    )
    await provider.generate(request())
    assert inner.limits == [300]


async def test_a_smaller_limit_already_on_the_request_is_kept():
    inner = Recorder(finish())
    provider = BudgetedProvider(inner, TaskBudget(RouteBudget(tokens=100_000)))
    await provider.generate(request(max_output_tokens=50))
    assert inner.limits == [50]


async def test_concurrent_calls_share_what_is_left_and_never_exceed_the_cap():
    import asyncio

    inner = Recorder(*[finish()] * 10, tokens=(1, 1), delay=0.01)
    cap = 2 * INPUT + 300
    shared = TaskBudget(RouteBudget(tokens=cap, output_reserve_tokens=200))
    provider = BudgetedProvider(inner, shared)
    await asyncio.gather(*(provider.generate(request()) for _ in range(5)), return_exceptions=True)
    # The first reserves 200; the second gets the 100 left; nothing is left for a third.
    assert sorted(inner.limits) == [100, 200]
    assert 2 * INPUT + sum(inner.limits) <= cap


async def test_no_room_left_for_output_refuses_before_sending():
    inner = Recorder(finish())
    shared = TaskBudget(RouteBudget(tokens=INPUT))
    with pytest.raises(ProviderError) as refused:
        await BudgetedProvider(inner, shared).generate(request())
    assert refused.value.code == "route_budget_exhausted"
    assert inner.calls == 0 and shared.used["model_calls"] == 0


async def test_without_a_token_cap_the_request_is_sent_unchanged():
    inner = Recorder(finish())
    await BudgetedProvider(inner, TaskBudget(RouteBudget())).generate(request())
    assert inner.limits == [None]


# ---------------------------------------------------------------- unbounded providers


async def test_a_provider_that_cannot_bound_output_is_refused_under_a_token_cap():
    inner = Recorder(finish(), bounds_output=False)
    shared = TaskBudget(RouteBudget(tokens=100_000))
    with pytest.raises(ProviderError) as refused:
        await BudgetedProvider(inner, shared).generate(request())
    assert refused.value.code == "route_output_unbounded"
    assert inner.calls == 0 and shared.used["model_calls"] == 0
    assert shared.refused is not None and "cannot limit" in shared.refused
    assert shared.refused in shared.line() and shared.view()["refused"] == shared.refused


async def test_a_provider_that_cannot_bound_output_runs_without_a_token_cap():
    inner = Recorder(finish(), bounds_output=False)
    shared = TaskBudget(RouteBudget())
    await BudgetedProvider(inner, shared).generate(request())
    assert inner.calls == 1 and inner.limits == [None] and shared.refused is None


def test_bounds_output_reads_through_the_workspace_admission_wrapper():
    assert bounds_output(Recorder())
    assert not bounds_output(Recorder(bounds_output=False))
    assert bounds_output(WorkspaceAdmissionProvider(Recorder()))
    assert not bounds_output(WorkspaceAdmissionProvider(Recorder(bounds_output=False)))
    assert not bounds_output(object())  # Unknown means it cannot.


# ---------------------------------------------------------------- the adapters


def _compatible(client):
    return CompatibleProvider(client, base_url="https://example.test/v1", model="m")


def _compatible_tools(client):
    return CompatibleProvider(
        client, base_url="https://example.test/v1", model="m", action_format="tools"
    )


def _openai(client):
    return CompatibleProvider(
        client,
        base_url="https://example.test/v1",
        model="m",
        action_format="tools",
        output_limit="max_completion_tokens",
    )


def _anthropic(client):
    return AnthropicProvider(client, base_url="https://example.test/v1", model="m")


def _responses(client):
    return ResponsesProvider(client, base_url="https://example.test/v1", model="m")


ADAPTERS = [
    (_compatible, "max_tokens"),
    (_compatible_tools, "max_tokens"),
    (_openai, "max_completion_tokens"),
    (_anthropic, "max_tokens"),
    (_responses, "max_output_tokens"),
]


async def _sent(make, generation_request):
    sent = []

    def respond(wire):
        sent.append(json.loads(wire.content))
        return httpx.Response(500)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        provider = make(client)
        with pytest.raises(ProviderError):
            await provider.generate(generation_request)
    return provider, sent[0]


@pytest.mark.parametrize("make,field", ADAPTERS)
async def test_every_adapter_puts_the_output_limit_on_the_wire(make, field):
    provider, payload = await _sent(
        make, TOOLS_REQUEST.model_copy(update={"max_output_tokens": 123})
    )
    assert provider.bounds_output is True
    assert payload[field] == 123
    assert [f for f in LIMIT_FIELDS if f in payload] == [field]


@pytest.mark.parametrize("make,field", ADAPTERS)
async def test_without_a_limit_every_adapter_sends_what_it_sent_before(make, field):
    _, payload = await _sent(make, TOOLS_REQUEST)
    if make is _anthropic:
        assert payload["max_tokens"] == 4096  # Its own fixed ceiling, as before.
    else:
        assert not [f for f in LIMIT_FIELDS if f in payload]


async def test_anthropic_never_raises_its_own_output_ceiling():
    _, payload = await _sent(
        _anthropic, TOOLS_REQUEST.model_copy(update={"max_output_tokens": 9000})
    )
    assert payload["max_tokens"] == 4096


def test_the_limit_is_not_part_of_the_serialized_request():
    # Recorded and compared requests stay byte-identical; only the adapters read the limit.
    limited = request(max_output_tokens=10)
    assert "max_output_tokens" not in limited.model_dump()
    assert limited.model_dump_json() == request().model_dump_json()
    with pytest.raises(ValueError):
        request(max_output_tokens=0)


@pytest.mark.parametrize(
    "choice,field",
    [
        ("openai:gpt-test", "max_completion_tokens"),
        ("groq:llama-test", "max_tokens"),
        ("anthropic-messages:claude-haiku-5-5", "max_tokens"),
        ("openai-responses:gpt-test", "max_output_tokens"),
    ],
)
async def test_hub_models_bound_output_with_their_providers_field(tmp_path, choice, field):
    store = CredentialStore(backend=Vault())
    for provider in ("openai", "groq", "anthropic"):
        await store.set(provider, uuid4().hex)
    sent = []

    def respond(wire):
        sent.append(json.loads(wire.content))
        return httpx.Response(500)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        hub = ModelHub(client, store=store, verified_path=tmp_path / "verified.json")
        await hub.initialize(ModelChoice.parse(choice))
        routed = await hub.provider_for(choice)
        assert bounds_output(hub) and bounds_output(routed)
        for provider in (hub, routed):
            with pytest.raises(ProviderError):
                await provider.generate(TOOLS_REQUEST.model_copy(update={"max_output_tokens": 77}))
    assert [payload[field] for payload in sent] == [77, 77]


async def test_a_hub_with_no_model_cannot_bound_output(tmp_path):
    async with httpx.AsyncClient() as client:
        hub = ModelHub(client, store=CredentialStore(backend=Vault()), verified_path=tmp_path / "v")
        await hub.initialize(None)
        assert not bounds_output(hub)


# ---------------------------------------------------------------- in the shell


def _capped(tokens=50_000):
    return RoutingSettings(enabled=True, fast_model="fake:fast", budget=RouteBudget(tokens=tokens))


async def test_shell_refuses_an_unbounded_model_under_a_token_cap_and_shows_why(tmp_path):
    unbounded = Recorder(finish("answer"), bounds_output=False)
    h = RHarness(tmp_path, unbounded, settings=_capped())
    await h.start()
    h.core.submit("what changed in the release notes")
    await h.finished()
    assert unbounded.calls == 0
    assert h.view()["result"]["status"] == "failed"
    routing = h.view()["routing"]
    assert routing["budget"]["refused"] and "cannot limit" in routing["line"]
    await h.stop()


async def test_shell_sends_a_bounded_limit_under_a_token_cap(tmp_path):
    bounded = Recorder(finish("answer"))
    h = RHarness(tmp_path, bounded, settings=_capped(tokens=40_000))
    await h.start()
    h.core.submit("what changed in the release notes")
    await h.finished()
    assert bounded.calls == 1 and h.view()["result"]["status"] == "completed"
    assert bounded.limits == [4096]  # The reservation fits; the limit is never None.
    await h.stop()
