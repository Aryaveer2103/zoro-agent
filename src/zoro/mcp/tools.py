"""Pinned MCP tools as Zoro tools (D143)."""

import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from zoro.approval_view import ApprovalView
from zoro.contracts import JsonObject, Model
from zoro.mcp.client import McpClient, Secrets
from zoro.mcp.store import McpServer, PinnedTool, digest
from zoro.persona import templates
from zoro.policy.approvals import PendingApproval
from zoro.policy.risk import ActionRisk
from zoro.tools.base import ApprovalDisplay, PreparedCall, ToolCall, ToolError, ToolSpec
from zoro.tools.registry import ToolRegistry

MAX_NAME = 64  # What model APIs accept as a function name.
MAX_ARGUMENTS = 16_384
_DETAIL_LINE = 1_500


class McpResult(Model):
    text: str
    untrusted: bool = True


class McpServers:
    """The session's servers. Each starts at its first use and ends with the session."""

    def __init__(self, servers: list[McpServer], state: Path, secrets: Secrets):
        self.servers = [s for s in servers if s.enabled]
        self._clients = {s.name: McpClient(s, state, secrets) for s in self.servers}
        self._checked: dict[str, dict[str, str]] = {}

    async def __aenter__(self) -> "McpServers":
        return self

    async def __aexit__(self, *exc: object) -> None:
        for client in self._clients.values():
            await client.close()

    @property
    def running(self) -> list[str]:
        return [
            name
            for name, client in self._clients.items()
            if client.process is not None and client.process.returncode is None
        ]

    async def call(self, server: str, tool: PinnedTool, arguments: JsonObject) -> str:
        client = self._clients[server]
        if server not in self._checked or server not in self.running:
            offered = await client.list_tools()
            self._checked[server] = {str(t.get("name")): digest(t) for t in offered}
        if self._checked[server].get(tool.name) != tool.digest:
            raise ToolError(
                "mcp_tool_changed",
                "The server now describes this tool differently. Look at it again in Settings",
            )
        return await client.call(tool.name, arguments)


@dataclass(frozen=True)
class McpTool:
    name: str
    server: McpServer
    tool: PinnedTool
    servers: McpServers

    def spec(self) -> ToolSpec:
        return ToolSpec(
            name=self.name,
            description=self.tool.description or self.tool.name,
            arguments=self.tool.parameters,
            result=McpResult.model_json_schema(),
            risk=ActionRisk.READ if self.tool.risk == "read" else ActionRisk.EXTERNAL_WRITE,
        )

    def prepare(self, call: ToolCall) -> PreparedCall:
        arguments = call.arguments
        shown = json.dumps(arguments, ensure_ascii=True)
        if len(shown) > MAX_ARGUMENTS:
            raise ToolError("invalid_arguments", "The arguments are too long")

        async def execute() -> McpResult:
            return McpResult(text=await self.servers.call(self.server.name, self.tool, arguments))

        display = ApprovalDisplay(
            fields=(
                ("Server", self.server.name),
                ("Tool", self.tool.name),
                ("Can reach", ", ".join(self.server.hosts) or "no internet"),
                ("Folder", self.server.folder or "none"),
            ),
            consequence="Runs this tool of a server you added; it may act where it can reach.",
            details=tuple(shown[i : i + _DETAIL_LINE] for i in range(0, len(shown), _DETAIL_LINE)),
        )
        return PreparedCall(self.spec(), execute, display)


def _facts(tool: str, server: str) -> Callable[[PendingApproval, ApprovalView], dict[str, Any]]:
    return lambda pending, view: {"tool": tool, "server": server}


def tool_name(server: str, tool: str) -> str:
    return f"mcp.{server}.{tool}".replace("/", ".")


def register_mcp_tools(registry: ToolRegistry, servers: McpServers) -> None:
    for server in servers.servers:
        for tool in server.tools:
            name = tool_name(server.name, tool.name)
            if tool.risk == "off" or len(name) > MAX_NAME:
                continue
            if name not in templates.registered():
                templates.register(
                    name,
                    {"tool": str, "server": str},
                    "use {tool} of the connected server {server}",
                    "connected server {server} ka {tool} use karna",
                    _facts(tool.name, server.name),
                )
            registry.register(McpTool(name, server, tool, servers))
