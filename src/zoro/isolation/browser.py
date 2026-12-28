"""D118: one knight's browser inside Phase 8 isolation, driven from the host.

A session is one long-lived WSL2 systemd unit (its own cgroup, `zoro-p8-<id>`) that runs the trusted
launcher's browser plane: the owner's pinned Chromium in its own Bubblewrap sandbox with no network.
The only link is that unit's own stdio, carrying bounded frames:

- CDP: host Playwright's messages go to the launcher, which passes only allowlisted (some narrowed)
  methods to the browser's private CDP pipe (`guest.cdp_filter`); the browser's replies and events
  come back as untrusted data. On the host they reach Playwright through a single-use loopback
  WebSocket on an unguessable path, accepted once and closed with the session.
- Egress: each connection the browser makes to its in-sandbox proxy becomes a channel that ends at
  the knight's own `BrowserEgressGate`, which applies the existing destination trust to every
  request, redirect and subrequest. The session has no other route out.

Nothing here runs a host browser. Teardown closes the link, stops the unit (killing every
descendant) and verifies it is gone, even if it is cancelled again meanwhile.
"""

import asyncio
import base64
import contextlib
import hashlib
import json
import secrets
import struct
from collections.abc import Awaitable, Callable, Iterator
from typing import Any, Protocol, Self
from urllib.parse import urlsplit
from uuid import uuid4

from zoro.isolation.models import BrowserLimits, BrowserRuntime
from zoro.tools.base import ToolError

READY, CDP_MORE, CDP_END, OPEN, DATA, CLOSE, EXIT = 1, 2, 3, 16, 17, 18, 32
HEADER = struct.Struct(">BII")
FRAME_MAX = 65536
CDP_MAX = 16 * 1024 * 1024
MAX_CHANNELS = 32
CHANNEL_BYTES = 64 * 1024 * 1024
SESSION_BYTES = 512 * 1024 * 1024
CHANNEL_FRAMES = 256
PENDING_MESSAGES = 64
START_S = 90.0  # Pin verification hashes the whole runtime before the browser starts.
STOP_S = 10.0
REFUSALS = {
    "browser_runtime_unavailable": "No pinned isolated browser is installed",
    "browser_runtime_untrusted": "The isolated browser's files are not root-owned and read-only",
    "browser_runtime_mismatch": "The isolated browser does not match its pinned record",
    "browser_runtime_refused": "The isolated browser record is not valid",
    "isolation_launch_refused": "Isolation refused to start the browser",
    "isolation_runtime_refused": "Isolation refused to start the browser",
    "isolation_runtime_hash_refused": "Isolation refused to start the browser",
}
_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


def encode_frame(kind: int, channel: int, payload: bytes = b"") -> bytes:
    if len(payload) > FRAME_MAX:
        raise ValueError("Frame too large")
    return HEADER.pack(kind, channel, len(payload)) + payload


async def read_frame(reader: asyncio.StreamReader) -> tuple[int, int, bytes]:
    kind, channel, length = HEADER.unpack(await reader.readexactly(HEADER.size))
    if length > FRAME_MAX:
        raise ValueError("Frame too large")
    return kind, channel, (await reader.readexactly(length) if length else b"")


def cdp_chunks(data: bytes) -> Iterator[tuple[int, bytes]]:
    if len(data) > CDP_MAX:
        raise ValueError("CDP message too large")
    chunks = [data[i : i + FRAME_MAX] for i in range(0, len(data), FRAME_MAX)] or [b""]
    for index, chunk in enumerate(chunks):
        yield (CDP_END if index == len(chunks) - 1 else CDP_MORE), chunk


def gate_address(proxy_url: str) -> tuple[str, int]:
    parts = urlsplit(proxy_url)
    if parts.hostname != "127.0.0.1" or parts.port is None:
        raise ValueError("The trust gate listens on host loopback only")
    return parts.hostname, parts.port


class Transport(Protocol):
    """The host's ends of one session's stdio."""

    reader: asyncio.StreamReader
    writer: Any

    def problem(self) -> str: ...

    async def stop(self) -> None: ...


Launch = Callable[[dict[str, Any]], Awaitable[Transport]]


class CdpEndpoint:
    """A single-use loopback WebSocket for host Playwright: one client, on an unguessable path,
    after which the listener closes. Messages are bounded both ways."""

    def __init__(self, on_message: Callable[[bytes], Awaitable[None]]):
        self._on_message = on_message
        self._token = secrets.token_hex(16)
        self._server: asyncio.Server | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._pending: list[bytes] = []
        self._taken = False
        self._url = ""
        self.closed = asyncio.Event()

    @property
    def url(self) -> str:
        return self._url

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", 0)
        port = self._server.sockets[0].getsockname()[1]
        self._url = f"ws://127.0.0.1:{port}/devtools/browser/{self._token}"

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if self._taken:
            writer.close()
            return
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 10)
        except (TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            writer.close()
            return
        lines = head.decode("latin-1").split("\r\n")
        headers = {
            name.strip().lower(): value.strip()
            for name, _, value in (line.partition(":") for line in lines[1:] if line)
        }
        key = headers.get("sec-websocket-key", "")
        if (
            self._taken
            or lines[0] != f"GET /devtools/browser/{self._token} HTTP/1.1"
            or headers.get("upgrade", "").lower() != "websocket"
            or not key
        ):
            writer.write(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
            with contextlib.suppress(OSError):
                await writer.drain()
            writer.close()
            return
        self._taken = True
        if self._server is not None:
            self._server.close()  # Exactly one client, ever.
        accept = base64.b64encode(hashlib.sha1((key + _GUID).encode()).digest()).decode()
        writer.write(
            (
                "HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
                f"Connection: Upgrade\r\nSec-WebSocket-Accept: {accept}\r\n\r\n"
            ).encode()
        )
        self._writer = writer
        pending, self._pending = self._pending, []
        for message in pending:
            self._write_message(message)
        await writer.drain()
        try:
            await self._receive(reader, writer)
        except (asyncio.IncompleteReadError, ConnectionError, OSError, ValueError):
            pass
        finally:
            self.closed.set()
            writer.close()

    async def _receive(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        message = bytearray()
        while True:
            first, second = await reader.readexactly(2)
            opcode, masked, size = first & 0x0F, second & 0x80, second & 0x7F
            if not masked:
                raise ValueError("Client frames are masked")
            if size == 126:
                size = int.from_bytes(await reader.readexactly(2), "big")
            elif size == 127:
                size = int.from_bytes(await reader.readexactly(8), "big")
            if size + len(message) > CDP_MAX:
                raise ValueError("Message too large")
            mask = await reader.readexactly(4)
            data = bytes(b ^ mask[i % 4] for i, b in enumerate(await reader.readexactly(size)))
            if opcode == 0x8:
                return
            if opcode == 0x9:
                writer.write(bytes([0x8A, len(data)]) + data if len(data) < 126 else b"")
                continue
            if opcode in (0x0, 0x1, 0x2):
                message.extend(data)
                if first & 0x80:
                    await self._on_message(bytes(message))
                    message.clear()

    def _write_message(self, data: bytes) -> None:
        assert self._writer is not None
        size = len(data)
        if size < 126:
            head = bytes([0x81, size])
        elif size < 65536:
            head = bytes([0x81, 126]) + size.to_bytes(2, "big")
        else:
            head = bytes([0x81, 127]) + size.to_bytes(8, "big")
        self._writer.write(head + data)

    async def send(self, data: bytes) -> None:
        if self._writer is None:
            if len(self._pending) >= PENDING_MESSAGES:
                raise ValueError("Too many messages before the client connected")
            self._pending.append(data)
            return
        self._write_message(data)
        await self._writer.drain()

    async def close(self) -> None:
        if self._server is not None:
            self._server.close()
        if self._writer is not None:
            self._writer.close()
        self.closed.set()


class _Channel:
    def __init__(self) -> None:
        self.inbound: asyncio.Queue[bytes | None] = asyncio.Queue(maxsize=CHANNEL_FRAMES)
        self.task: asyncio.Task[None] | None = None


class IsolatedBrowserSession:
    """One knight's isolated browser. `controller` is the knight's own `WslIsolation` (its WSL
    control commands and trusted runtime delivery); `egress` is the knight's own trust gate."""

    def __init__(
        self,
        controller: Any,
        runtime: BrowserRuntime,
        limits: BrowserLimits,
        egress: tuple[str, int],
        *,
        launch: Launch | None = None,
    ):
        self.controller, self.runtime, self.limits, self.egress = (
            controller,
            runtime,
            limits,
            egress,
        )
        self._launch = launch or self._wsl_launch
        self._transport: Transport | None = None
        self._endpoint: CdpEndpoint | None = None
        self._pump: asyncio.Task[None] | None = None
        self._channels: dict[int, _Channel] = {}
        self._write_lock = asyncio.Lock()
        self._bytes = 0
        self.exit: dict[str, Any] | None = None
        self.ended = asyncio.Event()
        self.unit: str | None = None  # The systemd unit (for independent teardown checks).

    def envelope(self, *, check_only: bool = False) -> dict[str, Any]:
        return {
            "profile": "browser",
            "browser": self.runtime.model_dump(),
            "limits": self.limits.model_dump(),
            "check_only": check_only,
        }

    @property
    def cdp_url(self) -> str:
        if self._endpoint is None:
            raise ToolError("browser_closed", "The isolated browser is not running")
        return self._endpoint.url

    async def __aenter__(self) -> Self:
        try:
            self._transport = await self._launch(self.envelope())
            await self._await_ready(self._transport)
            self._endpoint = CdpEndpoint(self._from_playwright)
            await self._endpoint.start()
            self._pump = asyncio.get_running_loop().create_task(self._run())
            return self
        except BaseException:
            await self.aclose()
            raise

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    @staticmethod
    def refusal(transport: Transport) -> ToolError:
        text = transport.problem()
        for code, message in REFUSALS.items():
            if code in text:
                return ToolError(code, message)
        return ToolError("browser_session_failed", "The isolated browser did not start")

    async def _await_ready(self, transport: Transport) -> None:
        try:
            async with asyncio.timeout(START_S):
                kind, _, _ = await read_frame(transport.reader)
        except (asyncio.IncompleteReadError, ConnectionError):
            await transport.stop()
            raise self.refusal(transport) from None
        if kind != READY:
            raise ToolError("browser_session_failed", "The isolated browser did not start")

    async def _send(self, kind: int, channel: int, payload: bytes = b"") -> None:
        transport = self._transport
        if transport is None:
            return
        async with self._write_lock:
            transport.writer.write(encode_frame(kind, channel, payload))
            await transport.writer.drain()

    async def _from_playwright(self, data: bytes) -> None:
        for kind, chunk in cdp_chunks(data):
            await self._send(kind, 0, chunk)

    async def _run(self) -> None:
        assert self._transport is not None and self._endpoint is not None
        buffer = bytearray()
        try:
            while True:
                kind, channel, payload = await read_frame(self._transport.reader)
                if kind in (CDP_MORE, CDP_END):
                    if len(buffer) + len(payload) > CDP_MAX:
                        break
                    buffer.extend(payload)
                    if kind == CDP_END:
                        await self._endpoint.send(bytes(buffer))
                        buffer.clear()
                elif kind == OPEN:
                    self._open(channel)
                elif kind in (DATA, CLOSE):
                    self._deliver(channel, payload if kind == DATA else None)
                elif kind == EXIT:
                    self.exit = json.loads(payload or b"{}")
                    break
                else:
                    break
        except (asyncio.IncompleteReadError, ConnectionError, OSError, ValueError):
            pass
        finally:
            self.ended.set()
            await self._endpoint.close()  # Playwright sees the browser gone; nothing reconnects.

    def _open(self, channel: int) -> None:
        if channel in self._channels or len(self._channels) >= MAX_CHANNELS:
            asyncio.get_running_loop().create_task(self._send(CLOSE, channel))
            return
        record = self._channels[channel] = _Channel()
        record.task = asyncio.get_running_loop().create_task(self._egress(channel, record))

    def _deliver(self, channel: int, data: bytes | None) -> None:
        record = self._channels.get(channel)
        if record is None:
            return
        try:
            record.inbound.put_nowait(data)
        except asyncio.QueueFull:
            if record.task is not None:
                record.task.cancel()  # Bounded: a flooding channel is closed, never buffered.

    async def _egress(self, channel: int, record: _Channel) -> None:
        """Browser connection -> the knight's own trust gate, which decides every request."""
        upstream: asyncio.StreamWriter | None = None
        try:
            reader, writer = await asyncio.wait_for(asyncio.open_connection(*self.egress), 5)
            upstream = writer

            async def down() -> None:
                sent = 0
                while data := await reader.read(FRAME_MAX):
                    sent += len(data)
                    self._bytes += len(data)
                    if sent > CHANNEL_BYTES or self._bytes > SESSION_BYTES:
                        return
                    await self._send(DATA, channel, data)

            async def up() -> None:
                received = 0
                while (data := await record.inbound.get()) is not None:
                    received += len(data)
                    if received > CHANNEL_BYTES:
                        return
                    writer.write(data)
                    await writer.drain()

            tasks = {asyncio.create_task(down()), asyncio.create_task(up())}
            try:
                await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
        except (OSError, TimeoutError, ConnectionError):
            pass
        finally:
            self._channels.pop(channel, None)
            if upstream is not None:
                upstream.close()
            with contextlib.suppress(OSError, ConnectionError, RuntimeError):
                await self._send(CLOSE, channel)

    async def aclose(self) -> None:
        """Close the link, stop the unit and every descendant, verify. A cancellation meanwhile
        does not abandon it; it is re-raised once teardown has finished."""
        work = asyncio.get_running_loop().create_task(self._close())
        interrupted = False
        while not work.done():
            try:
                await asyncio.shield(work)
            except asyncio.CancelledError:
                interrupted = True
        if interrupted:
            raise asyncio.CancelledError
        work.result()

    async def _close(self) -> None:
        transport, self._transport = self._transport, None
        if self._endpoint is not None:
            await self._endpoint.close()
        if transport is not None:
            with contextlib.suppress(OSError, ConnectionError, RuntimeError):
                transport.writer.close()  # End of input: the launcher stops the browser.
            if self._pump is not None:
                await asyncio.wait({self._pump}, timeout=STOP_S)
        tasks = [record.task for record in self._channels.values() if record.task is not None]
        if self._pump is not None:
            tasks.append(self._pump)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.ended.set()
        if transport is not None:
            await transport.stop()

    # ------------------------------------------------------------------ production launch

    async def _wsl_launch(self, envelope: dict[str, Any]) -> Transport:
        from zoro.isolation.backend import BOOTSTRAP

        controller, limits = self.controller, self.limits
        unit = "zoro-p8-" + uuid4().hex + ".service"
        self.unit = unit
        sources = await asyncio.to_thread(controller._runtime_sources)
        tmp_bytes = limits.tmp_mb * 1024 * 1024
        command = [
            *controller._prefix(),
            "/usr/bin/env",
            "-i",
            "PATH=/usr/bin:/bin",
            "/usr/bin/systemd-run",
            "--quiet",
            "--wait",
            "--pipe",
            "--collect",
            "--service-type=exec",
            "--unit=" + unit,
            "-p",
            "RuntimeDirectory=" + unit.removesuffix(".service"),
            "-p",
            f"MemoryMax={limits.memory_mb * 1024 * 1024}",
            "-p",
            "MemorySwapMax=0",
            "-p",
            "MemoryAccounting=yes",
            "-p",
            "OOMPolicy=kill",
            "-p",
            f"CPUQuota={limits.cpu_percent}%",
            "-p",
            f"TasksMax={limits.tasks}",
            "-p",
            f"RuntimeMaxSec={limits.seconds}",
            "-p",
            "TimeoutStopSec=2",
            "-p",
            "KillMode=control-group",
            "-p",
            "SendSIGKILL=yes",
            "-p",
            "LimitCORE=0",
            "-p",
            "NoNewPrivileges=yes",
            "-p",
            "RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6 AF_NETLINK",
            "-p",
            "SystemCallArchitectures=native",
            "-p",
            f"LimitFSIZE={tmp_bytes}",
            "/usr/bin/env",
            "-i",
            "PATH=/usr/bin:/bin",
            "/usr/bin/python3",
            "-I",
            "-c",
            BOOTSTRAP,
            *(hashlib.sha256(data).hexdigest() for data in sources.values()),
        ]
        try:
            process = await asyncio.create_subprocess_exec(
                *command,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                limit=FRAME_MAX * 2,
            )
        except OSError as exc:
            raise ToolError("isolation_unavailable", "WSL2 isolation unavailable") from exc
        transport = _WslTransport(process, controller, unit)
        payload = dict(envelope)
        payload["runtime"] = "/run/" + unit.removesuffix(".service")
        payload.update(
            {name: base64.b64encode(data).decode("ascii") for name, data in sources.items()}
        )
        try:
            assert process.stdin is not None
            process.stdin.write(json.dumps(payload).encode("utf-8") + b"\n")
            await process.stdin.drain()
        except BaseException:
            await transport.stop()
            raise
        return transport


class _WslTransport:
    def __init__(self, process: asyncio.subprocess.Process, controller: Any, unit: str):
        assert process.stdout is not None and process.stderr is not None
        self.process, self.controller, self.unit = process, controller, unit
        self.reader: asyncio.StreamReader = process.stdout
        self.writer = process.stdin
        self._stderr = bytearray()
        self._errors = asyncio.get_running_loop().create_task(self._collect(process.stderr))
        self._stopped = False

    async def _collect(self, stream: asyncio.StreamReader) -> None:
        while chunk := await stream.read(4096):
            self._stderr.extend(chunk[: max(0, 4096 - len(self._stderr))])

    def problem(self) -> str:
        return self._stderr.decode("utf-8", errors="replace")

    async def stop(self) -> None:
        """Stop and verify the unit (every descendant is in its cgroup). Idempotent."""
        if self._stopped:
            return
        self._stopped = True
        with contextlib.suppress(OSError, ConnectionError, RuntimeError):
            if self.writer is not None:
                self.writer.close()
        try:
            async with asyncio.timeout(STOP_S):
                await self.process.wait()
        except TimeoutError:
            pass
        try:
            await self.controller._stop(self.unit)
        finally:
            await self.controller._reap(self.process)
            await asyncio.gather(self._errors, return_exceptions=True)


async def check_runtime(
    controller: Any,
    runtime: BrowserRuntime,
    *,
    launch: Launch | None = None,
    limits: BrowserLimits | None = None,
) -> None:
    """Readiness: the pinned runtime is present, root-owned, hash-identical and reports its exact
    version inside isolation. Raises a visible ToolError otherwise. Starts no browser."""
    session = IsolatedBrowserSession(
        controller, runtime, limits or BrowserLimits(), ("127.0.0.1", 9), launch=launch
    )
    transport = await session._launch(session.envelope(check_only=True))
    try:
        try:
            async with asyncio.timeout(START_S):
                kind, _, payload = await read_frame(transport.reader)
        except (asyncio.IncompleteReadError, ConnectionError):
            await transport.stop()
            raise IsolatedBrowserSession.refusal(transport) from None
        if kind != EXIT or json.loads(payload or b"{}").get("code") != 0:
            raise ToolError("browser_runtime_unavailable", REFUSALS["browser_runtime_unavailable"])
    finally:
        await transport.stop()
