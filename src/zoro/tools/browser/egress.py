"""Small per-session HTTP CONNECT/forward gate for Chromium's production browser traffic.

It resolves and checks *every* request, then connects to the chosen numeric address. This
avoids a second browser-side DNS lookup after a policy decision. It is not a general proxy.
"""

import asyncio
from contextlib import suppress
from secrets import token_hex
from urllib.parse import urlsplit

from zoro.tools.base import ToolError
from zoro.tools.browser.trust import DestinationTrust


async def _pump(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
    except (OSError, ConnectionError):
        pass


class BrowserEgressGate:
    def __init__(self, trust: DestinationTrust) -> None:
        self.trust = trust
        self.blocked_count = 0
        self.failed_count = 0
        self.checked_count = 0
        self._server: asyncio.Server | None = None
        self.response_marker = token_hex(16)
        self._forbidden = self._error_response(403, "Forbidden", "blocked")
        self._unavailable = self._error_response(503, "Service Unavailable", "failed")

    def _error_response(self, status: int, reason: str, kind: str) -> bytes:
        return (
            f"HTTP/1.1 {status} {reason}\r\nContent-Length: 0\r\n"
            f"X-Zoro-Gate-Response: {kind}/{self.response_marker}\r\n"
            "Connection: close\r\n\r\n"
        ).encode("ascii")

    @property
    def proxy_url(self) -> str:
        if self._server is None:
            raise RuntimeError("Browser egress gate is closed")
        return f"http://127.0.0.1:{self._server.sockets[0].getsockname()[1]}"

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", 0)

    async def close(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        upstream: asyncio.StreamWriter | None = None
        try:
            head = await reader.readuntil(b"\r\n\r\n")
            first, *lines = head.decode("latin-1").split("\r\n")
            method, target, version = first.split(" ", 2)
            if version != "HTTP/1.1":
                raise ValueError
            if method == "CONNECT":
                url = f"https://{target}/"
            else:
                url = target
            # Only absolute HTTP(S) proxy requests and HTTPS CONNECT are supported.
            parts = urlsplit(url)
            if not parts.netloc or parts.scheme not in {"http", "https"}:
                raise ValueError
            try:
                destination = await self.trust.check(url)
            except ToolError:
                self.blocked_count += 1
                writer.write(self._forbidden)
                await writer.drain()
                return
            self.checked_count += 1
            try:
                upstream_reader, upstream_writer = await asyncio.wait_for(
                    asyncio.open_connection(
                        destination.address, destination.port, family=destination.family
                    ),
                    timeout=5.0,
                )
            except (OSError, TimeoutError):
                # Chromium retries a silent proxy disconnect until goto() times out. A
                # fixed response lets the backend classify this as a real network failure.
                self.failed_count += 1
                writer.write(self._unavailable)
                await writer.drain()
                return
            upstream = upstream_writer
            if method == "CONNECT":
                writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            else:
                path = parts.path or "/"
                if parts.query:
                    path += "?" + parts.query
                # One origin request per connection. Preserve Host and all end-to-end headers.
                websocket_upgrade = any(
                    line.lower().startswith("upgrade: websocket") for line in lines
                )
                headers = [
                    line
                    for line in lines
                    if line
                    and not line.lower().startswith(
                        ("connection:", "proxy-connection:", "proxy-authorization:")
                    )
                ]
                upstream_writer.write(
                    (
                        f"{method} {path} {version}\r\n"
                        + "\r\n".join(headers)
                        + (
                            "\r\nConnection: Upgrade\r\n\r\n"
                            if websocket_upgrade
                            else "\r\nConnection: close\r\n\r\n"
                        )
                    ).encode("latin-1")
                )
                await upstream_writer.drain()
            await writer.drain()
            tasks = {
                asyncio.create_task(_pump(reader, upstream_writer)),
                asyncio.create_task(_pump(upstream_reader, writer)),
            }
            done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in pending:
                task.cancel()
            await asyncio.gather(*done, *pending, return_exceptions=True)
        except (ValueError, UnicodeError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            self.blocked_count += 1
            with suppress(OSError):
                writer.write(self._forbidden)
                await writer.drain()
        finally:
            if upstream is not None:
                upstream.close()
                with suppress(OSError):
                    await upstream.wait_closed()
            writer.close()
            with suppress(OSError):
                await writer.wait_closed()
