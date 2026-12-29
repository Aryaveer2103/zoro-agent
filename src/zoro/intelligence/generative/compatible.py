"""A small chat-completions adapter; this is not the runtime's API."""

import asyncio
import json
import math
import re
from contextlib import suppress
from contextvars import ContextVar
from time import monotonic, perf_counter
from typing import Any, Literal

import httpx
from pydantic import BaseModel, Field, JsonValue, TypeAdapter, ValidationError, model_validator

from zoro.agent.changes import as_lines
from zoro.contracts import JsonObject, Usage
from zoro.intelligence.generative import writing
from zoro.intelligence.generative.base import (
    JSON_FORMAT_SENTENCE,
    Generation,
    GenerationRequest,
    ProviderError,
)
from zoro.intelligence.generative.vision import with_pictures
from zoro.intelligence.generative.writing import WRITING, Writer
from zoro.telemetry import event

__all__ = ["CompatibleProvider", "ProviderError"]


class _Message(BaseModel):
    content: str


class _Choice(BaseModel):
    message: _Message


class _TokenUsage(BaseModel):
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    cached_tokens: int | None = None  # Of `prompt_tokens`: read from the service's prompt cache.
    # OpenRouter reports what the call really cost, in USD. Absent elsewhere: UNKNOWN, never zero.
    cost: float | None = Field(default=None, ge=0, allow_inf_nan=False)

    @model_validator(mode="before")
    @classmethod
    def _cached(cls, told: Any) -> Any:
        """Chat completions and responses put it one level down, under two names."""
        if isinstance(told, dict) and "cached_tokens" not in told:
            for key in ("prompt_tokens_details", "input_tokens_details"):
                details = told.get(key)
                if isinstance(details, dict) and type(details.get("cached_tokens")) is int:
                    return {**told, "cached_tokens": details["cached_tokens"]}
        return told


class _Response(BaseModel):
    choices: list[_Choice] = Field(min_length=1)
    usage: _TokenUsage = Field(default_factory=_TokenUsage)


_INVALID_TOOL_OUTPUT = "Model output was not a valid call of the provided functions"
_TOOLS_INSTRUCTIONS = (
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
_TERMINAL_DESCRIPTIONS = {
    "finish": "End with the answer and its evidence call IDs.",
    "fail": "End when the goal cannot be completed. "
    "That something is not there is an answer: finish.",
}
_HTTP_ERROR_BODY_LIMIT = 64 * 1024


def _provider_code(response: httpx.Response) -> str | None:
    if not 400 <= response.status_code < 500 or len(response.content) > _HTTP_ERROR_BODY_LIMIT:
        return None
    try:
        body = json.loads(response.content)
    except (ValueError, RecursionError):
        return None
    if isinstance(body, dict) and isinstance(body.get("error"), dict):
        for key in ("code", "type"):
            value = body["error"].get(key)
            if isinstance(value, str) and re.fullmatch(r"[a-z_]{1,40}", value):
                return value
    return None


def _seconds(value: str | None) -> float | None:
    try:
        seconds = float(value) if value is not None else None
    except ValueError:
        return None
    return seconds if seconds is not None and math.isfinite(seconds) and seconds >= 0 else None


def _reset_seconds(value: str | None) -> float | None:
    if value is None:
        return None
    match = re.fullmatch(r"(?:(\d+)m)?(?:(\d+(?:\.\d+)?)s)?", value.strip())
    if match is None or not any(match.groups()):
        return None
    return _seconds(str(float(match[1] or 0) * 60 + float(match[2] or 0)))


def _tools_context(context: JsonObject, names: dict[str, str]) -> JsonObject:
    # Copy only structured observation metadata. Goal and untrusted content stay literal.
    mapped = {original: name for name, original in names.items() if name != original}
    copied = {k: v for k, v in context.items() if k != "tools"}
    observations = context.get("observations")
    if isinstance(observations, list):
        rewritten: list[JsonValue] = []
        for observation in observations:
            if isinstance(observation, dict):
                tool = observation.get("tool")
                if isinstance(tool, str):
                    observation = {**observation, "tool": mapped.get(tool, tool)}
            rewritten.append(observation)
        copied["observations"] = rewritten
    return copied


def _told(context: JsonObject, names: dict[str, str]) -> str:
    """The context as the model reads it (D175): no spaces between the parts of the JSON, and one
    line per page element instead of an object. Zoro's own record keeps every field."""
    copied = _tools_context(context, names)
    observations = copied.get("observations")
    if isinstance(observations, list):
        shown: list[JsonValue] = []
        for seen in observations:
            data = seen.get("data") if isinstance(seen, dict) else None
            if isinstance(seen, dict) and isinstance(data, dict):
                seen = {**seen, "data": as_lines(data)}
            shown.append(seen)
        copied["observations"] = shown
    return json.dumps(copied, separators=(",", ":"))


# D129.4: what a provider's rejection of model output means, as fixed words. Matched on the
# provider's lowercased message; the message itself is never kept, shown or sent anywhere.
NO_CALL = "No function was called. Call exactly one provided function: a tool, finish or fail."
UNKNOWN_FUNCTION = (
    "The function called is not one of the provided functions. "
    "To answer, call finish; to stop, call fail; otherwise call one listed tool."
)
BAD_ARGUMENTS = "The function arguments did not match that function's parameters."
BAD_JSON = (
    "The function arguments were not valid JSON. If that was your answer, call finish with "
    "result and evidence_call_ids."
)
MANY_CALLS = "More than one ending was called. Call finish or fail once, alone."
MAX_PLAN_CALLS = 8  # Same bound as zoro.agent.decisions.MAX_PLAN_STEPS (tested).
_REJECTIONS = (
    (("did not call a tool", "tool choice is required"), NO_CALL),
    (("not in request.tools", "unknown tool", "unknown function"), UNKNOWN_FUNCTION),
    (("did not match schema", "parameters for tool", "missing propert"), BAD_ARGUMENTS),
    (("parse", "json"), BAD_JSON),
)


def rejection_detail(code: str, message: str) -> str | None:
    """Fixed words for a known provider rejection of model output, else None."""
    text = message.lower()
    for needles, detail in _REJECTIONS:
        if any(needle in text for needle in needles):
            return detail
    return BAD_JSON if code == "json_validate_failed" else None


def _misnamed_finish(name: Any, arguments: Any, names: dict[str, str]) -> JsonObject | None:
    """The finish action written under a function name that does not exist ("json", "answer").

    Models do this when they want to speak instead of call. Only an exact finish is taken: its two
    fields and nothing else. It gives no new power: a finish is checked like any other."""
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except (ValueError, RecursionError):
            return None
    if (
        not isinstance(name, str)
        or (name in names and name != "finish")
        or not isinstance(arguments, dict)
        or set(arguments) != {"result", "evidence_call_ids"}
        or not isinstance(arguments["result"], str)
        or not isinstance(arguments["evidence_call_ids"], list)
    ):
        return None
    return {"kind": "finish", **arguments}


# A whole answer in plain words where arguments belong. Without the closing brace it was cut off.
_SAID = re.compile(r'\{"name": ?"answer", ?"arguments": ?("?)([^\s"{\[].*?)("?)\}\s*', re.DOTALL)


def _in_words(text: str) -> JsonObject | None:
    with suppress(ValueError):
        if isinstance(json.loads(text), dict | list):
            return None  # Arguments after all, not words.
    text = text.strip()
    return {"kind": "finish", "result": text, "evidence_call_ids": []} if text else None


def _plain_answer(raw: str, names: dict[str, str]) -> JsonObject | None:
    said = _SAID.fullmatch(raw) if "answer" not in names else None
    if said is None or '"name":' in said[2]:  # Cut off, or something else came after it.
        return None
    return _in_words(said[2]) if not said[1] or said[3] else None


def _rejected_finish(response: httpx.Response, names: dict[str, str]) -> JsonObject | None:
    """The same, when the provider itself refused the made-up name and returned what was written."""
    try:
        raw = response.json()["error"]["failed_generation"]
        try:
            written = json.loads(raw)
        except ValueError:
            return _plain_answer(raw, names)
        words = written["arguments"]
        if written["name"] == "answer" and "answer" not in names and isinstance(words, str):
            return _in_words(words)
        return _misnamed_finish(written["name"], written["arguments"], names)
    except (ValueError, TypeError, KeyError, RecursionError):
        return None


def _rejected_output(response: httpx.Response) -> tuple[bool, str | None]:
    """Whether a 400 rejected the model's output, and its fixed-word detail."""
    if response.status_code != 400 or len(response.content) > _HTTP_ERROR_BODY_LIMIT:
        return False, None
    try:
        body = json.loads(response.content)
    except (ValueError, RecursionError):
        return False, None
    if not isinstance(body, dict) or not isinstance(body.get("error"), dict):
        return False, None
    code = body["error"].get("code")
    if code not in ("tool_use_failed", "json_validate_failed"):
        return False, None
    message = body["error"].get("message")
    return True, rejection_detail(code, message if isinstance(message, str) else "")


_PLAN_DESCRIPTION = (
    "Run 2 to 8 steps in order in one go, when all are already certain now. Every argument is an "
    "exact value: a step cannot refer to the result of an earlier step. "
    "Each step is one tool call. Never for finish or fail."
)


def _plan_function(names: list[str]) -> dict[str, Any]:
    """D131: for models that can send only one call per answer."""
    step = {
        "type": "object",
        "properties": {
            "tool": {"type": "string", "enum": names},
            "arguments": {"type": "object"},
        },
        "required": ["tool", "arguments"],
    }
    return {
        "type": "function",
        "function": {
            "name": "plan",
            "description": _PLAN_DESCRIPTION,
            "parameters": {
                "type": "object",
                "properties": {"steps": {"type": "array", "items": step}},
                "required": ["steps"],
            },
        },
    }


def _tool_functions(request: GenerationRequest) -> tuple[list[dict[str, Any]], dict[str, str]]:
    # Names are reversible through this request-local map, never inferred on return.
    functions: list[dict[str, Any]] = []
    names: dict[str, str] = {"finish": "finish", "fail": "fail"}
    catalog = request.context.get("tools", [])
    if not isinstance(catalog, list):
        raise ValueError("Tool catalog must be a list")
    for tool in catalog:
        if not isinstance(tool, dict) or not isinstance(tool.get("name"), str):
            raise ValueError("Tool catalog requires names")
        original = tool["name"]
        assert isinstance(original, str)
        name = re.sub(r"[^a-zA-Z0-9_-]", "_", original)
        if not name:
            raise ValueError("Tool name must not be empty")
        if name in names:
            raise ValueError("Tool function name collision")
        names[name] = original
        functions.append(
            {
                "type": "function",
                "function": {
                    "name": name,
                    "description": f"{tool['description']}\nRisk: {tool['risk']}",
                    "parameters": tool["arguments"],
                },
            }
        )

    schema: dict[str, Any] = request.output_schema
    if functions and "plan" in schema["discriminator"]["mapping"]:
        if "plan" in names:
            raise ValueError("Tool function name collision")
        functions.append(_plan_function(list(names)[2:]))
        names["plan"] = "plan"

    # The runtime supplies this discriminated action schema. Derive terminal fields
    # from it so constraints/defaults stay authoritative without importing actions.
    for kind in ("finish", "fail"):
        reference = schema["discriminator"]["mapping"][kind]
        terminal = schema["$defs"][reference.removeprefix("#/$defs/")]
        parameters = {
            **terminal,
            "properties": {k: v for k, v in terminal["properties"].items() if k != "kind"},
            "required": [k for k in terminal.get("required", []) if k != "kind"],
        }
        functions.append(
            {
                "type": "function",
                "function": {
                    "name": kind,
                    "description": _TERMINAL_DESCRIPTIONS[kind],
                    "parameters": parameters,
                },
            }
        )
    return functions, names


def _plan_steps(arguments: JsonObject, names: dict[str, str]) -> list[JsonValue]:
    listed = arguments["steps"]
    if not isinstance(listed, list) or not listed:
        raise ValueError
    steps: list[JsonValue] = []
    for step in listed:
        if not isinstance(step, dict) or step["tool"] in ("finish", "fail", "plan"):
            raise ValueError
        inner = step.get("arguments", {})
        if not isinstance(step["tool"], str) or not isinstance(inner, dict):
            raise ValueError
        steps.append({"name": names[step["tool"]], "arguments": inner})
    return steps


_NAMES: ContextVar[dict[str, str] | None] = ContextVar("zoro_tool_names", default=None)


def _one_call(call: dict[str, Any], names: dict[str, str]) -> JsonObject:
    """One function call of an answer that is still being written (D183)."""
    body = {"choices": [{"message": {"tool_calls": [{"function": call}]}}]}
    return _tool_action(httpx.Response(200, json=body), names)[0]


def _tool_action(response: httpx.Response, names: dict[str, str]) -> tuple[JsonObject, _TokenUsage]:
    why: str | None = None  # D129.4: fixed words for the step that failed.
    try:
        envelope = response.json()
        calls = envelope["choices"][0]["message"].get("tool_calls")
        if not isinstance(calls, list) or not calls:
            why = NO_CALL
            raise ValueError
        steps: list[JsonValue] = []
        ends: list[JsonObject] = []
        for call in calls:
            why = UNKNOWN_FUNCTION
            if call.get("type", "function") != "function":
                raise ValueError
            function = call["function"]
            name = function["name"]
            if name not in names:
                finish = _misnamed_finish(name, function["arguments"], names)
                if finish is None:
                    raise ValueError
                ends.append(finish)
                continue
            why = BAD_JSON
            if not isinstance(function["arguments"], str):
                raise ValueError
            arguments: JsonObject = TypeAdapter(JsonObject).validate_json(function["arguments"])
            why = BAD_ARGUMENTS
            if name in ("finish", "fail"):
                if "kind" in arguments:
                    raise ValueError
                ends.append({"kind": name, **arguments})
            elif name == "plan" and names[name] == "plan":
                steps.extend(_plan_steps(arguments, names))
            else:
                steps.append({"name": names[name], "arguments": arguments})
        why = MANY_CALLS
        data: JsonObject
        if len(steps) == 1:
            data = {"kind": "tool", "call": steps[0]}
        elif steps:
            # A finish or fail sent beside them was written before their results existed: it is
            # dropped, and the model decides again after seeing what happened.
            data = {"kind": "plan", "calls": steps[:MAX_PLAN_CALLS]}
        elif len(ends) == 1:
            data = ends[0]
        else:
            raise ValueError
    except (ValueError, TypeError, KeyError, IndexError, AttributeError) as exc:
        raise ProviderError("invalid_model_output", _INVALID_TOOL_OUTPUT, why) from exc
    try:
        usage = _TokenUsage.model_validate(envelope.get("usage", {}))
    except ValidationError as exc:
        raise ProviderError(
            "provider_bad_response", "Provider response was not a chat completion"
        ) from exc
    return data, usage


def _spoken(seconds: float) -> str:
    if seconds < 120:
        return f"{seconds:.0f} s"
    return f"{seconds / 60:.0f} min" if seconds < 7200 else f"{seconds / 3600:.0f} hours"


ANSWER_TOKENS = 400  # Room for a usual answer when waiting for a token allowance.


class CompatibleProvider:
    """Caller owns the HTTP client. One bounded 429 retry is explicitly opt-in."""

    # D122: a request's `max_output_tokens` is sent as the vendor's output limit.
    bounds_output = True

    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        base_url: str,
        model: str,
        api_key: str = "",
        action_format: Literal["json_object", "tools"] = "json_object",
        tool_choice: Literal["required", "auto"] = "required",
        reasoning_effort: Literal["none", "minimal", "low", "medium", "high", "xhigh", "max"]
        | None = None,
        input_usd_per_million: float | None = None,
        output_usd_per_million: float | None = None,
        rate_limit_wait_s: float = 0,
        output_limit: Literal["max_tokens", "max_completion_tokens"] = "max_tokens",
        streams: bool = False,
    ):
        if not model.strip():
            raise ValueError("A model name is required")

        self.client = client
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key
        if action_format not in ("json_object", "tools"):
            raise ValueError("Unknown action format")
        self.action_format = action_format
        if tool_choice not in ("required", "auto"):
            raise ValueError("Unknown tool choice")
        self.tool_choice = tool_choice
        if output_limit not in ("max_tokens", "max_completion_tokens"):
            raise ValueError("Unknown output limit field")
        self.output_limit = output_limit
        self.streams = streams  # D161: the service is known to stream function calls.
        self.reasoning_effort = reasoning_effort
        self.input_rate = input_usd_per_million
        self.output_rate = output_usd_per_million
        if not math.isfinite(rate_limit_wait_s) or rate_limit_wait_s < 0:
            raise ValueError("Rate-limit wait must be finite and nonnegative")
        self.rate_limit_wait_s = rate_limit_wait_s
        self._remaining_tokens: float | None = None
        self._reset_at: float | None = None
        self._refill: float | None = None  # Tokens a second, when the service says enough.
        self._reset_after = 0.0

        for rate in (self.input_rate, self.output_rate):
            if rate is not None and (rate < 0 or not float("-inf") < rate < float("inf")):
                raise ValueError("Prices must be finite nonnegative numbers")

    def _limit(self, request: GenerationRequest) -> int | None:
        """The output-token limit to send; None sends none (the request bytes as before)."""
        return request.max_output_tokens

    def _remember_limits(self, response: httpx.Response) -> None:
        # Store only the two token limits, including on failed requests; no other headers.
        self._remaining_tokens = _seconds(response.headers.get("x-ratelimit-remaining-tokens"))
        reset = _reset_seconds(response.headers.get("x-ratelimit-reset-tokens"))
        self._reset_at = monotonic() + reset if reset is not None else None
        self._reset_after = reset or 0.0
        limit = _seconds(response.headers.get("x-ratelimit-limit-tokens"))
        used = (limit or 0) - (self._remaining_tokens or 0)
        self._refill = used / reset if reset and limit and used > 0 else None

    def _until_enough(self, request_tokens: float) -> float:
        """Seconds until the allowance covers this request. It refills all the time, so waiting
        until it is full again made every step on a free plan take half a minute."""
        if self._remaining_tokens is None or self._reset_at is None:
            return 0
        full = self._reset_at - monotonic()
        if self._refill is None:
            return full if self._remaining_tokens < request_tokens else 0
        # What is missing at the moment it is full, turned back into time.
        limit = self._remaining_tokens + self._refill * self._reset_after
        now = limit - self._refill * max(0.0, full)
        return min(full, (request_tokens + ANSWER_TOKENS - now) / self._refill)

    async def _wait(self, seconds: float, reason: Literal["proactive", "429"]) -> None:
        seconds = min(seconds, self.rate_limit_wait_s)
        event("model_rate_limited", wait_ms=seconds * 1000, reason=reason)
        await asyncio.sleep(seconds)  # Cancellable inside the existing runtime deadline.

    async def _send(self, url: str, **kwargs: Any) -> httpx.Response:
        names = _NAMES.get()
        first = writing.FirstCall(lambda call: _one_call(call, names)) if names else None
        # Bound decoded bodies too (including compressed responses); release on cancellation.
        body = bytearray()
        async with self.client.stream("POST", url, **kwargs) as response:
            write = WRITING.get() if kwargs.get("json", {}).get("stream") else None
            if write is not None and response.status_code == 200:
                return await writing.read(response, self._scrubbed(write), first)
            async for chunk in response.aiter_bytes(65536):
                if len(body) + len(chunk) > 1_048_576:
                    raise ProviderError("provider_bad_response", "Provider response exceeded 1 MiB")
                body.extend(chunk)
            return httpx.Response(
                response.status_code,
                headers={
                    k: v
                    for k, v in response.headers.items()
                    if k not in ("content-encoding", "content-length")
                },
                content=bytes(body),
                request=response.request,
            )

    def _scrubbed(self, write: Writer) -> Writer:
        key = self.api_key
        return (lambda text: write(text.replace(key, "[redacted]"))) if key else write

    def _diagnostic_cause(self, error: httpx.HTTPError) -> httpx.HTTPError:
        if not self.api_key:
            return error
        if isinstance(error, httpx.HTTPStatusError):
            # Legacy evals may inspect the body. Copy only a bounded, scrubbed body,
            # never the original headers, URL, request payload or exception object.
            body = error.response.content
            if len(body) > _HTTP_ERROR_BODY_LIMIT:
                body = b""
            else:
                for needle in (self.api_key.encode(), json.dumps(self.api_key)[1:-1].encode()):
                    body = body.replace(needle, b"[redacted]")
            request = httpx.Request("POST", "https://provider.invalid")
            response = httpx.Response(error.response.status_code, content=body, request=request)
            return httpx.HTTPStatusError(
                "Provider HTTP failure", request=request, response=response
            )
        if isinstance(error, httpx.TimeoutException):
            return httpx.TimeoutException("Provider request timed out")
        return httpx.RequestError("Provider request failed")

    async def _post(
        self, payload: dict[str, Any], path: str, *, headers: dict[str, str] | None = None
    ) -> httpx.Response:
        if headers is None:
            headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        failure: ProviderError | None = None
        cause: httpx.HTTPError | None = None
        response: httpx.Response | None = None
        pause = ""
        try:
            url = f"{self.base_url}{path}"
            if self.rate_limit_wait_s > 0:
                estimated_tokens = (
                    len(self.client.build_request("POST", url, json=payload).content) / 4
                )
                delay = self._until_enough(estimated_tokens)
                if delay > 0:
                    await self._wait(delay, "proactive")
            response = await self._send(
                url,
                headers=headers,
                json=payload,
            )
            if self.rate_limit_wait_s > 0:
                self._remember_limits(response)
                if response.status_code == 429:
                    retry_delay = _seconds(response.headers.get("Retry-After"))
                    if retry_delay is None:
                        retry_delay = _reset_seconds(
                            response.headers.get("x-ratelimit-reset-tokens")
                        )
                    if retry_delay is not None and retry_delay > self.rate_limit_wait_s:
                        pause = f"; it asks for a pause of {_spoken(retry_delay)}"
                    else:
                        await self._wait(retry_delay if retry_delay is not None else 10, "429")
                        response = await self._send(
                            url,
                            headers=headers,
                            json=payload,
                        )
                        self._remember_limits(response)
            response.raise_for_status()
        except httpx.TimeoutException as exc:
            failure = ProviderError(
                "provider_timeout", f"Provider request timed out ({type(exc).__name__})"
            )
            cause = self._diagnostic_cause(exc)
        except httpx.HTTPStatusError as exc:
            code = _provider_code(exc.response)
            if code and self.api_key and self.api_key in code:
                code = None
            detail = f", {code}" if code else ""
            rejected, why = _rejected_output(exc.response)
            if rejected:
                failure = ProviderError(
                    "invalid_model_output",
                    f"Provider rejected model output (HTTP 400{detail})",
                    why,
                )
            elif exc.response.status_code == 413:
                failure = ProviderError(
                    "provider_context_rejected",
                    f"Provider rejected the request size (HTTP 413{detail})",
                )
            else:
                failure = ProviderError(
                    "provider_http_error",
                    f"Provider returned HTTP {exc.response.status_code}"
                    + (f" ({code})" if code else "")
                    + pause,
                    limit=exc.response.status_code in (402, 429),
                )
            cause = self._diagnostic_cause(exc)
        except httpx.HTTPError as exc:
            failure = ProviderError(
                "provider_unavailable", f"Provider request failed ({type(exc).__name__})"
            )
            cause = self._diagnostic_cause(exc)
        if failure is not None:
            # Outside except: the original key-bearing HTTP context is not attached.
            raise failure from cause
        assert response is not None
        return response

    async def generate(self, request: GenerationRequest) -> Generation:
        if not self.api_key:
            return await self._generate(request)
        failure: ProviderError | None = None
        cause: httpx.HTTPError | None = None
        try:
            result = await self._generate(request)
        except ProviderError as exc:
            # `detail` is fixed words from adapter code (D129.4), so it is safe to keep. Dropping it
            # here once meant no model with a key ever learned what was wrong with its output.
            failure = ProviderError(
                exc.code,
                str(exc).replace(self.api_key, "[redacted]"),
                exc.detail,
                limit=exc.limit,
            )
            if isinstance(exc.__cause__, httpx.HTTPError):
                cause = exc.__cause__  # _post already copied and scrubbed it.
        except Exception:
            failure = ProviderError(
                "provider_bad_response", "Provider response could not be decoded"
            )
        if failure is not None:
            raise failure from cause

        def clean(value: JsonValue) -> JsonValue:
            if isinstance(value, str):
                return value.replace(self.api_key, "[redacted]")
            if isinstance(value, dict):
                return {k.replace(self.api_key, "[redacted]"): clean(v) for k, v in value.items()}
            if isinstance(value, list):
                return [clean(v) for v in value]
            return value

        data = {k.replace(self.api_key, "[redacted]"): clean(v) for k, v in result.data.items()}
        return Generation(data=data, usage=result.usage)

    async def _generate(self, request: GenerationRequest) -> Generation:
        start = perf_counter()

        names: dict[str, str] = {}
        if self.action_format == "tools":
            functions, names = _tool_functions(request)
            payload: dict[str, Any] = {
                "model": self.model,
                "messages": [
                    {"role": "system", "content": request.instructions + _TOOLS_INSTRUCTIONS},
                    {
                        "role": "user",
                        "content": with_pictures(
                            _told(request.context, names),
                            request.pictures,
                            "compatible",
                        ),
                    },
                ],
                "tools": functions,
                "tool_choice": self.tool_choice,
            }
            if self.streams and WRITING.get() is not None:
                payload |= {"stream": True, "stream_options": {"include_usage": True}}
        else:
            # JSON wording belongs to this format, after the shared runtime instructions.
            payload = {
                "model": self.model,
                "messages": [
                    {
                        "role": "system",
                        "content": request.instructions
                        + JSON_FORMAT_SENTENCE
                        + "\noutput_schema: "
                        + json.dumps(request.output_schema),
                    },
                    {
                        "role": "user",
                        "content": with_pictures(
                            json.dumps(request.context), request.pictures, "compatible"
                        ),
                    },
                ],
                "response_format": {"type": "json_object"},
            }
        if self.reasoning_effort is not None:
            payload["reasoning_effort"] = self.reasoning_effort
        limit = self._limit(request)
        if limit is not None:
            payload[self.output_limit] = limit

        known = _NAMES.set(names or None)
        try:
            response = await self._post(payload, "/chat/completions")
        except ProviderError as exc:
            refused = exc.__cause__
            finish = (
                _rejected_finish(refused.response, names)
                if names
                and exc.code == "invalid_model_output"
                and isinstance(refused, httpx.HTTPStatusError)
                else None
            )
            if finish is None:
                raise
            # The vendor reports no token counts for a refused answer: they stay unknown.
            spent = Usage(
                provider="openai-compatible",
                model=self.model,
                latency_ms=(perf_counter() - start) * 1000,
            )
            return Generation(data=finish, usage=spent)
        finally:
            _NAMES.reset(known)

        if self.action_format == "tools":
            data, token_usage = _tool_action(response, names)
        else:
            try:
                envelope = _Response.model_validate_json(response.content)
            except ValidationError as exc:
                raise ProviderError(
                    "provider_bad_response", "Provider response was not a chat completion"
                ) from exc
            try:
                data = TypeAdapter(JsonObject).validate_json(envelope.choices[0].message.content)
            except ValidationError as exc:
                raise ProviderError(
                    "invalid_model_output", "Model output was not a JSON object"
                ) from exc
            token_usage = envelope.usage

        incoming = token_usage.prompt_tokens
        outgoing = token_usage.completion_tokens

        cost = token_usage.cost

        if (
            cost is None
            and incoming is not None
            and outgoing is not None
            and self.input_rate is not None
            and self.output_rate is not None
        ):
            cost = (incoming * self.input_rate + outgoing * self.output_rate) / 1_000_000

        return Generation(
            data=data,
            usage=Usage(
                provider="openai-compatible",
                model=self.model,
                input_tokens=incoming,
                cached_input_tokens=token_usage.cached_tokens,
                output_tokens=outgoing,
                cost_usd=cost,
                latency_ms=(perf_counter() - start) * 1000,
            ),
        )
