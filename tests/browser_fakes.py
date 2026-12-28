"""Test-only stand-ins for the guest side of an isolated browser session (D118).

`MemoryTransport` connects `IsolatedBrowserSession` to an in-process fake guest that speaks the
same framed protocol the trusted guest launcher speaks: READY, CDP chunks, egress channels and
EXIT. The fake applies the real guest `cdp_filter`, so what reaches the "browser" is exactly
what the launcher would let through. Nothing here is production code; production always launches
the guest through WSL2/Bubblewrap.
"""

import asyncio
import json
from collections.abc import Callable
from typing import Any

from zoro.isolation import browser as host
from zoro.isolation import guest


class MemoryWriter:
    def __init__(self, reader: asyncio.StreamReader):
        self._reader = reader
        self.closed = False

    def write(self, data: bytes) -> None:
        if not self.closed:
            self._reader.feed_data(data)

    async def drain(self) -> None:
        await asyncio.sleep(0)

    def close(self) -> None:
        if not self.closed:
            self.closed = True
            self._reader.feed_eof()


class MemoryTransport:
    """What `launch` returns: the host's ends of the guest's stdio, plus stop."""

    def __init__(self, reader: asyncio.StreamReader, writer: MemoryWriter, guest: "FakeGuest"):
        self.reader, self.writer, self._guest = reader, writer, guest
        self.stopped = False

    def problem(self) -> str:
        return self._guest.refusal or ""

    async def stop(self) -> None:
        self.stopped = True
        self.writer.close()
        await self._guest.finished()


class FakeGuest:
    """Answers allowed CDP calls with {"method": ...}; records what the "browser" received.
    `refusal` makes it end before READY with that code, as the launcher does on stderr."""

    def __init__(self, *, refusal: str | None = None, browser: Callable[[dict], Any] | None = None):
        self.refusal = refusal
        self.received: list[dict[str, Any]] = []
        self.envelopes: list[dict[str, Any]] = []
        self.channels: dict[int, asyncio.StreamReader] = {}
        self._browser = browser
        self._task: asyncio.Task[None] | None = None
        self._out: MemoryWriter | None = None
        self._state = guest.cdp_state()
        self._next = 1

    async def launch(self, envelope: dict[str, Any]) -> MemoryTransport:
        self.envelopes.append(envelope)
        to_host, to_guest = asyncio.StreamReader(), asyncio.StreamReader()
        self._out = MemoryWriter(to_host)
        self._task = asyncio.get_running_loop().create_task(self._serve(to_guest, envelope))
        return MemoryTransport(to_host, MemoryWriter(to_guest), self)

    def send(self, kind: int, channel: int, payload: bytes) -> None:
        assert self._out is not None
        self._out.write(host.encode_frame(kind, channel, payload))

    def send_cdp(self, message: dict[str, Any]) -> None:
        for kind, chunk in host.cdp_chunks(json.dumps(message).encode()):
            self.send(kind, 0, chunk)

    def open_channel(self, data: bytes) -> int:
        channel = self._next
        self._next += 2
        self.channels[channel] = asyncio.StreamReader()
        self.send(host.OPEN, channel, b"")
        if data:
            self.send(host.DATA, channel, data)
        return channel

    async def _serve(self, reader: asyncio.StreamReader, envelope: dict[str, Any]) -> None:
        assert self._out is not None
        if self.refusal is not None:
            self._out.close()
            return
        if envelope.get("check_only"):
            self.send(host.EXIT, 0, json.dumps({"code": 0}).encode())
            self._out.close()
            return
        self.send(host.READY, 0, b"{}")
        buffer = bytearray()
        try:
            while True:
                kind, channel, payload = await host.read_frame(reader)
                if kind in (host.CDP_MORE, host.CDP_END):
                    buffer.extend(payload)
                    if kind == host.CDP_MORE:
                        continue
                    message = json.loads(bytes(buffer))
                    buffer.clear()
                    forward, refused = guest.cdp_filter(message, self._state)
                    if forward is None:
                        self.send_cdp(guest.cdp_refusal(message, refused or "refused"))
                        continue
                    self.received.append(forward)
                    reply = (
                        self._browser(forward) if self._browser else {"method": forward["method"]}
                    )
                    answer = {"id": forward["id"], "result": reply}
                    if "sessionId" in forward:
                        answer["sessionId"] = forward["sessionId"]
                    self.send_cdp(answer)
                elif kind == host.DATA and channel in self.channels:
                    self.channels[channel].feed_data(payload)
                elif kind == host.CLOSE and channel in self.channels:
                    self.channels[channel].feed_eof()
        except asyncio.IncompleteReadError:
            pass
        finally:
            self.send(host.EXIT, 0, json.dumps({"code": 0}).encode())
            self._out.close()

    async def finished(self) -> None:
        if self._task is not None:
            await asyncio.wait({self._task}, timeout=5)
