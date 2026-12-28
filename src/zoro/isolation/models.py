"""Strict, bounded data contracts. Only trusted registration chooses scope/network."""

import ipaddress
import re
from typing import Literal, Protocol

from pydantic import ConfigDict, Field, field_validator

from zoro.contracts import Model


class Limits(Model):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    seconds: int = Field(default=30, ge=1, le=300)
    memory_mb: int = Field(default=256, ge=64, le=1024)
    tasks: int = Field(default=32, ge=8, le=128)
    cpu_percent: int = Field(default=50, ge=1, le=100)
    output_bytes: int = Field(default=65536, ge=1024, le=262144)


class Network(Model):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    allow: tuple[str, ...] = Field(default=(), max_length=8)

    @field_validator("allow")
    @classmethod
    def exact_hosts(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        for host in values:
            if (
                len(host) > 253
                or host != host.lower()
                or "." not in host
                or not re.fullmatch(r"[a-z0-9]+(?:[.-][a-z0-9]+)*", host)
                or host.endswith((".localhost", ".local", ".internal", ".test"))
            ):
                raise ValueError("An exact public DNS hostname is required")
            try:
                ipaddress.ip_address(host)
            except ValueError:
                pass
            else:
                raise ValueError("IP literals are not permitted")
        if len(set(values)) != len(values):
            raise ValueError("Duplicate destinations")
        return values


class AgentBinary(Model):
    """Owner-approved production record; no download or test injection setting."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    version: str = Field(min_length=1, max_length=160)
    licence_review: str = Field(min_length=1, max_length=240)
    # D111: reference to the owner's tool-surface audit of this exact pinned binary. Empty means
    # unaudited, and the guest refuses agent_auth_scope_unverified.
    tool_surface_audit: str = Field(default="", max_length=240)


class BrowserRuntime(Model):
    """D118: the owner's pinned isolated-browser record. The guest refuses unless the binary is
    `/opt/zoro-browser/<version>/chrome-linux64/chrome`, root-owned with root-owned non-writable
    ancestry, every file in its directory matches `manifest_sha256`, the binary matches `sha256`
    and `--version` inside isolation prints exactly `version_output`. Nothing is downloaded."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    version: str = Field(pattern=r"^[0-9]{1,4}(\.[0-9]{1,6}){3}$")
    version_output: str = Field(min_length=1, max_length=160)
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    manifest_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    licence_review: str = Field(min_length=1, max_length=240)


class BrowserLimits(Model):
    """D118: bounds of one knight's isolated browser unit. Browser-specific: they do not widen
    `Limits` for any other Phase 8 workload."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    seconds: int = Field(default=300, ge=10, le=1800)
    memory_mb: int = Field(default=1024, ge=256, le=2048)
    tasks: int = Field(default=256, ge=64, le=512)
    cpu_percent: int = Field(default=100, ge=1, le=200)
    tmp_mb: int = Field(default=256, ge=64, le=1024)


MAX_AGENT_TURNS = 12  # The D111 controller's fixed --max-turns ceiling.
MAX_AGENT_TOOL_CALLS = 4096  # The mediator's message bound.


class AgentLimits(Model):
    """A knight's remaining budget for one nested coding-agent run (D117). It only narrows the
    D111 ceilings; the guest enforces both numbers."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    model_turns: int = Field(ge=1, le=MAX_AGENT_TURNS)
    tool_calls: int = Field(ge=1, le=MAX_AGENT_TOOL_CALLS)


class RunRequest(Model):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    argv: tuple[str, ...] = Field(min_length=1, max_length=32)
    cwd: str = Field(default=".", max_length=240)
    stdin: str = Field(default="", max_length=65536)
    limits: Limits = Field(default_factory=Limits)
    network: Network = Field(default_factory=Network)
    profile: Literal["execution", "connector", "agent", "reviewer"] = "execution"
    agent_provider: Literal["claude", "codex"] | None = None
    binary: AgentBinary | None = None
    agent_limits: AgentLimits | None = None

    @field_validator("argv")
    @classmethod
    def bounded_argv(cls, argv: tuple[str, ...]) -> tuple[str, ...]:
        if sum(len(s.encode("utf-8")) for s in argv) > 32768 or any("\0" in s for s in argv):
            raise ValueError("Command exceeds the argument bound")
        if not argv[0].startswith("/"):
            raise ValueError("Use an absolute guest executable")
        return argv

    @field_validator("cwd")
    @classmethod
    def project_relative(cls, value: str) -> str:
        if value != "." and (
            not value
            or any(p.casefold() in {"", ".", "..", ".git"} for p in value.split("/"))
            or any(c in value for c in "\\:\0")
            or value.startswith("/")
        ):
            raise ValueError("Working directory must stay within the project")
        return value


class RunResult(Model):
    trust: Literal["untrusted_data"] = "untrusted_data"
    exit_code: int
    stdout: str
    stderr: str
    truncated: bool
    timed_out: bool = False


class Isolation(Protocol):
    @property
    def scope(self) -> str: ...

    async def run(self, request: RunRequest) -> RunResult: ...
