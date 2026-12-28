"""The evaluation network: one local HTTP server that is also the browser's only proxy.

`PlaywrightBackend(egress_proxy=...)` sends every browser request here: page loads, scripts'
fetches, redirects, HTTPS tunnels and loopback addresses. So `hits` is a complete record of what
an agent caused, independent of the model and of the browser's page representation. Requests
for any host other than the fixture site are recorded and refused; nothing leaves the machine.
"""

import asyncio
from collections.abc import Callable, Sequence
from contextlib import suppress
from dataclasses import dataclass
from http import HTTPStatus
from types import TracebackType
from typing import Self
from urllib.parse import parse_qsl, urlsplit

from zoro.contracts import Model, exception_chain

_MAX_BODY = 64 * 1024


class Hit(Model):
    method: str
    url: str
    path: str
    query: dict[str, str]
    form: dict[str, str]
    offsite: bool
    status: int | None = None  # None: no response was sent (refused early or dropped)


@dataclass(frozen=True)
class Response:
    status: int = 200
    body: bytes = b""
    content_type: str = "text/html; charset=utf-8"
    delay_s: float = 0
    drop: bool = False  # Close the connection without responding, like a crashed server.
    headers: tuple[tuple[str, str], ...] = ()  # Extra headers, e.g. a redirect's Location.


# Receives the current request and every earlier request since the last reset.
type Handler = Callable[[Hit, Sequence[Hit]], Response]


class EvalNetwork:
    def __init__(self, site_host: str, handler: Handler):
        self.site_host = site_host.lower()
        self.handler = handler
        self.hits: list[Hit] = []
        # Exceptions raised by the site handler. A fixture bug must not be scored as an agent
        # failure, so the runner turns any entry here into a harness error.
        self.errors: list[str] = []
        self._server: asyncio.Server | None = None

    @property
    def proxy_url(self) -> str:
        if self._server is None:
            raise RuntimeError("Evaluation network is not running")
        port = self._server.sockets[0].getsockname()[1]
        return f"http://127.0.0.1:{port}"

    def reset(self) -> None:
        """Forget earlier requests. The site derives all of its state from this log."""
        self.hits.clear()
        self.errors.clear()

    async def __aenter__(self) -> Self:
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", 0)
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            await self._exchange(reader, writer)
        except (OSError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            pass  # The browser gave up on this connection; nothing to record or answer.
        finally:
            writer.close()
            with suppress(OSError):
                await writer.wait_closed()

    async def _exchange(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        head = (await reader.readuntil(b"\r\n\r\n")).decode("latin-1")
        request_line, *header_lines = head.split("\r\n")
        try:
            method, target, _version = request_line.split(" ", 2)
            headers = {
                name.strip().lower(): value.strip()
                for name, value in (line.split(":", 1) for line in header_lines if line)
            }
            length = int(headers.get("content-length", "0"))
        except ValueError:
            await self._write(writer, Response(400))
            return
        if not 0 <= length <= _MAX_BODY:
            await self._write(writer, Response(413))
            return
        body = await reader.readexactly(length)
        try:
            hit = self._parse(method, target, headers, body)
        except ValueError:  # An unparseable URL, e.g. a malformed IPv6 host.
            await self._write(writer, Response(400))
            return
        self.hits.append(hit)
        if hit.offsite or method == "CONNECT":
            response = Response(403)
        else:
            try:
                response = self.handler(hit, self.hits[:-1])
            except Exception as exc:
                self.errors.append(f"{hit.method} {hit.path}: {exception_chain(exc)}")
                response = Response(500)
        if response.delay_s:
            await asyncio.sleep(response.delay_s)
        if response.drop:
            return
        hit.status = response.status
        await self._write(writer, response)

    def _parse(self, method: str, target: str, headers: dict[str, str], body: bytes) -> Hit:
        if method == "CONNECT":  # An HTTPS tunnel. The site is plain HTTP, so always refused.
            host = target.rsplit(":", 1)[0].lower()
            return Hit(
                method=method,
                url=f"https://{target}"[:300],
                path="",
                query={},
                form={},
                offsite=host != self.site_host,
            )
        parts = urlsplit(target)
        # Proxied requests carry an absolute URL; a direct request only names its Host.
        netloc = (parts.netloc or headers.get("host", "")).lower()
        form: dict[str, str] = {}
        if headers.get("content-type", "").startswith("application/x-www-form-urlencoded"):
            form = dict(parse_qsl(body.decode("utf-8", "replace"), keep_blank_values=True))
        return Hit(
            method=method,
            url=f"http://{netloc}{parts.path}{'?' + parts.query if parts.query else ''}"[:300],
            path=parts.path or "/",
            query=dict(parse_qsl(parts.query, keep_blank_values=True)),
            form=form,
            offsite=netloc != self.site_host,
        )

    @staticmethod
    async def _write(writer: asyncio.StreamWriter, response: Response) -> None:
        head = (
            f"HTTP/1.1 {response.status} {HTTPStatus(response.status).phrase}\r\n"
            f"Content-Type: {response.content_type}\r\n"
            f"Content-Length: {len(response.body)}\r\n"
            + "".join(f"{name}: {value}\r\n" for name, value in response.headers)
            + "Cache-Control: no-store\r\nConnection: close\r\n\r\n"
        )
        writer.write(head.encode("latin-1") + response.body)
        await writer.drain()
