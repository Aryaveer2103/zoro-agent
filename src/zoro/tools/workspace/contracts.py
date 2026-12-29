"""Fixed workspace contracts and serialization accounting; no filesystem I/O."""

import json
import re
import unicodedata
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from zoro.contracts import Model

MAX_FILE_BYTES = 1_048_576
MAX_OBSERVATION_BYTES = 11_000
MAX_PATH_BYTES = 128
MAX_CREATE_BYTES = 16_384  # Text a model may put in one workspace.create.
MAX_CREATED_BYTES = 20_000_000  # Any created file, documents included (D140).
MAX_ENTRIES = 100  # The size limit above mostly comes first.
MAX_SCANNED_ENTRIES = 2_000
CHUNK_BYTES = 4_096
DIRECTORY_BUFFER_BYTES = 8_192

type ErrorCode = Literal[
    "workspace_path_blocked",
    "workspace_unavailable",
    "workspace_not_found",
    "workspace_access_denied",
    "workspace_wrong_type",
    "workspace_file_changed",
    "workspace_invalid_offset",
    "workspace_encoding",
    "workspace_limit",
    "workspace_already_exists",
    "workspace_cleanup_failed",
]

_DIRECTION = frozenset("\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")


def create_path(value: str) -> str:
    value = path_bytes(value.replace("\\", "/"))
    parts = value.split("/")
    devices = {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"}
    if len(parts) > 16 or any(
        not part
        or part in {".", ".."}
        or part.endswith((".", " "))
        or any(unicodedata.category(c) == "Cc" or c in _DIRECTION or c in ':*?<>|"' for c in part)
        or part.split(".", 1)[0].upper() in devices
        or re.fullmatch(r"(?:COM|LPT)[1-9\u00b9\u00b2\u00b3]", part.split(".", 1)[0].upper())
        for part in parts
    ):
        raise ValueError('Use a relative path inside the chosen folder; "." is the folder itself')
    return value


class WorkspaceCreateArgs(Model):
    path: str = Field(min_length=1, max_length=128)
    content: str = Field(max_length=MAX_CREATE_BYTES)

    _path = field_validator("path")(create_path)

    @field_validator("content")
    @classmethod
    def strict_content(cls, value: str) -> str:
        if value.startswith("\ufeff") or "\x00" in value:
            raise ValueError("Content must be strict UTF-8 without BOM or NUL")
        if len(value.encode("utf-8", errors="strict")) > MAX_CREATE_BYTES:
            raise ValueError("Content exceeds 16,384 UTF-8 bytes")
        return value


class WorkspaceCreateResult(Model):
    path: str = Field(min_length=1, max_length=128)
    size_bytes: int = Field(ge=0, le=MAX_CREATED_BYTES)
    encoding: Literal["utf-8"] = "utf-8"
    content_sha256: str = Field(min_length=64, max_length=64, pattern="^[0-9a-f]{64}$")
    created: Literal[True] = True
    untrusted: Literal[True] = True

    _path = field_validator("path")(create_path)


def path_bytes(value: str) -> str:
    if len(value.encode("utf-8")) > MAX_PATH_BYTES:
        raise ValueError("Path exceeds 128 UTF-8 bytes")
    return value


class WorkspaceReadArgs(Model):
    path: str = Field(min_length=1, max_length=128)
    offset: int = Field(default=0, ge=0, le=MAX_FILE_BYTES)
    expected_version: str | None = Field(default=None, min_length=64, max_length=64)

    _path_bytes = field_validator("path")(path_bytes)

    @field_validator("expected_version")
    @classmethod
    def version_hex(cls, value: str | None) -> str | None:
        if value is not None and re.fullmatch("[0-9a-f]{64}", value) is None:
            raise ValueError("Expected version must be 64 lowercase hex characters")
        return value


class WorkspaceListArgs(Model):
    path: str = Field(default=".", min_length=1, max_length=128)

    _path_bytes = field_validator("path")(path_bytes)


class WorkspaceFindArgs(Model):
    words: str = Field(min_length=2, max_length=80)


class WorkspaceFound(Model):
    path: str
    line: str | None = None  # The first line that has the words.
    starts: str | None = None  # Its name has them: the first 400 bytes of it,
    whole: bool = False  # which are all of it.


class WorkspaceFindResult(Model):
    words: str
    found: list[WorkspaceFound]
    complete: bool
    untrusted: Literal[True] = True


class WorkspaceReadResult(Model):
    path: str = Field(min_length=1, max_length=128)
    version: str = Field(min_length=64, max_length=64)
    size_bytes: int = Field(ge=0, le=MAX_FILE_BYTES)
    encoding: Literal["utf-8"] = "utf-8"
    start_offset: int = Field(ge=0, le=MAX_FILE_BYTES)
    end_offset: int = Field(ge=0, le=MAX_FILE_BYTES)
    next_offset: int | None = Field(ge=0, le=MAX_FILE_BYTES)
    text: str = Field(max_length=MAX_OBSERVATION_BYTES)
    content_sha256: str = Field(min_length=64, max_length=64)
    truncated: bool
    untrusted: Literal[True] = True

    _path_bytes = field_validator("path")(path_bytes)


class WorkspaceEntry(Model):
    path: str = Field(min_length=1, max_length=128)
    kind: Literal["file", "directory", "blocked"]
    size_bytes: int | None = Field(default=None, ge=0, le=MAX_FILE_BYTES)
    block_code: ErrorCode | None = None

    _path_bytes = field_validator("path")(path_bytes)


class WorkspaceListResult(Model):
    path: str = Field(min_length=1, max_length=128)
    entries: list[WorkspaceEntry] = Field(max_length=MAX_ENTRIES)
    complete: bool
    scanned_entries: int = Field(ge=0, le=MAX_SCANNED_ENTRIES)
    blocked_count: int = Field(ge=0, le=MAX_SCANNED_ENTRIES)
    limit_reason: Literal["result_limit", "scan_limit", "time_limit"] | None = None
    untrusted: Literal[True] = True

    _path_bytes = field_validator("path")(path_bytes)


def observation_bytes(call_id: str, tool: str, result: BaseModel) -> int:
    # Same complete successful envelope as AgentRuntime; result schemas are not sent.
    return len(
        json.dumps(
            {
                "call_id": call_id,
                "tool": tool,
                "data": result.model_dump(mode="json"),
                "error": None,
            }
        ).encode("utf-8")
    )
