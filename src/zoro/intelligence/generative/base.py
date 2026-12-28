"""The runtime asks for structured generation, without choosing a vendor protocol."""

from typing import Protocol

from pydantic import Field

from zoro.contracts import JsonObject, Model, Picture, Usage

# Sent by the JSON-mode adapter after the instructions; the input budget counts it too.
JSON_FORMAT_SENTENCE = "\nReturn one JSON action matching the output schema."


class GenerationRequest(Model):
    instructions: str
    context: JsonObject
    output_schema: JsonObject
    # D122: set only by a task budget with a token cap; an adapter that declares
    # `bounds_output = True` sends it as the vendor's output limit. Excluded from serialization,
    # so recorded and compared requests are unchanged.
    max_output_tokens: int | None = Field(default=None, ge=1, exclude=True)
    # D142: what a look tool saw last, for this call only. Excluded for the same reason.
    pictures: list[Picture] = Field(default_factory=list, max_length=1, exclude=True)


class Generation(Model):
    data: JsonObject
    usage: Usage = Field(default_factory=Usage)


class ProviderError(Exception):
    """A generation attempt failed. Adapters translate vendor errors into these categories.

    `code` is one of: provider_timeout, provider_unavailable, provider_http_error,
    provider_context_rejected (HTTP 413), provider_bad_response, invalid_model_output.
    Messages must never contain raw
    response bodies, URLs or keys; chain the original exception for local debugging.
    """

    def __init__(self, code: str, message: str, detail: str | None = None, *, limit: bool = False):
        super().__init__(message)
        self.code = code
        # D129.4: for invalid_model_output only, what was wrong, in fixed words chosen by adapter
        # code from a closed set (never provider text). The runtime's one repair turn shows it.
        self.detail = detail
        # D153: the account or model reached its limit (HTTP 429, 402); another model may go on.
        self.limit = limit or code == "provider_rate_limited"


class GenerativeModelProvider(Protocol):
    async def generate(self, request: GenerationRequest) -> Generation: ...
