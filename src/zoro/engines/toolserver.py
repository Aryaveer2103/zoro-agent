"""Zoro's tools for one job, spoken as MCP over a socket that only this job's sandbox has.

It decides nothing. Every call goes to the job's `call`, which is the runtime with its policy,
approval card, journal and receipt. Unknown requests are answered with an error, too long lines
end the connection."""

import asyncio
import base64
import contextlib
import json
import re
import sys
from pathlib import Path
from typing import Any

from zoro.engines.base import Job, ToolAnswer

SERVER = "zoro"
MAX_LINE = 1_048_576
MAX_WAITING = 16
_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")


def outer_name(name: str) -> str:
    """Tool names of agent programs have no dots."""
    return re.sub(r"[^A-Za-z0-9_-]", "_", name)[:60]


def _is_text(arguments: dict[str, Any]) -> bool:
    """Half a character (a lone surrogate) is no text: it could not be written to any record."""
    try:
        json.dumps(arguments, ensure_ascii=False).encode()
    except (ValueError, RecursionError):
        return False
    return True


class ToolServer:
    def __init__(self, job: Job, path: Path):
        self.job, self.path = job, path
        self._server: asyncio.Server | None = None
        self._writers: set[asyncio.StreamWriter] = set()
        self._busy: set[asyncio.Task[None]] = set()
        self.listed = asyncio.Event()  # The program has seen the tools.

    async def __aenter__(self) -> "ToolServer":
        if sys.platform == "win32":
            raise OSError("Linux only")
        self._server = await asyncio.start_unix_server(self._serve, self.path, limit=MAX_LINE)
        self.path.chmod(0o600)
        return self

    async def __aexit__(self, *_: object) -> None:
        if self._server is not None:
            self._server.close()
        for task in list(self._busy):
            task.cancel()
        await asyncio.gather(*self._busy, return_exceptions=True)
        for writer in list(self._writers):
            writer.close()

    def _names(self) -> dict[str, str]:
        names: dict[str, str] = {}
        for offer in self.job.tools():
            outer = outer_name(offer.name)
            while outer in names:
                outer += "_"
            names[outer] = offer.name
        return names

    async def changed(self) -> None:
        for writer in list(self._writers):
            await self._write(writer, {"method": "notifications/tools/list_changed"})

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._writers.add(writer)
        try:
            while line := await reader.readline():
                try:
                    message = json.loads(line)
                except (ValueError, RecursionError):
                    break
                if not isinstance(message, dict) or "id" not in message:
                    continue  # Notifications: nothing here depends on one.
                if len(self._busy) >= MAX_WAITING:
                    await self._error(writer, message["id"], -32000, "Too many calls at once")
                    continue
                task = asyncio.create_task(self._answer(writer, message))
                self._busy.add(task)
                task.add_done_callback(self._busy.discard)
        except (ValueError, OSError):
            pass  # A line over the limit, or the program went away.
        finally:
            self._writers.discard(writer)
            writer.close()

    async def _answer(self, writer: asyncio.StreamWriter, message: dict[str, Any]) -> None:
        number, method = message["id"], message.get("method")
        given = message.get("params")
        params: dict[str, Any] = given if isinstance(given, dict) else {}
        if method == "initialize":
            asked = params.get("protocolVersion")
            result: dict[str, Any] = {
                "protocolVersion": asked if asked in _VERSIONS else _VERSIONS[0],
                "capabilities": {"tools": {"listChanged": True}},
                "serverInfo": {"name": SERVER, "version": "1"},
            }
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            offers = self.job.tools()
            result = {
                "tools": [
                    {
                        "name": outer,
                        "description": offer.description,
                        "inputSchema": offer.arguments,
                        "annotations": {"readOnlyHint": offer.reads},
                    }
                    for outer, offer in zip(self._names(), offers, strict=True)
                ]
            }
        elif method == "tools/call":
            result = await self._call(params)
        else:
            return await self._error(writer, number, -32601, "Unknown method")
        await self._write(writer, {"id": number, "result": result})
        if method == "tools/list":
            self.listed.set()

    async def _call(self, params: dict[str, Any]) -> dict[str, Any]:
        name, arguments = params.get("name"), params.get("arguments", {})
        meta = params.get("_meta")
        use = meta.get("claudecode/toolUseId") if isinstance(meta, dict) else None
        real = self._names().get(name) if isinstance(name, str) else None
        if real is None or not isinstance(arguments, dict) or not _is_text(arguments):
            answer = ToolAnswer("Unknown tool or arguments", error=True)
        else:
            answer = await self.job.call(real, arguments, use if isinstance(use, str) else None)
        content: list[dict[str, Any]] = [{"type": "text", "text": answer.text}]
        if answer.picture is not None:
            data = base64.b64encode(answer.picture.data).decode()
            content.append({"type": "image", "data": data, "mimeType": answer.picture.media_type})
        return {"content": content, "isError": answer.error}

    async def _error(self, writer: asyncio.StreamWriter, number: Any, code: int, why: str) -> None:
        await self._write(writer, {"id": number, "error": {"code": code, "message": why}})

    @staticmethod
    async def _write(writer: asyncio.StreamWriter, message: dict[str, Any]) -> None:
        with contextlib.suppress(OSError):
            line = json.dumps({"jsonrpc": "2.0", **message}, ensure_ascii=False)
            writer.write(line.encode() + b"\n")
            await writer.drain()
