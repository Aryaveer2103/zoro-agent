"""Talks to one isolated MCP server over its standard streams (D143).

The server gets no power over Zoro: a request from it (a model call, a list of folders, a question
to the person) is answered with "not supported". Every answer is bounded and is untrusted data.
"""

import asyncio
import contextlib
import json
import os
from pathlib import Path
from typing import Any, Protocol

from zoro.mcp import sandbox
from zoro.mcp.store import MAX_TOOLS, McpServer
from zoro.tools.base import ToolError

VERSION = "2025-06-18"
KNOWN = frozenset({"2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"})
MAX_LINE = 1_000_000
MAX_TEXT = 24_000
MAX_SKIPPED = 2_000


class Secrets(Protocol):
    async def get(self, name: str) -> str | None: ...


def private_home(state: Path, name: str) -> Path:
    home = state / name
    home.mkdir(parents=True, exist_ok=True, mode=0o700)
    return home


class McpClient:
    def __init__(
        self, server: McpServer, state: Path, secrets: Secrets, *, timeout_s: float = 60.0
    ):
        self.server, self._state, self._secrets = server, state, secrets
        self._timeout_s = timeout_s
        self._launch: sandbox.Launch | None = None
        self._last_id = 0
        self._lock = asyncio.Lock()
        self.process: asyncio.subprocess.Process | None = None

    async def __aenter__(self) -> "McpClient":
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()

    async def _start(self) -> None:
        server = self.server
        environment = {}
        for name in server.secrets:
            value = await self._secrets.get(f"mcp.{server.name}.{name}")
            if value is None:
                raise ToolError("mcp_secret_missing", f"The server {server.name} needs {name}")
            environment[name] = value
        home = await asyncio.to_thread(private_home, self._state, server.name)
        folder = None
        if server.folder:
            folder = sandbox.open_grant(
                Path(server.folder), server.folder_identity, private=self._state
            )
        try:
            self._launch = await asyncio.to_thread(
                lambda: sandbox.prepare(
                    server.argv,
                    home,
                    hosts=server.hosts,
                    environment=environment,
                    folder=folder,
                    folder_write=server.folder_write,
                )
            )
            self.process = await asyncio.create_subprocess_exec(
                *self._launch.argv,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
                limit=MAX_LINE,
                env=sandbox.host_environment(),
                start_new_session=True,
                pass_fds=() if folder is None else (folder,),
            )
        finally:
            if folder is not None:
                os.close(folder)
        assert self.process.stdin is not None
        self.process.stdin.write(self._launch.first_line)
        started = await self._request(
            "initialize",
            {
                "protocolVersion": VERSION,
                "capabilities": {},
                "clientInfo": {"name": "zoro", "version": "1"},
            },
        )
        if started.get("protocolVersion") not in KNOWN:
            raise ValueError("Unknown protocol version")
        await self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    async def _send(self, message: dict[str, Any]) -> None:
        assert self.process is not None and self.process.stdin is not None
        self.process.stdin.write(json.dumps(message).encode() + b"\n")
        await self.process.stdin.drain()

    async def _request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        assert self.process is not None and self.process.stdout is not None
        self._last_id += 1
        ident = self._last_id
        await self._send({"jsonrpc": "2.0", "id": ident, "method": method, "params": params})
        for _ in range(MAX_SKIPPED):
            line = await self.process.stdout.readuntil(b"\n")
            try:
                message = json.loads(line)
            except ValueError:
                continue  # Some servers print a greeting on the wrong stream.
            if not isinstance(message, dict):
                continue
            if "method" in message:
                if "id" in message:
                    pong = message["method"] == "ping"
                    refused = {"code": -32601, "message": "Not supported by this client"}
                    answer = {"result": {}} if pong else {"error": refused}
                    await self._send({"jsonrpc": "2.0", "id": message["id"], **answer})
                continue
            if message.get("id") != ident:
                continue  # The late answer of a call that was given up.
            if isinstance(message.get("result"), dict):
                return dict(message["result"])
            raise ToolError("mcp_tool_error", "The server refused the request")
        raise ValueError("Too many messages")

    async def _exchange(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        """One request on a running server. Never repeated: a call may have had an effect."""
        async with self._lock:
            try:
                async with asyncio.timeout(self._timeout_s):
                    if self.process is None or self.process.returncode is not None:
                        await self._stop()
                        await self._start()
                    return await self._request(method, params)
            except ToolError:
                raise
            except TimeoutError:
                await self._stop()
                raise ToolError(
                    "mcp_timeout", "The server did not answer in time; it may still have acted"
                ) from None
            except (OSError, ValueError, asyncio.IncompleteReadError, RecursionError):
                # LimitOverrunError is a ValueError in readline only; readuntil raises it itself.
                await self._stop()
                raise ToolError(
                    "mcp_failed", "The server stopped or broke the protocol; it may have acted"
                ) from None
            except asyncio.LimitOverrunError:
                await self._stop()
                raise ToolError("mcp_failed", "The server's answer was too large") from None

    async def list_tools(self) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = []
        params: dict[str, Any] = {}
        for _ in range(10):
            page = await self._exchange("tools/list", params)
            rows = page.get("tools")
            if not isinstance(rows, list):
                raise ToolError("mcp_failed", "The server listed no tools")
            found += [row for row in rows if isinstance(row, dict)]
            cursor = page.get("nextCursor")
            if not isinstance(cursor, str) or len(found) >= MAX_TOOLS:
                break
            params = {"cursor": cursor}
        return found[:MAX_TOOLS]

    async def call(self, tool: str, arguments: dict[str, Any]) -> str:
        result = await self._exchange("tools/call", {"name": tool, "arguments": arguments})
        parts = []
        blocks = result.get("content")
        for block in blocks if isinstance(blocks, list) else []:
            kind = block.get("type") if isinstance(block, dict) else None
            if kind == "text":
                parts.append(str(block.get("text", "")))
            elif kind == "resource" and isinstance(block.get("resource"), dict):
                parts.append(str(block["resource"].get("text", "[file left out]")))
            else:
                parts.append(f"[{kind if kind in ('image', 'audio') else 'part'} left out]")
        if not parts and "structuredContent" in result:
            parts.append(json.dumps(result["structuredContent"], ensure_ascii=False))
        text = "\n".join(parts)
        if result.get("isError") is True:
            raise ToolError("mcp_tool_error", "The server reports a failure: " + text[:500])
        return text if len(text) <= MAX_TEXT else text[:MAX_TEXT] + "\n[cut here: too long]"

    async def _stop(self) -> None:
        process, self.process = self.process, None
        launch, self._launch = self._launch, None
        if process is not None:
            if process.stdin is not None:
                process.stdin.close()
            # asyncio reports the end only once the pipe is empty, so a flood must be drained.
            drained = asyncio.create_task(_drain(process))
            try:
                async with asyncio.timeout(1.0):
                    await process.wait()
            except TimeoutError:
                with contextlib.suppress(ProcessLookupError):
                    process.kill()  # Bubblewrap takes everything inside with it.
                await process.wait()
            await drained
            self.process = process  # Kept for its exit code.
        if launch is not None:
            await asyncio.to_thread(launch.close)

    async def close(self) -> None:
        async with self._lock:
            await self._stop()


async def _drain(process: asyncio.subprocess.Process) -> None:
    assert process.stdout is not None
    with contextlib.suppress(OSError):
        while await process.stdout.read(65536):
            pass
