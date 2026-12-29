import json
from typing import Annotated, Literal

from pydantic import Field, TypeAdapter, field_validator

from zoro.contracts import JsonObject, Model


# What the model may ask for; the runtime assigns the trusted call ID and looks up risk.
# (A comment, not a docstring: Pydantic would send a docstring to the model on every call.)
class ToolRequest(Model):
    name: str = Field(min_length=1, max_length=100)
    arguments: JsonObject = Field(default_factory=dict)

    @field_validator("arguments")
    @classmethod
    def _is_text(cls, value: JsonObject) -> JsonObject:
        """Half a character (a lone surrogate) could not be written to any record."""
        try:
            json.dumps(value, ensure_ascii=False).encode()
        except UnicodeEncodeError:
            raise ValueError("Arguments must be text") from None
        return value


class UseTool(Model):
    kind: Literal["tool"]
    call: ToolRequest


# D131: several steps the model is already certain of. Each one is still its own call: prepared,
# policy-checked, approved and recorded alone; the run stops at the first surprise.
MAX_PLAN_STEPS = 8


class Plan(Model):
    kind: Literal["plan"]
    calls: list[ToolRequest] = Field(min_length=1, max_length=MAX_PLAN_STEPS)


class Finish(Model):
    kind: Literal["finish"]
    result: str = Field(min_length=1, max_length=20000)
    evidence_call_ids: list[Annotated[str, Field(max_length=64)]] = Field(
        default_factory=list, max_length=8
    )


class Stop(Model):
    kind: Literal["fail"]
    reason: str = Field(min_length=1, max_length=2000)


NextAction: TypeAdapter[UseTool | Plan | Finish | Stop] = TypeAdapter(
    Annotated[UseTool | Plan | Finish | Stop, Field(discriminator="kind")]
)
