"""Native wire protocols. Model output is still validated by the existing typed runtime."""

import json
from time import perf_counter
from typing import Any

import httpx
from pydantic import ValidationError

from zoro.contracts import Usage
from zoro.intelligence.generative.base import Generation, GenerationRequest, ProviderError
from zoro.intelligence.generative.compatible import (
    _TOOLS_INSTRUCTIONS,
    CompatibleProvider,
    _told,
    _tool_action,
    _tool_functions,
)
from zoro.intelligence.generative.vision import with_pictures


class _NativeProvider(CompatibleProvider):
    protocol: str

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        kwargs.setdefault("action_format", "tools")
        super().__init__(*args, **kwargs)

    def payload(
        self, request: GenerationRequest, functions: list[dict[str, Any]], names: dict[str, str]
    ) -> dict[str, Any]:
        raise NotImplementedError

    def completion(self, body: Any) -> dict[str, Any]:
        raise NotImplementedError

    async def generate(self, request: GenerationRequest) -> Generation:
        failure: tuple[str, str, str | None] | None = None
        limit = False
        try:
            result = await self._generate(request)
        except ProviderError as exc:
            message = str(exc).replace(self.api_key, "[redacted]") if self.api_key else str(exc)
            failure, limit = (exc.code, message, exc.detail), exc.limit
        except Exception:
            failure = ("provider_bad_response", "Provider response could not be decoded", None)
        if failure is not None:
            raise ProviderError(*failure, limit=limit) from None
        return result

    async def _generate(self, request: GenerationRequest) -> Generation:
        start = perf_counter()
        if self.action_format != "tools":
            raise ProviderError("provider_bad_response", "Native adapters require tools mode")
        functions, names = _tool_functions(request)
        payload = self.payload(request, functions, names)
        headers = (
            {"x-api-key": self.api_key, "anthropic-version": "2023-06-01"}
            if self.protocol == "anthropic"
            else {"Authorization": f"Bearer {self.api_key}"}
            if self.api_key
            else {}
        )
        response = await self._post(
            payload, "/messages" if self.protocol == "anthropic" else "/responses", headers=headers
        )
        try:
            completion = self.completion(response.json())
            data, tokens = _tool_action(httpx.Response(200, json=completion), names)
            usage = Usage(
                provider=self.protocol,
                model=self.model,
                input_tokens=tokens.prompt_tokens,
                cached_input_tokens=tokens.cached_tokens,
                output_tokens=tokens.completion_tokens,
                latency_ms=(perf_counter() - start) * 1000,
            )
        except (
            ValueError,
            TypeError,
            KeyError,
            IndexError,
            AttributeError,
            RecursionError,
            ValidationError,
            ProviderError,
        ) as exc:
            raise ProviderError(
                "invalid_model_output",
                "Model output was not a complete known tool call",
                exc.detail if isinstance(exc, ProviderError) else None,
            ) from None
        return Generation(data=data, usage=usage)


class AnthropicProvider(_NativeProvider):
    protocol = "anthropic"

    def payload(
        self, request: GenerationRequest, functions: list[dict[str, Any]], names: dict[str, str]
    ) -> dict[str, Any]:
        return {
            "model": self.model,
            # Its own ceiling; a budget's smaller limit lowers it (D122), never raises it.
            "max_tokens": min(4096, self._limit(request) or 4096),
            "system": request.instructions + _TOOLS_INSTRUCTIONS,
            "messages": [
                {
                    "role": "user",
                    "content": with_pictures(
                        _told(request.context, names),
                        request.pictures,
                        "anthropic",
                    ),
                }
            ],
            "tools": [
                {
                    "name": f["function"]["name"],
                    "description": f["function"]["description"],
                    "input_schema": f["function"]["parameters"],
                }
                for f in functions
            ],
            "tool_choice": {"type": "auto"},
        }

    def completion(self, body: Any) -> dict[str, Any]:
        if body["type"] != "message" or body["stop_reason"] != "tool_use":
            raise ValueError
        blocks = body["content"]
        if not isinstance(blocks, list):
            raise ValueError
        calls = []
        for block in blocks:
            if block["type"] == "tool_use":
                if not isinstance(block["input"], dict):
                    raise ValueError
                calls.append(
                    {
                        "type": "function",
                        "function": {
                            "name": block["name"],
                            "arguments": json.dumps(block["input"]),
                        },
                    }
                )
            elif block["type"] not in ("text", "thinking", "redacted_thinking"):
                raise ValueError
        return {
            "choices": [{"message": {"tool_calls": calls}}],
            "usage": {
                "prompt_tokens": body.get("usage", {}).get("input_tokens"),
                "completion_tokens": body.get("usage", {}).get("output_tokens"),
                "cached_tokens": body.get("usage", {}).get("cache_read_input_tokens"),
            },
        }


class ResponsesProvider(_NativeProvider):
    protocol = "responses"

    def payload(
        self, request: GenerationRequest, functions: list[dict[str, Any]], names: dict[str, str]
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": self.model,
            "instructions": request.instructions + _TOOLS_INSTRUCTIONS,
            "input": [
                {
                    "role": "user",
                    "content": with_pictures(
                        _told(request.context, names),
                        request.pictures,
                        "responses",
                    ),
                }
            ],
            "tools": [{"type": "function", **f["function"], "strict": False} for f in functions],
            "tool_choice": "required",
            "store": False,
        }
        limit = self._limit(request)
        if limit is not None:
            payload["max_output_tokens"] = limit
        return payload

    def completion(self, body: Any) -> dict[str, Any]:
        if body["status"] != "completed":
            raise ValueError
        output = body["output"]
        if not isinstance(output, list):
            raise ValueError
        calls = []
        for item in output:
            if item["type"] == "function_call":
                if item.get("status", "completed") != "completed":
                    raise ValueError
                calls.append(
                    {
                        "type": "function",
                        "function": {"name": item["name"], "arguments": item["arguments"]},
                    }
                )
            elif item["type"] not in ("reasoning", "message"):
                raise ValueError
        return {
            "choices": [{"message": {"tool_calls": calls}}],
            "usage": {
                "prompt_tokens": body.get("usage", {}).get("input_tokens"),
                "completion_tokens": body.get("usage", {}).get("output_tokens"),
                "input_tokens_details": body.get("usage", {}).get("input_tokens_details"),
            },
        }
