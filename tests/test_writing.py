"""The answer while it is still being written (D161)."""

import json

import httpx
import pytest
from test_providers import action_request

from zoro.intelligence.generative.compatible import CompatibleProvider, ProviderError
from zoro.intelligence.generative.writing import WRITING, result_so_far


def chunk(**delta):
    return {"choices": [{"index": 0, "delta": delta, "finish_reason": None}]}


def call(name=None, arguments="", index=0):
    function = {"arguments": arguments, **({"name": name} if name else {})}
    return chunk(tool_calls=[{"index": index, "function": function}])


END = {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]}
USAGE = {"choices": [], "usage": {"prompt_tokens": 7, "completion_tokens": 3, "cost": 0.5}}


def sse(*events, done=True):
    lines = [f"data: {json.dumps(e)}\n\n" for e in events] + ["data: [DONE]\n\n"] * done
    return "".join(lines).encode()


async def ask(
    body, *, status=200, kind="text/event-stream", streams=True, listen=True, key="sk-test"
):
    sent, heard = [], []

    def respond(wire):
        sent.append(json.loads(wire.content))
        return httpx.Response(status, content=body, headers={"content-type": kind})

    token = WRITING.set(heard.append if listen else None)
    try:
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            provider = CompatibleProvider(
                client,
                base_url="https://api.test/v1",
                model="m",
                api_key=key,
                action_format="tools",
                streams=streams,
            )
            return await provider.generate(action_request()), sent, heard
    finally:
        WRITING.reset(token)


async def test_a_finish_is_heard_as_it_grows_and_decided_only_when_complete():
    pieces = [
        '{"result": "It is',
        " 21 degrees. Wear",
        ' a \\"light\\" coat.",',
        ' "evidence_call_ids": []}',
    ]
    body = sse(call("finish", pieces[0]), *(call(arguments=p) for p in pieces[1:]), END, USAGE)
    result, sent, heard = await ask(body)
    answer = 'It is 21 degrees. Wear a "light" coat.'
    assert heard == ["It is", "It is 21 degrees. Wear", answer]
    assert result.data == {"kind": "finish", "result": answer, "evidence_call_ids": []}
    assert (result.usage.input_tokens, result.usage.cost_usd) == (7, 0.5)
    assert sent[0]["stream"] is True and sent[0]["stream_options"] == {"include_usage": True}


async def test_nothing_is_streamed_unless_somebody_listens_and_the_service_is_known_to():
    whole = {
        "choices": [
            {
                "message": {
                    "tool_calls": [
                        {
                            "function": {
                                "name": "finish",
                                "arguments": '{"result": "x", "evidence_call_ids": []}',
                            }
                        }
                    ]
                }
            }
        ]
    }
    for options in ({"listen": False}, {"streams": False}):
        result, sent, heard = await ask(
            json.dumps(whole).encode(), kind="application/json", **options
        )
        assert result.data["result"] == "x" and "stream" not in sent[0] and heard == []


async def test_a_tool_call_is_never_read_out():
    body = sse(call("browser_navigate", '{"url": "https://a.test"}'), END)
    result, _, heard = await ask(body)
    assert result.data["call"]["name"] == "browser.navigate" and heard == []


async def test_a_half_answer_is_an_error_and_never_a_result():
    with pytest.raises(ProviderError) as caught:
        await ask(sse(call("finish", '{"result": "It is'), done=False))
    assert caught.value.code == "provider_unavailable"


async def test_errors_inside_and_before_the_stream_keep_their_meaning():
    error = {"error": {"message": "slow down", "code": "rate_limit_exceeded", "status_code": 429}}
    for body, status, kind in (
        (sse(error), 200, "text/event-stream"),
        (json.dumps(error).encode(), 429, "application/json"),
    ):
        with pytest.raises(ProviderError) as caught:
            await ask(body, status=status, kind=kind)
        assert caught.value.limit


async def test_a_key_is_not_read_out():
    body = sse(call("finish", '{"result": "key sk-secret-1", "evidence_call_ids": []}'), END)
    _, _, heard = await ask(body, key="sk-secret-1")
    assert heard == ["key [redacted]"]


@pytest.mark.parametrize(
    ("written", "text"),
    [
        ('{"evidence_call_ids": ["a"], "result": "Yes', "Yes"),
        ('{"result": "a\\', "a"),
        ('{"result": "a\\u00e', "a"),
        ('{"result": "a\\ud83d', "a"),
        ('{"result": "a\\ud83d\\ude00 b', "a😀 b"),
        ('{"result": "line\\nnext", "x', "line\nnext"),
        ('{"reason": "no', ""),
        ("", ""),
    ],
)
def test_the_text_so_far(written, text):
    assert result_so_far(written) == text
