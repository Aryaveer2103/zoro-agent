import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import cast
from uuid import uuid4

from pydantic import BaseModel, Field, JsonValue, ValidationError

from zoro.contracts import JsonObject, Model
from zoro.policy.risk import ActionRisk


class ToolCall(Model):
    id: str = Field(default_factory=lambda: uuid4().hex)
    name: str = Field(min_length=1, max_length=100)
    arguments: JsonObject = Field(default_factory=dict)


def lean(schema: JsonValue) -> JsonValue:
    """An argument schema without Pydantic's generated titles, which only cost tokens."""
    if isinstance(schema, list):
        return [lean(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    return {
        key: {name: lean(value) for name, value in inner.items()}
        if key in {"properties", "$defs"} and isinstance(inner, dict)
        else lean(inner)
        for key, inner in schema.items()
        if key != "title" or not isinstance(inner, str)
    }


def lean_schema(arguments: type[BaseModel]) -> JsonObject:
    return cast(JsonObject, lean(arguments.model_json_schema()))


class ToolSpec(Model):
    name: str
    description: str
    arguments: JsonObject
    result: JsonObject
    risk: ActionRisk
    # D132: doing it twice is the same as once (fill a field). Trusted code; not shown to models.
    idempotent: bool = False


class ToolError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


MAX_DETAILS = 20_000
_PART = 160  # With every character escaped this still fits one detail.


def display_lines(text: str) -> list[str]:
    """One visible row per physical line. Preserve non-LF endings and missing final newlines."""
    lines = []
    for raw in text.splitlines(keepends=True):
        body = raw.removesuffix("\n")
        line = "".join(c if c.isprintable() and c != "\\" else ascii(c)[1:-1] for c in body)
        if raw == body and body.isprintable():
            line += " [no final newline]"
        lines.append(line)
    return lines


def whole(text: str) -> tuple[str, ...]:
    """All of a text for an approval card, long lines in parts marked with "… " (D170). A text that
    cannot be shown whole is refused: nobody can approve what they cannot see."""
    out: list[str] = []
    for line in text.split("\n"):
        out.append(line[:_PART])
        out += ["… " + line[i : i + _PART] for i in range(_PART, len(line), _PART)]
        if len(out) > MAX_DETAILS:
            break
    if len(out) > MAX_DETAILS or sum(len(json.dumps(line)) for line in out) > 500_000:
        raise ToolError(
            "too_long_to_show", "This is too long to show for approval. Do it in smaller parts"
        )
    return tuple(out)


@dataclass(frozen=True)
class ApprovalDisplay:
    """Immutable prepared strings for the owner, never tool arguments or model input."""

    fields: tuple[tuple[str, str], ...]
    consequence: str
    details: tuple[str, ...] = ()  # D60: bounded full plan or unified diff, display only.
    preparation_id: str | None = None  # Live worker preparation, never resume authority.
    picture: bytes | None = None  # D195: a small PNG that the person must see before saying yes.
    # D231: the process this acts on, and whether the step waits for the person in any case. Set by
    # the desktop tools only, from what they resolved themselves.
    touches: tuple[int, bool] | None = None

    def __post_init__(self) -> None:
        if len(self.fields) > 4:
            raise ValueError("Approval display exceeds four fields")
        object.__setattr__(self, "fields", tuple((label, value) for label, value in self.fields))
        sizes = []
        for label, value in self.fields:
            if not label.isascii() or len(label) > 32:
                raise ValueError("Approval label must be ASCII and at most 32 characters")
            if not isinstance(value, str):
                raise ValueError("Approval values must be strings")
            sizes.append(len(json.dumps(value, ensure_ascii=True).encode("ascii")))
        if any(size > 1024 for size in sizes) or sum(sizes) > 3600:
            raise ValueError("Approval values exceed rendered byte limits")
        if not self.consequence.isascii() or len(self.consequence) > 160:
            raise ValueError("Approval consequence must be ASCII and at most 160 characters")
        object.__setattr__(self, "details", tuple(self.details))
        sizes = [len(json.dumps(line, ensure_ascii=True).encode("ascii")) for line in self.details]
        if len(sizes) > MAX_DETAILS or any(size > 2048 for size in sizes) or sum(sizes) > 524288:
            raise ValueError("Approval details exceed rendered limits")
        if self.picture is not None and (
            not self.picture.startswith(b"\x89PNG\r\n") or len(self.picture) > 1_000_000
        ):
            raise ValueError("Approval picture is invalid")
        if self.preparation_id is not None and (
            len(self.preparation_id) != 32
            or any(c not in "0123456789abcdef" for c in self.preparation_id)
        ):
            raise ValueError("Invalid approval preparation ID")


@dataclass(frozen=True)
class PreparedCall:
    spec: ToolSpec
    execute: Callable[[], Awaitable[BaseModel]]
    approval_display: ApprovalDisplay | None = None
    asks: bool = False  # Trusted code: this one call needs a yes although its kind does not (D195).


@dataclass(frozen=True)
class Tool[Args: BaseModel, Result: BaseModel]:
    name: str
    description: str
    arguments: type[Args]
    result: type[Result]
    risk: ActionRisk
    handler: Callable[[Args], Awaitable[Result]]
    approval_display: Callable[[Args], ApprovalDisplay] | None = None
    idempotent: bool = False

    def spec(self) -> ToolSpec:
        return ToolSpec(
            name=self.name,
            description=self.description,
            arguments=lean_schema(self.arguments),
            result=self.result.model_json_schema(),
            risk=self.risk,
            idempotent=self.idempotent,
        )

    def prepare(self, call: ToolCall) -> PreparedCall:
        try:
            args = self.arguments.model_validate(call.arguments)
        except ValidationError as exc:
            # Omit input values: they could contain secrets.
            fields = ", ".join(".".join(map(str, e["loc"])) for e in exc.errors())
            raise ToolError("invalid_arguments", f"Invalid fields: {fields}") from exc

        async def execute() -> BaseModel:
            result = await self.handler(args)
            if not isinstance(result, self.result):
                raise ToolError("invalid_result", "Tool returned an unexpected result type")
            # A subclass of the declared result is revalidated against its own strict schema.
            # What is left out of every dump (a picture, D142) is handed over by itself.
            fields = type(result).model_fields.items()
            apart = {name: getattr(result, name) for name, field in fields if field.exclude}
            return type(result).model_validate({**result.model_dump(), **apart})

        display = self.approval_display(args) if self.approval_display is not None else None
        return PreparedCall(self.spec(), execute, display)
