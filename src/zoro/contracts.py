"""Shared data contracts; no vendor or browser dependencies."""

from pydantic import BaseModel, ConfigDict, Field, JsonValue

type JsonObject = dict[str, JsonValue]


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, validate_assignment=True)


class Picture(Model):
    """One image for one model call (D142). It is never written to disk or into a run's state."""

    data: bytes = Field(repr=False)
    media_type: str = Field(pattern=r"^image/(png|jpeg|webp)$")


class Failure(Model):
    code: str
    message: str


def exception_chain(exc: BaseException, limit: int = 5) -> str:
    """Class names only, e.g. 'ProviderError <- ReadTimeout'. Exception text can hold secrets."""
    names: list[str] = []
    current: BaseException | None = exc
    while current is not None and len(names) < limit:
        names.append(type(current).__name__)
        current = current.__cause__ or (
            None if current.__suppress_context__ else current.__context__
        )
    return " <- ".join(names)


class Usage(Model):
    provider: str = "unknown"
    model: str | None = None
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    # The part of input_tokens that the service had kept from before; None when it does not say.
    cached_input_tokens: int | None = Field(default=None, ge=0)
    cost_usd: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    latency_ms: float = Field(default=0, ge=0)
    model_calls: int = Field(default=1, ge=0)
