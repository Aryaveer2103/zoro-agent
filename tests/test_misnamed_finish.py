"""D144: a finish written under a made-up function name is still that finish, and nothing more."""

import json

import httpx
import pytest

from zoro.intelligence.generative.compatible import _misnamed_finish, _rejected_finish

NAMES = {"finish": "finish", "fail": "fail", "plan": "plan", "browser_click": "browser.click"}
DONE = {"result": "Batch: K-17", "evidence_call_ids": ["a1"]}


def refused(name, arguments):
    written = json.dumps({"name": name, "arguments": arguments})
    body = {"error": {"code": "tool_use_failed", "message": "x", "failed_generation": written}}
    return httpx.Response(400, json=body)


@pytest.mark.parametrize("name", ["json", "answer", "finish"])
def test_an_exact_finish_is_taken_whatever_it_was_called(name):
    assert _misnamed_finish(name, DONE, NAMES) == {"kind": "finish", **DONE}
    assert _misnamed_finish(name, json.dumps(DONE), NAMES) == {"kind": "finish", **DONE}
    assert _rejected_finish(refused(name, DONE), NAMES) == {"kind": "finish", **DONE}


@pytest.mark.parametrize(
    ("name", "arguments"),
    [
        ("browser_click", DONE),  # A real tool keeps its meaning.
        ("json", {**DONE, "url": "http://x.test"}),
        ("json", {"result": "done"}),
        ("json", {"element_id": "e1"}),
        ("json", {"result": 5, "evidence_call_ids": []}),
        ("json", {"result": "x", "evidence_call_ids": "a1"}),
        ("json", "The batch is K-17"),
        (None, DONE),
    ],
)
def test_anything_else_stays_refused(name, arguments):
    assert _misnamed_finish(name, arguments, NAMES) is None
    assert _rejected_finish(refused(name, arguments), NAMES) is None


@pytest.mark.parametrize("body", [b"", b"[]", b'{"error": "x"}', b'{"error": {}}'])
def test_a_broken_refusal_is_not_an_answer(body):
    assert _rejected_finish(httpx.Response(400, content=body), NAMES) is None


def said(raw, names=NAMES):
    return _rejected_finish(httpx.Response(400, json={"error": {"failed_generation": raw}}), names)


def test_an_answer_in_plain_words_is_an_answer_without_evidence():
    raw = '{"name": "answer", "arguments": Sure! 1. **Boil** it.\n2. Wait "six" minutes.}'
    text = 'Sure! 1. **Boil** it.\n2. Wait "six" minutes.'
    assert said(raw) == {"kind": "finish", "result": text, "evidence_call_ids": []}
    assert said('{"name": "answer", "arguments": It is Canberra."}')["result"] == "It is Canberra."


@pytest.mark.parametrize(
    "raw",
    [
        "",
        '{"name": "answer", "arguments": It was cut off here',
        '{"name": "answer", "arguments": {"tool": "x", broken}',
        '{"name": "answer", "arguments": [1, broken}',
        '{"name": "web_open", "arguments": go there}',
        '{"name": "answer", "arguments": }',
        '{"name": "answer", "arguments": "The set is {a, b}',
        '{"name": "answer", "arguments": "one"}, {"name": "browser_click", "arguments": "x"}',
    ],
)
def test_other_text_stays_refused(raw):
    assert said(raw) is None


def test_a_real_tool_called_answer_is_never_read_as_words():
    assert said('{"name": "answer", "arguments": hello}', {**NAMES, "answer": "x.answer"}) is None


def test_an_answer_in_valid_json_is_decoded():
    raw = json.dumps({"name": "answer", "arguments": 'One\ntwo "quoted" café'})
    assert said(raw)["result"] == 'One\ntwo "quoted" café'
    assert said('{"name": "answer", "arguments": "42"}')["result"] == "42"
