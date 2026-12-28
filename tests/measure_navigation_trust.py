"""Repeatable local overhead probe; run with `uv run python tests/measure_navigation_trust.py`."""

import asyncio
import json
import socket
import statistics
from time import perf_counter_ns

from zoro.tools.base import ToolError
from zoro.tools.browser.egress import BrowserEgressGate
from zoro.tools.browser.trust import DestinationTrust


def summary(samples):
    ordered = sorted(samples)
    return {
        "median_ms": round(statistics.median(ordered), 3),
        "p95_ms": round(ordered[int(len(ordered) * 0.95)], 3),
        "n": len(samples),
    }


class FixedTrust(DestinationTrust):
    async def _lookup(self, host, port):
        return [(socket.AF_INET, "93.184.215.14" if host == "example.com" else "127.0.0.1")]


async def request(origin, proxy=None):
    port = int(origin.rsplit(":", 1)[1])
    connect_port = int(proxy.rsplit(":", 1)[1]) if proxy else port
    reader, writer = await asyncio.open_connection("127.0.0.1", connect_port)
    path = origin + "/" if proxy else "/"
    writer.write(
        f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n\r\n".encode()
    )
    await writer.drain()
    response = await reader.read()
    writer.close()
    await writer.wait_closed()
    assert response.startswith(b"HTTP/1.1 200")


async def main():
    trust = FixedTrust()
    allowed, blocked = [], []
    for _ in range(1000):
        start = perf_counter_ns()
        await trust.check("https://example.com/path")
        allowed.append((perf_counter_ns() - start) / 1_000_000)
        start = perf_counter_ns()
        try:
            await trust.check("http://localhost/")
        except ToolError:
            pass
        blocked.append((perf_counter_ns() - start) / 1_000_000)

    async def respond(reader, writer):
        await reader.readuntil(b"\r\n\r\n")
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nOK")
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(respond, "127.0.0.1", 0)
    origin = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"
    gate = BrowserEgressGate(DestinationTrust((origin,)))
    await gate.start()
    direct, proxied = [], []
    try:
        for _ in range(50):
            start = perf_counter_ns()
            await request(origin)
            direct.append((perf_counter_ns() - start) / 1_000_000)
            start = perf_counter_ns()
            await request(origin, gate.proxy_url)
            proxied.append((perf_counter_ns() - start) / 1_000_000)
    finally:
        await gate.close()
        server.close()
        await server.wait_closed()
    print(
        json.dumps(
            {
                "preflight_public_fixed_dns": summary(allowed),
                "preflight_rejected_localhost": summary(blocked),
                "direct_loopback_get": summary(direct),
                "gated_loopback_get": summary(proxied),
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    asyncio.run(main())
