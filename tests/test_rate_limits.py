"""D25-D26: bounded interactive waits and body-safe provider diagnostics."""

import asyncio
import json
import logging

import httpx
import pytest

from zoro.agent.runtime import AgentRuntime, RuntimeConfig
from zoro.agent.state import AgentState, Status
from zoro.intelligence.generative.base import GenerationRequest
from zoro.intelligence.generative.compatible import CompatibleProvider, ProviderError
from zoro.tools.registry import ToolRegistry

REQUEST = GenerationRequest(instructions="fixed", context={"goal": "test"}, output_schema={})
OK = {"choices": [{"message": {"content": "{}"}}]}


@pytest.fixture
def sleeps(monkeypatch):
    values = []

    async def sleep(seconds):
        values.append(seconds)

    monkeypatch.setattr(asyncio, "sleep", sleep)
    return values


@pytest.mark.parametrize("explicit", [False, True])
async def test_disabled_429_has_no_wait_or_retry(explicit, sleeps):
    sent = []

    def respond(request):
        sent.append(request)
        return httpx.Response(429, headers={"Retry-After": "2"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        options = {"rate_limit_wait_s": 0} if explicit else {}
        with pytest.raises(ProviderError, match="Provider returned HTTP 429"):
            await CompatibleProvider(
                client, base_url="http://local", model="test", **options
            ).generate(REQUEST)
    assert len(sent) == 1 and sleeps == []


@pytest.mark.parametrize(
    "headers, limit, expected",
    [
        ({"Retry-After": "2", "x-ratelimit-reset-tokens": "8s"}, 30, 2),
        ({"x-ratelimit-reset-tokens": "1m2.5s"}, 90, 62.5),
        ({}, 30, 10),
        ({"Retry-After": "nan", "x-ratelimit-reset-tokens": "7.66s"}, 30, 7.66),
        ({"Retry-After": "-1", "x-ratelimit-reset-tokens": "unknown"}, 30, 10),
    ],
)
@pytest.mark.parametrize("second_status", [200, 429])
async def test_429_waits_once_and_retries_identical_request(
    headers, limit, expected, second_status, sleeps, caplog
):
    sent = []

    def respond(request):
        sent.append(request)
        return httpx.Response(
            429 if len(sent) == 1 else second_status,
            headers={**headers, "X-Private": "private header"},
            json=OK,
        )

    caplog.set_level(logging.INFO, logger="zoro")
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        provider = CompatibleProvider(
            client, base_url="http://local", model="test", rate_limit_wait_s=limit
        )
        if second_status == 429:
            with pytest.raises(ProviderError, match="Provider returned HTTP 429"):
                await provider.generate(REQUEST)
        else:
            assert (await provider.generate(REQUEST)).data == {}
    assert sleeps == [expected] and len(sent) == 2
    assert sent[0].content == sent[1].content and sent[0].headers == sent[1].headers
    events = [json.loads(record.message) for record in caplog.records if record.name == "zoro"]
    assert len(events) == 1
    assert events[0]["event"] == "model_rate_limited"
    assert events[0]["wait_ms"] == expected * 1000 and events[0]["reason"] == "429"
    assert set(events[0]) == {"time", "event", "wait_ms", "reason"}
    assert "private" not in caplog.text


@pytest.mark.parametrize(
    ("asked", "said"), [("100", "100 s"), ("754.2", "13 min"), ("20000", "6 hours")]
)
async def test_a_wait_longer_than_allowed_fails_at_once_and_says_how_long(asked, said, sleeps):
    sent = []

    def respond(request):
        sent.append(request)
        return httpx.Response(429, headers={"Retry-After": asked})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        provider = CompatibleProvider(
            client, base_url="http://local", model="test", rate_limit_wait_s=30
        )
        with pytest.raises(ProviderError, match="HTTP 429") as refused:
            await provider.generate(REQUEST)
    assert sleeps == [] and len(sent) == 1 and refused.value.limit
    assert str(refused.value).endswith(f"it asks for a pause of {said}")


@pytest.mark.parametrize(
    "remaining, reset, limit, elapsed, expected",
    [
        ("0", "7.66s", 30, 0, [7.66]),
        ("0", "1m2.5s", 30, 0, [30]),
        ("0", "7.66s", 30, 2, [5.66]),
        ("0", "7.66s", 30, 8, []),
        ("0", "garbage", 30, 0, []),
        ("0", "nan", 30, 0, []),
        ("nan", "7s", 30, 0, []),
        ("invalid", "7s", 30, 0, []),
        ("100000", "7s", 30, 0, []),
        ("0", "7s", 0, 0, []),
    ],
)
async def test_proactive_wait_uses_last_response_and_remaining_reset_time(
    remaining, reset, limit, elapsed, expected, sleeps, monkeypatch, caplog
):
    from zoro.intelligence.generative import compatible

    now, sent = [100.0], []
    monkeypatch.setattr(compatible, "monotonic", lambda: now[0], raising=False)

    def respond(request):
        sent.append(request)
        return httpx.Response(
            200,
            headers={"x-ratelimit-remaining-tokens": remaining, "x-ratelimit-reset-tokens": reset},
            json=OK,
        )

    caplog.set_level(logging.INFO, logger="zoro")
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        provider = CompatibleProvider(
            client, base_url="http://local", model="test", rate_limit_wait_s=limit
        )
        await provider.generate(REQUEST)
        assert sleeps == []
        now[0] += elapsed
        await provider.generate(REQUEST)
    assert sleeps == pytest.approx(expected) and len(sent) == 2
    events = [json.loads(record.message) for record in caplog.records if record.name == "zoro"]
    assert len(events) == len(expected)
    if expected:
        assert events[0]["reason"] == "proactive"
        assert events[0]["wait_ms"] == pytest.approx(expected[0] * 1000)


@pytest.mark.parametrize(
    ("limit", "remaining", "reset", "elapsed", "expected"),
    [
        # 8,000 a minute refill at 133 a second. Nothing is left; about 1,100 tokens are needed.
        ("8000", "0", "60s", 0, [8.25]),
        ("8000", "0", "60s", 5, [3.25]),  # It went on filling while the person read the answer.
        ("8000", "0", "60s", 9, []),
        ("8000", "7900", "0.75s", 0, []),
        ("garbage", "0", "20s", 0, [20]),  # Unknown speed: until it is full, as before.
        ("8000", "8000", "0s", 0, []),
        ("1000", "0", "7.5s", 0, [7.5]),  # Never longer than until it is full.
    ],
)
async def test_the_wait_is_only_as_long_as_the_next_request_needs(
    limit, remaining, reset, elapsed, expected, sleeps, monkeypatch
):
    from zoro.intelligence.generative import compatible

    now = [100.0]
    monkeypatch.setattr(compatible, "monotonic", lambda: now[0])
    headers = {
        "x-ratelimit-limit-tokens": limit,
        "x-ratelimit-remaining-tokens": remaining,
        "x-ratelimit-reset-tokens": reset,
    }
    sizes = []

    def respond(request):
        sizes.append(len(request.content))
        return httpx.Response(200, headers=headers, json=OK)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        provider = CompatibleProvider(
            client, base_url="http://local", model="test", rate_limit_wait_s=30
        )
        empty = REQUEST.model_copy(update={"context": {"goal": ""}})
        await provider.generate(empty)
        now[0] += elapsed
        filled = "x" * (4 * (1100 - compatible.ANSWER_TOKENS) - sizes[0])
        await provider.generate(REQUEST.model_copy(update={"context": {"goal": filled}}))
    assert sleeps == pytest.approx(expected, abs=0.02)


async def test_wait_counts_against_runtime_deadline():
    sent = []

    def respond(request):
        sent.append(request)
        return httpx.Response(429, headers={"Retry-After": "2"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        state = AgentState(goal="test")
        await AgentRuntime(
            CompatibleProvider(client, base_url="http://local", model="test", rate_limit_wait_s=30),
            ToolRegistry(),
            config=RuntimeConfig(timeout_seconds=0.05),
        ).run(state)
    assert state.status == Status.TIMED_OUT and state.failures[-1].code == "timeout"
    assert len(sent) == 1


async def test_proactive_estimate_uses_transmitted_bytes_divided_by_four(sleeps, monkeypatch):
    from zoro.intelligence.generative import compatible

    monkeypatch.setattr(compatible, "monotonic", lambda: 100)
    budget = []

    def respond(request):
        if not budget:
            budget.append(len(request.content) / 4)
        return httpx.Response(
            200,
            json=OK,
            headers={
                "x-ratelimit-remaining-tokens": str(budget[0]),
                "x-ratelimit-reset-tokens": "2s",
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        provider = CompatibleProvider(
            client, base_url="http://local", model="test", rate_limit_wait_s=30
        )
        await provider.generate(REQUEST)
        await provider.generate(REQUEST)  # Equal estimate: no wait.
        assert sleeps == []
        await provider.generate(REQUEST.model_copy(update={"context": {"goal": "larger request"}}))
    assert sleeps == [2]


@pytest.mark.parametrize("limit", [-1, float("nan"), float("inf")])
async def test_wait_limit_rejects_unbounded_or_negative_values(limit):
    async with httpx.AsyncClient() as client:
        with pytest.raises(ValueError, match="finite and nonnegative"):
            CompatibleProvider(
                client, base_url="http://local", model="test", rate_limit_wait_s=limit
            )


@pytest.mark.parametrize(
    "error, expected",
    [
        ({"code": "invalid_model_output"}, "invalid_model_output"),
        ({"type": "invalid_request_error"}, "invalid_request_error"),
        ({"code": "Bad SECRET", "type": "invalid_request_error"}, "invalid_request_error"),
        ({"code": "a" * 40}, "a" * 40),
        ({"code": "a" * 41}, None),
        ({"code": "private-code"}, None),
        ({"code": "private\n"}, None),
        ({"code": 5}, None),
    ],
)
async def test_http_400_exposes_only_a_valid_code_or_type(error, expected):
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(400, json={"error": {**error, "message": "SECRET"}})
        )
    ) as client:
        with pytest.raises(ProviderError) as raised:
            await CompatibleProvider(client, base_url="http://local", model="test").generate(
                REQUEST
            )
    message = str(raised.value)
    assert message == "Provider returned HTTP 400" + (f" ({expected})" if expected else "")
    assert "SECRET" not in message
