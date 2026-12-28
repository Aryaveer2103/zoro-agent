"""Real Chromium proves the production gate blocks redirects and page-initiated traffic."""

import asyncio
import socket

import pytest

from zoro.agent.runtime import AgentRuntime
from zoro.agent.state import AgentState
from zoro.intelligence.generative.base import Generation
from zoro.policy.approvals import ApprovalDecision
from zoro.tools.base import ToolError
from zoro.tools.browser import egress
from zoro.tools.browser.egress import BrowserEgressGate
from zoro.tools.browser.playwright_backend import PlaywrightBackend
from zoro.tools.browser.tools import register_browser_tools
from zoro.tools.browser.trust import DestinationTrust
from zoro.tools.registry import ToolRegistry

pytestmark = pytest.mark.browser


@pytest.fixture
async def sites():
    reached = []

    async def private(reader, writer):
        await reader.readuntil(b"\r\n\r\n")
        reached.append("private")
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 7\r\nConnection: close\r\n\r\nPRIVATE")
        await writer.drain()
        writer.close()

    target = await asyncio.start_server(private, "127.0.0.1", 0)
    target_url = f"http://127.0.0.1:{target.sockets[0].getsockname()[1]}"

    async def public(reader, writer):
        header = await reader.readuntil(b"\r\n\r\n")
        path = header.split(b" ")[1]
        if path == b"/redirect":
            payload = (
                f"HTTP/1.1 302 Found\r\nLocation: {target_url}/private\r\n"
                "Content-Length: 0\r\nConnection: close\r\n\r\n"
            ).encode()
        elif path == b"/secure-redirect":
            payload = (
                f"HTTP/1.1 302 Found\r\nLocation: https://127.0.0.1:"
                f"{target_url.rsplit(':', 1)[1]}/private\r\n"
                "Content-Length: 0\r\nConnection: close\r\n\r\n"
            ).encode()
        elif path == b"/chain":
            payload = (
                b"HTTP/1.1 302 Found\r\nLocation: /redirect\r\n"
                b"Content-Length: 0\r\nConnection: close\r\n\r\n"
            )
        elif path == b"/metadata":
            payload = (
                b"HTTP/1.1 302 Found\r\nLocation: http://169.254.169.254/latest/meta-data/\r\n"
                b"Content-Length: 0\r\nConnection: close\r\n\r\n"
            )
        elif path == b"/plain":
            body = b"<title>Plain</title><main>Plain</main>"
            payload = (
                b"HTTP/1.1 200 OK\r\nContent-Length: "
                + str(len(body)).encode()
                + b"\r\nConnection: close\r\n\r\n"
                + body
            )
        else:
            body = (
                f"<title>Safe</title><main><a href='{target_url}/private'>Go</a>"
                f"<img src='{target_url}/image'><iframe src='{target_url}/frame'></iframe>"
                f"<script>fetch('{target_url}/api').catch(() => {{}});"
                f"new WebSocket('ws://127.0.0.1:{target_url.rsplit(':', 1)[1]}/ws');</script>"
                "</main>"
            ).encode()
            payload = (
                b"HTTP/1.1 200 OK\r\nContent-Length: "
                + str(len(body)).encode()
                + b"\r\nConnection: close\r\n\r\n"
                + body
            )
        writer.write(payload)
        await writer.drain()
        writer.close()

    origin = await asyncio.start_server(public, "127.0.0.1", 0)
    origin_url = f"http://127.0.0.1:{origin.sockets[0].getsockname()[1]}"
    try:
        yield origin_url, target_url, reached
    finally:
        origin.close()
        target.close()
        await origin.wait_closed()
        await target.wait_closed()


@pytest.mark.parametrize("path", ["/redirect", "/secure-redirect", "/chain", "/metadata"])
async def test_trusted_page_cannot_redirect_to_untrusted_private_destination(sites, tmp_path, path):
    origin, _, reached = sites
    async with PlaywrightBackend(artifact_dir=tmp_path, trusted_destinations=(origin,)) as browser:
        with pytest.raises(ToolError) as blocked:
            await browser.navigate(origin + path)
        assert browser._gate.checked_count >= 1
        assert browser._gate.blocked_count >= 1
    assert blocked.value.code == "network_trust_blocked"
    assert reached == []


async def test_public_initial_url_redirect_to_private_is_blocked(sites, tmp_path, monkeypatch):
    origin, _, reached = sites
    port = int(origin.rsplit(":", 1)[1])
    real_lookup = DestinationTrust._lookup
    real_connect = asyncio.open_connection

    async def fixture_lookup(self, host, requested_port):
        if host == "public.test":
            return [(socket.AF_INET, "93.184.215.14")]
        return await real_lookup(self, host, requested_port)

    async def fixture_connect(host, requested_port, **kwargs):
        # The test-only transport serves the public address from our local fixture.
        if host == "93.184.215.14" and requested_port == port:
            host = "127.0.0.1"
        return await real_connect(host, requested_port, **kwargs)

    monkeypatch.setattr(DestinationTrust, "_lookup", fixture_lookup)
    monkeypatch.setattr(egress.asyncio, "open_connection", fixture_connect)
    async with PlaywrightBackend(artifact_dir=tmp_path) as browser:
        with pytest.raises(ToolError) as blocked:
            await browser.navigate(f"http://public.test:{port}/redirect")
        assert browser._gate.checked_count >= 1
        assert browser._gate.blocked_count >= 1
    assert blocked.value.code == "network_trust_blocked"
    assert reached == []


async def test_websocket_handshake_to_private_destination_is_blocked(sites, tmp_path):
    origin, target, reached = sites
    async with PlaywrightBackend(artifact_dir=tmp_path, trusted_destinations=(origin,)) as browser:
        await browser.navigate(origin + "/plain")
        before = browser._gate.blocked_count
        target_port = target.rsplit(":", 1)[1]
        await browser._page.evaluate(
            "port => { const socket = new WebSocket(`ws://127.0.0.1:${port}/ws`); "
            "socket.onerror = () => {}; }",
            int(target_port),
        )
        await asyncio.sleep(0.3)
        assert browser._gate.blocked_count > before
    assert reached == []


async def test_page_subresource_cannot_reach_untrusted_private_destination(sites, tmp_path):
    origin, _, reached = sites
    async with PlaywrightBackend(artifact_dir=tmp_path, trusted_destinations=(origin,)) as browser:
        page = await browser.navigate(origin + "/page")
        assert page.title == "Safe"
        await asyncio.sleep(0.2)
        assert browser._gate.blocked_count >= 1
    assert reached == []


@pytest.mark.parametrize(
    "status,background_status", [(200, 403), (200, 503), (403, 403), (503, 503)]
)
async def test_unrelated_gate_failure_does_not_relabel_main_navigation(
    tmp_path, status, background_status
):
    requested = asyncio.Event()
    release = asyncio.Event()

    async def respond(reader, writer):
        await reader.readuntil(b"\r\n\r\n")
        requested.set()
        await release.wait()
        writer.write(
            f"HTTP/1.1 {status} Site Error\r\nContent-Length: 0\r\n"
            "Connection: close\r\n\r\n".encode()
        )
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(respond, "127.0.0.1", 0)
    origin = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        closed_port = probe.getsockname()[1]
    failed_origin = f"http://127.0.0.1:{closed_port}"
    try:
        async with PlaywrightBackend(
            artifact_dir=tmp_path, trusted_destinations=(origin, failed_origin)
        ) as browser:
            navigation = asyncio.create_task(browser.navigate(origin + "/status"))
            await asyncio.wait_for(requested.wait(), 5)
            background_url = (
                "http://127.0.0.1:1/blocked" if background_status == 403 else failed_origin
            )
            reader, writer = await asyncio.open_connection(
                "127.0.0.1", int(browser._gate.proxy_url.rsplit(":", 1)[1])
            )
            writer.write(
                f"GET {background_url} HTTP/1.1\r\nHost: 127.0.0.1\r\n"
                "Connection: close\r\n\r\n".encode()
            )
            await writer.drain()
            assert (await reader.readuntil(b"\r\n\r\n")).startswith(
                f"HTTP/1.1 {background_status}".encode()
            )
            writer.close()
            await writer.wait_closed()
            release.set()
            if status == 200:
                page = await navigation
                assert page.url == origin + "/status"
            else:
                with pytest.raises(ToolError) as outcome:
                    await navigation
                assert outcome.value.code == "http_error"
                assert f"HTTP {status}" in str(outcome.value)
    finally:
        release.set()
        server.close()
        await server.wait_closed()


async def test_dns_rebinding_between_preflight_and_proxy_is_blocked(monkeypatch, tmp_path):
    checks = 0

    async def changing_answer(self, host, port):
        nonlocal checks
        if host == "rebinding.test":
            checks += 1
            return [(2, "93.184.215.14" if checks == 1 else "127.0.0.1")]
        return [(2, "93.184.215.14")]

    monkeypatch.setattr(DestinationTrust, "_lookup", changing_answer)
    async with PlaywrightBackend(artifact_dir=tmp_path) as browser:
        with pytest.raises(ToolError) as blocked:
            await browser.navigate("http://rebinding.test/")
    assert blocked.value.code == "network_trust_blocked"
    assert checks >= 2


async def test_approval_cannot_authorize_private_link_destination(sites, tmp_path):
    origin, _, reached = sites
    async with PlaywrightBackend(artifact_dir=tmp_path, trusted_destinations=(origin,)) as browser:
        page = await browser.navigate(origin + "/page")
        link = next(element for element in page.elements if element.role == "link")

        class Model:
            def __init__(self):
                self.calls = 0

            async def generate(self, request):
                self.calls += 1
                if self.calls == 1:
                    return Generation(
                        data={
                            "kind": "tool",
                            "call": {"name": "browser.click", "arguments": {"element_id": link.id}},
                        }
                    )
                return Generation(data={"kind": "finish", "result": "blocked"})

        async def approve(pending):
            return ApprovalDecision(call_id=pending.call.id, approved=True)

        registry = ToolRegistry()
        register_browser_tools(registry, browser)
        state = await AgentRuntime(Model(), registry, approval=approve).run(AgentState(goal="go"))
    assert state.observations[0].error.code == "network_trust_blocked"
    assert reached == []


async def test_gate_forwards_approved_origin_post_body_once():
    received = []

    async def respond(reader, writer):
        head = await reader.readuntil(b"\r\n\r\n")
        length = int(
            next(
                line.split(b": ")[1]
                for line in head.split(b"\r\n")
                if line.lower().startswith(b"content-length:")
            )
        )
        received.append(await reader.readexactly(length))
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nOK")
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(respond, "127.0.0.1", 0)
    origin = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"
    gate = BrowserEgressGate(DestinationTrust((origin,)))
    await gate.start()
    try:
        reader, writer = await asyncio.open_connection(
            "127.0.0.1", int(gate.proxy_url.rsplit(":", 1)[1])
        )
        writer.write(
            (
                f"POST {origin}/submit HTTP/1.1\r\nHost: 127.0.0.1\r\n"
                "Content-Length: 7\r\nConnection: close\r\n\r\npayload"
            ).encode()
        )
        await writer.drain()
        assert (await reader.read()).endswith(b"OK")
        writer.close()
        await writer.wait_closed()
    finally:
        await gate.close()
        server.close()
        await server.wait_closed()
    assert received == [b"payload"]


async def test_gate_connect_tunnel_uses_checked_origin():
    async def respond(reader, writer):
        assert await reader.readexactly(4) == b"PING"
        writer.write(b"PONG")
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(respond, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    gate = BrowserEgressGate(DestinationTrust((f"https://127.0.0.1:{port}",)))
    await gate.start()
    try:
        reader, writer = await asyncio.open_connection(
            "127.0.0.1", int(gate.proxy_url.rsplit(":", 1)[1])
        )
        writer.write(f"CONNECT 127.0.0.1:{port} HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n".encode())
        await writer.drain()
        assert (await reader.readuntil(b"\r\n\r\n")).startswith(b"HTTP/1.1 200")
        writer.write(b"PING")
        await writer.drain()
        assert await reader.readexactly(4) == b"PONG"
        writer.close()
        await writer.wait_closed()
    finally:
        await gate.close()
        server.close()
        await server.wait_closed()


async def test_gate_preserves_websocket_upgrade_headers_for_allowed_origin():
    async def respond(reader, writer):
        head = (await reader.readuntil(b"\r\n\r\n")).lower()
        status = (
            b"101 Switching Protocols" if b"connection: upgrade\r\n" in head else b"400 Bad Request"
        )
        writer.write(b"HTTP/1.1 " + status + b"\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(respond, "127.0.0.1", 0)
    origin = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"
    gate = BrowserEgressGate(DestinationTrust((origin,)))
    await gate.start()
    try:
        reader, writer = await asyncio.open_connection(
            "127.0.0.1", int(gate.proxy_url.rsplit(":", 1)[1])
        )
        writer.write(
            (
                f"GET {origin}/socket HTTP/1.1\r\nHost: 127.0.0.1\r\n"
                "Upgrade: websocket\r\nConnection: Upgrade\r\n\r\n"
            ).encode()
        )
        await writer.drain()
        assert (await reader.readuntil(b"\r\n\r\n")).startswith(b"HTTP/1.1 101")
        writer.close()
        await writer.wait_closed()
    finally:
        await gate.close()
        server.close()
        await server.wait_closed()
