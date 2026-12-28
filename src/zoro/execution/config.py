"""Explicit owner configuration. Never loaded from memory, a project or connector metadata."""

import asyncio
import json
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Literal

import httpx
from pydantic import Field, PrivateAttr, field_validator, model_validator

from zoro.contracts import Model
from zoro.isolation.models import AgentBinary, BrowserLimits, BrowserRuntime, Limits, Network
from zoro.isolation.paths import refuse_trusted_overlap
from zoro.storage import read_document
from zoro.tools.registry import ToolRegistry


class LocalReadConfig(Model):
    name: str
    server_argv: tuple[str, ...]
    tool: str


class WorkflowRole(Model):
    provider: Literal["claude", "codex"]
    model: str = Field(min_length=1, max_length=100)


class WorkflowConfig(Model):
    """D112: the owner names both roles; distinct model identities from operational providers."""

    builder: WorkflowRole
    reviewer: WorkflowRole

    @model_validator(mode="after")
    def distinct_operational_identities(self) -> "WorkflowConfig":
        from zoro.agent_tools.providers import require_workflow_roles

        require_workflow_roles(
            (self.builder.provider, self.builder.model),
            (self.reviewer.provider, self.reviewer.model),
        )
        return self


class Phase8Config(Model):
    _source: Path | None = PrivateAttr(default=None)
    _protected: tuple[Path, ...] = PrivateAttr(default=())
    exchange: str = Field(min_length=4, max_length=220)
    distro: str = "Ubuntu"
    limits: Limits = Field(default_factory=Limits)
    network: Network = Field(default_factory=Network)
    local_reads: tuple[LocalReadConfig, ...] = Field(default=(), max_length=8)
    agents: dict[Literal["claude", "codex"], str] = Field(default_factory=dict, max_length=2)
    agent_binaries: dict[Literal["claude", "codex"], AgentBinary] = Field(
        default_factory=dict, max_length=2
    )
    agent_networks: dict[Literal["claude", "codex"], Network] = Field(
        default_factory=dict, max_length=2
    )
    workflow: WorkflowConfig | None = None
    graph: bool = False
    # D118: the owner's pinned isolated browser for knights; None means knights have no browser.
    browser: BrowserRuntime | None = None
    browser_limits: BrowserLimits = Field(default_factory=BrowserLimits)

    @field_validator("exchange")
    @classmethod
    def local_exchange(cls, value: str) -> str:
        from zoro.platform import System, current

        if current() is System.LINUX:  # D127 L1c: an absolute local Linux directory.
            posix = PurePosixPath(value)
            if not posix.is_absolute() or str(posix) == "/" or ".." in posix.parts:
                raise ValueError("Choose a local per-task exchange directory")
            return value
        path = PureWindowsPath(value)
        if not path.is_absolute() or str(path) == path.anchor or value.startswith("\\\\"):
            raise ValueError("Choose a local per-task exchange directory")
        return value


def load_config(path: Path, *, trusted_paths: tuple[Path, ...] = ()) -> Phase8Config:
    data = read_document(path, 16384)
    config = Phase8Config.model_validate_json(json.dumps(data))
    refuse_trusted_overlap(Path(config.exchange), path, *trusted_paths)
    config._source = path.resolve()
    config._protected = trusted_paths
    return config


@dataclass
class Phase8Resources:
    client: httpx.AsyncClient | None = None

    async def close(self) -> None:
        if self.client is not None:
            await self.client.aclose()


async def attach_phase8(registry: ToolRegistry, config: Phase8Config) -> Phase8Resources:
    from zoro.agent_tools.tools import AgentRegistration, register_agent_tools
    from zoro.agent_tools.workflow import BuildReviewWorkflow
    from zoro.connectors.tools import GraphConnector, LocalConnector, register_graph, register_local
    from zoro.execution.tools import register_execution_tools
    from zoro.isolation.backend import isolation_class
    from zoro.policy.risk import ActionRisk

    source = config._source
    protected = config._protected
    config = Phase8Config.model_validate_json(config.model_dump_json())
    isolation = await asyncio.to_thread(
        isolation_class(),  # D127: WslIsolation on Windows, BwrapIsolation on Linux
        Path(config.exchange),
        distro=config.distro,
        trusted_paths=(*protected, *((source,) if source else ())),
    )
    register_execution_tools(registry, isolation, limits=config.limits, network=config.network)
    for local in config.local_reads:
        register_local(
            registry,
            isolation,
            LocalConnector(local.name, local.server_argv, local.tool, ActionRisk.READ),
            network=Network(),
        )

    def agent(provider: Literal["claude", "codex"], model: str) -> AgentRegistration:
        return AgentRegistration(
            provider,
            model,
            config.agent_binaries.get(provider),
            config.agent_networks.get(provider, Network()),
        )

    register_agent_tools(
        registry,
        isolation,
        tuple(agent(provider, model) for provider, model in config.agents.items()),
    )
    if config.workflow is not None:
        # D112: only the explicit owner block creates the workflow; both identities are on cards.
        roles = config.workflow
        BuildReviewWorkflow(
            isolation,
            agent(roles.builder.provider, roles.builder.model),
            agent(roles.reviewer.provider, roles.reviewer.model),
        ).register(registry)
    resources = Phase8Resources()
    if config.graph:
        from zoro.connectors.credentials import GraphCredentials

        resources.client = httpx.AsyncClient(trust_env=False)
        try:
            register_graph(registry, GraphConnector(resources.client, GraphCredentials().token))
        except BaseException:
            await resources.close()
            raise
    return resources
