"""Bounded edit/organise/undo contracts; reuse the established write-path grammar."""

from typing import Literal

from pydantic import Field, field_validator, model_validator

from zoro.contracts import Model
from zoro.tools.workspace.contracts import MAX_FILE_BYTES, create_path

MAX_MOVES = 500
MAX_TREE_ENTRIES = 10_000
MAX_JOURNAL_BYTES = 32 * 1024 * 1024
MAX_OPERATION_BYTES = 8 * 1024 * 1024


class Replacement(Model):
    old: str = Field(min_length=1, max_length=MAX_FILE_BYTES)
    new: str = Field(max_length=MAX_FILE_BYTES)

    @field_validator("old", "new")
    @classmethod
    def text(cls, value: str) -> str:
        if "\x00" in value or len(value.encode("utf-8")) > MAX_FILE_BYTES:
            raise ValueError("Replacement must be bounded UTF-8 text")
        return value


class EditArgs(Model):
    path: str = Field(min_length=1, max_length=128)
    replacements: list[Replacement] = Field(min_length=1, max_length=100)

    _path = field_validator("path")(create_path)

    @model_validator(mode="after")
    def total_bytes(self) -> "EditArgs":
        if (
            sum(len(r.old.encode()) + len(r.new.encode()) for r in self.replacements)
            > 2 * MAX_FILE_BYTES
        ):
            raise ValueError("Replacement input exceeds 2 MiB")
        return self


class Move(Model):
    source: str = Field(alias="from", min_length=1, max_length=128)
    destination: str = Field(alias="to", min_length=1, max_length=128)

    _paths = field_validator("source", "destination")(create_path)


class OrganiseArgs(Model):
    moves: list[Move] = Field(min_length=1, max_length=MAX_MOVES)


class UndoArgs(Model):
    pass


class MutationResult(Model):
    operation_id: str = Field(pattern="^[0-9a-f]{32}$")
    status: Literal["applied", "partial", "undone"]
    applied_steps: int = Field(ge=0, le=8500)
    undo_available: bool
    message: str = Field(max_length=500)
    untrusted: Literal[True] = True
