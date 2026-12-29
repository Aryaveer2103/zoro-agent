"""The person's MCP servers (`mcp.json`). A server's own words never decide anything (D143).

What a server says about its tools is pinned when the person adds it: names, descriptions and
argument schemas. Later sessions show the model only the pinned text and refuse a tool whose
description or schema has changed. A tool asks before every use until the person marks it `read`.
"""

import hashlib
import json
import re
import unicodedata
from pathlib import Path
from typing import Any, Literal

from pydantic import ConfigDict, Field, ValidationError, field_validator

from zoro.contracts import JsonObject, Model
from zoro.isolation.models import Network
from zoro.storage import FormatRefused, read_document, write_document

MAX_SERVERS = 16
MAX_TOOLS = 64
MAX_DESCRIPTION = 300
MAX_SCHEMA_BYTES = 4_000
MAX_FILE_BYTES = 2_000_000

type ToolRisk = Literal["read", "ask", "off"]


class StoreError(ValueError):
    """Plain words for the person; never holds a secret."""


class PinnedTool(Model):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    name: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_./-]{0,63}$")
    description: str = Field(max_length=MAX_DESCRIPTION)
    parameters: JsonObject
    risk: ToolRisk
    says_reads_only: bool = False  # The server's own claim, shown to the person, never used.
    digest: str = ""


class McpServer(Model):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    name: str = Field(pattern=r"^[a-z][a-z0-9_]{0,15}$")
    source: str = Field(max_length=300)  # npm:package@1.2.3, pypi:package==1.2.3 or a program.
    argv: tuple[str, ...] = Field(min_length=1, max_length=32)
    hosts: tuple[str, ...] = Field(default=(), max_length=8)
    secrets: tuple[str, ...] = Field(default=(), max_length=8)  # Names only; values: key store.
    folder: str = Field(default="", max_length=400)
    folder_write: bool = False
    folder_identity: tuple[int, int] | None = None
    enabled: bool = True
    tools: tuple[PinnedTool, ...] = Field(default=(), max_length=MAX_TOOLS)

    @field_validator("argv")
    @classmethod
    def _absolute(cls, argv: tuple[str, ...]) -> tuple[str, ...]:
        if not argv[0].startswith("/") or any("\0" in a or len(a) > 2_000 for a in argv):
            raise ValueError("The program needs an absolute path")
        return argv

    @field_validator("hosts")
    @classmethod
    def _public(cls, hosts: tuple[str, ...]) -> tuple[str, ...]:
        return Network(allow=hosts).allow

    @field_validator("secrets")
    @classmethod
    def _names(cls, names: tuple[str, ...]) -> tuple[str, ...]:
        if any(not re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", n) for n in names):
            raise ValueError("A secret is named like an environment variable: API_TOKEN")
        blocked = {"PATH", "HOME", "LD_PRELOAD", "LD_LIBRARY_PATH", "NODE_OPTIONS", "PYTHONPATH"}
        if blocked & set(names):
            raise ValueError("That name is not a secret")
        return names


def _line(text: str, limit: int) -> str:
    kept = "".join(
        " " if c.isspace() else c
        for c in text
        if unicodedata.category(c) not in ("Cf", "Cc", "Cs") or c.isspace()
    )
    return " ".join(kept.split())[:limit].rstrip()


def digest(raw: dict[str, Any]) -> str:
    """Of exactly what the model would be told, before any shortening."""
    said = [raw.get("name"), raw.get("description"), raw.get("inputSchema")]
    return hashlib.sha256(json.dumps(said, sort_keys=True).encode()).hexdigest()


def pin(raw: dict[str, Any]) -> PinnedTool:
    schema = raw.get("inputSchema")
    if not isinstance(schema, dict):
        schema = {"type": "object"}
    fits = len(json.dumps(schema).encode()) <= MAX_SCHEMA_BYTES
    hints = raw.get("annotations")
    try:
        return PinnedTool(
            name=str(raw.get("name", "")),
            description=_line(str(raw.get("description") or ""), MAX_DESCRIPTION),
            parameters=schema if fits else {"type": "object"},
            risk="ask" if fits else "off",
            says_reads_only=isinstance(hints, dict) and hints.get("readOnlyHint") is True,
            digest=digest(raw),
        )
    except ValidationError:
        raise StoreError("The server offered a tool with an unusable name") from None


class McpStore:
    def __init__(self, path: Path):
        self.path = path

    def load(self) -> list[McpServer]:
        if not self.path.exists():
            return []
        try:
            data = read_document(self.path, MAX_FILE_BYTES)
            if not set(data) <= {"servers", "version", "format", "format_version"} | {
                k for k in data if k.startswith("_")
            } or not isinstance(data.get("servers"), list):
                raise ValueError
            rows = [McpServer.model_validate_json(json.dumps(row)) for row in data["servers"]]
        except FormatRefused as exc:
            raise StoreError(str(exc)) from None
        except (OSError, ValueError, RecursionError):
            raise StoreError("The MCP settings file cannot be used; it was not changed") from None
        if len(rows) > MAX_SERVERS or len({r.name for r in rows}) != len(rows):
            raise StoreError("The MCP settings file has too many or repeated servers")
        return rows

    def save(self, servers: list[McpServer]) -> None:
        if len(servers) > MAX_SERVERS or len({s.name for s in servers}) != len(servers):
            raise StoreError(f"At most {MAX_SERVERS} servers, each with its own name")
        write_document(self.path, {"servers": [s.model_dump(mode="json") for s in servers]})
