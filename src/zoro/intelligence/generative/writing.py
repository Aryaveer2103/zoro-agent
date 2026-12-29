"""The answer while the model is still writing it (D161).

Only the shell sets `WRITING`, for one task, when somebody listens or looks. A provider that can
stream then sends the text of a `finish` as it grows. Nothing is decided from it: the runtime sees
only the complete, checked answer, as before."""

import json
import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from typing import Any

import httpx

from zoro.contracts import JsonObject
from zoro.intelligence.generative.base import ProviderError

Writer = Callable[[str], None]
WRITING: ContextVar[Writer | None] = ContextVar("zoro_writing", default=None)
# D183: set by the runtime for one call. A provider that streams gives it the first complete tool
# call, decoded as usual, while the model still writes. The runtime may start it, only if it reads.
FIRST_STEP: ContextVar[Callable[[JsonObject], None] | None] = ContextVar(
    "zoro_first_step", default=None
)
MAX_STREAM = 1_048_576


@contextmanager
def not_an_answer() -> Iterator[None]:
    """For a model call inside a task that is not Zoro's own answer (the write check)."""
    token = WRITING.set(None)
    try:
        yield
    finally:
        WRITING.reset(token)


_RESULT = re.compile(
    r'\s*\{\s*(?:"evidence_call_ids"\s*:\s*\[[^\]]*\]\s*,\s*)?"result"\s*:\s*"((?:[^"\\]|\\.)*)',
    re.DOTALL,
)
_HALF_ESCAPE = re.compile(r"\\u[0-9a-fA-F]{0,3}$")
_HIGH = re.compile(r"\\u[dD][89abAB][0-9a-fA-F]{2}$")


def result_so_far(arguments: str) -> str:
    """The `result` text of a half-written finish; empty until it has begun."""
    found = _RESULT.match(arguments)
    if found is None:
        return ""
    text = _HIGH.sub("", _HALF_ESCAPE.sub("", found[1]))
    try:
        return str(json.loads(f'"{text}"', strict=False))
    except ValueError:
        return ""


_STEPS = re.compile(r'\s*\{\s*"steps"\s*:\s*\[\s*(?=\{)')


def first_of_plan(arguments: str) -> str | None:
    """A half-written plan with only its first step, once that step is complete."""
    found = _STEPS.match(arguments)
    if found is None:
        return None
    try:
        _, end = json.JSONDecoder().raw_decode(arguments, found.end())
    except ValueError:
        return None
    return arguments[:end] + "]}"


class FirstCall:
    """Watches the first function call of one streamed answer and tells of it once."""

    def __init__(self, decode: Callable[[dict[str, Any]], JsonObject]):
        self._decode, self._tell = decode, FIRST_STEP.get()

    def look(self, name: str, arguments: str, *, complete: bool) -> None:
        if self._tell is None:
            return
        if name in ("finish", "fail") or len(arguments) > MAX_STREAM:
            self._tell = None
            return
        if not complete:
            part = first_of_plan(arguments) if name == "plan" else None
            if part is None:
                return
            arguments = part
        tell, self._tell = self._tell, None
        with suppress(ProviderError):  # The whole answer is judged as always.
            tell(self._decode({"name": name, "arguments": arguments}))


class ChatStream:
    """Puts a streamed chat completion together again, as if it had come in one piece."""

    def __init__(self, write: Writer, first: FirstCall | None = None, finish: str = "finish"):
        self._write, self._first, self._finish = write, first, finish
        self._calls: dict[int, dict[str, Any]] = {}
        self._content = ""
        self._usage: Any = None
        self._ended = False
        self._shown = ""
        self.error: dict[str, Any] | None = None

    def line(self, line: str) -> None:
        if not line.startswith("data:"):
            return
        data = line[5:].strip()
        if data == "[DONE]":
            self._ended = True
            return
        try:
            event = json.loads(data)
        except (ValueError, RecursionError):
            return
        if not isinstance(event, dict):
            return
        if isinstance(event.get("error"), dict):
            self.error = event["error"]
            return
        # Groq reports usage in its own field of the last chunk.
        extra = event.get("x_groq")
        usage = event.get("usage") or (extra.get("usage") if isinstance(extra, dict) else None)
        self._usage = usage or self._usage
        choices = event.get("choices")
        first = choices[0] if isinstance(choices, list) and choices else None
        if not isinstance(first, dict):
            return
        self._ended = self._ended or bool(first.get("finish_reason"))
        delta = first.get("delta")
        if isinstance(delta, dict):
            self._delta(delta)

    def _delta(self, delta: dict[str, Any]) -> None:
        if isinstance(delta.get("content"), str):
            self._content += delta["content"]
        listed = delta.get("tool_calls")
        for piece in listed if isinstance(listed, list) else ():
            if not isinstance(piece, dict):
                continue
            index = piece.get("index")
            call = self._calls.setdefault(
                index if isinstance(index, int) else len(self._calls), {"name": "", "arguments": ""}
            )
            function = piece.get("function")
            for key in ("name", "arguments"):
                value = function.get(key) if isinstance(function, dict) else None
                if isinstance(value, str):
                    call[key] += value
        if set(self._calls) == {0} and self._calls[0]["name"] == self._finish:
            self._show(result_so_far(self._calls[0]["arguments"]))
        elif self._first is not None and 0 in self._calls:
            call = self._calls[0]
            self._first.look(call["name"], call["arguments"], complete=len(self._calls) > 1)

    def _show(self, text: str) -> None:
        if len(text) > len(self._shown):
            self._shown = text
            self._write(text)

    def completion(self) -> dict[str, Any]:
        if not self._ended:
            raise ProviderError("provider_unavailable", "The answer was interrupted")
        calls = [
            {"type": "function", "function": self._calls[index]} for index in sorted(self._calls)
        ]
        message = {"role": "assistant", "content": self._content or None, "tool_calls": calls}
        return {"choices": [{"message": message}], "usage": self._usage or {}}


async def read(
    response: httpx.Response, write: Writer, first: FirstCall | None = None
) -> httpx.Response:
    """A streamed answer as the one response the adapter already understands."""
    stream, size = ChatStream(write, first), 0
    async for line in response.aiter_lines():
        size += len(line)
        if size > MAX_STREAM:
            raise ProviderError("provider_bad_response", "Provider response exceeded 1 MiB")
        stream.line(line)
        if stream.error is not None:
            code = stream.error.get("status_code") or stream.error.get("code")
            status = code if isinstance(code, int) and 400 <= code <= 599 else 400
            return _whole(response, status, {"error": stream.error})
    return _whole(response, 200, stream.completion())


def _whole(response: httpx.Response, status: int, body: dict[str, Any]) -> httpx.Response:
    kept = {k: v for k, v in response.headers.items() if k.startswith(("x-ratelimit", "retry"))}
    return httpx.Response(status, headers=kept, json=body, request=response.request)
