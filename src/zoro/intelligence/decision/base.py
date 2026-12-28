"""Zoro-native typed decisions. These are bounded judgments, not agent plans."""

from typing import Protocol

from pydantic import Field, field_validator

from zoro.contracts import JsonObject, Model, Usage


class DecisionRequest(Model):
    question: str = Field(min_length=1)
    context: JsonObject


class ChoiceRequest(DecisionRequest):
    options: dict[str, str] = Field(min_length=1)

    @field_validator("options")
    @classmethod
    def valid_options(cls, options: dict[str, str]) -> dict[str, str]:
        if any(not key.strip() or not description.strip() for key, description in options.items()):
            raise ValueError("Option keys and descriptions must be nonempty")
        return options


class ScoreRequest(DecisionRequest):
    levels: list[str] = Field(min_length=2)

    @field_validator("levels")
    @classmethod
    def valid_levels(cls, levels: list[str]) -> list[str]:
        if len(set(levels)) != len(levels) or any(not level.strip() for level in levels):
            raise ValueError("Score levels must be distinct and nonempty")
        return levels


class DecisionResult(Model):
    confidence: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)
    usage: Usage = Field(default_factory=Usage)


class Judgment(DecisionResult):
    probability: float = Field(ge=0, le=1, allow_inf_nan=False)


class Selection(DecisionResult):
    value: str

    def validate_for(self, request: ChoiceRequest) -> "Selection":
        if self.value not in request.options:
            raise ValueError("Provider selected an unknown option")
        return self


class Rating(DecisionResult):
    """Expected level index, potentially fractional, starting at zero."""

    value: float = Field(ge=0, allow_inf_nan=False)

    def validate_for(self, request: ScoreRequest) -> "Rating":
        if self.value > len(request.levels) - 1:
            raise ValueError("Provider score is outside the requested scale")
        return self


class DecisionProvider(Protocol):
    async def judge(self, request: DecisionRequest) -> Judgment: ...

    async def choose(self, request: ChoiceRequest) -> Selection: ...

    async def score(self, request: ScoreRequest) -> Rating: ...
