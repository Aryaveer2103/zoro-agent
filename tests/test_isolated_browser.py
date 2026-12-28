"""D118 isolated browser, offline: the guest's CDP allowlist, the bounded frame transport, the
host session and its single-use CDP endpoint, egress that ends only at the knight's own trust gate,
visible runtime refusals, and knights that get a browser only through isolation.

Real WSL2/Bubblewrap coverage is in test_isolated_browser_real.py; real Playwright traffic over the
bridge (with a test-only browser stand-in) is in test_isolated_browser_playwright.py.
"""

import asyncio
import base64
import hashlib
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest
from browser_fakes import FakeGuest

from zoro.execution.config import Phase8Config
from zoro.isolation import browser as host
from zoro.isolation import guest
from zoro.isolation.models import BrowserLimits, BrowserRuntime
from zoro.knights.runtime import KnightContext, KnightSpec
from zoro.tools.base import ToolError

RUNTIME = BrowserRuntime(
    version="153.0.8010.12",
    version_output="Google Chrome for Testing 153.0.8010.12",
    sha256="a" * 64,
    manifest_sha256="b" * 64,
    licence_review="TEST ONLY record",
)

# Shapes Playwright 1.63 sent over connect_over_cdp for every Zoro browser operation (measured
# with DEBUG=pw:protocol). Each must pass, possibly narrowed.
RECORDED = [
    ("Browser.getVersion", {}),
    ("Browser.getWindowForTarget", {}),
    ("Browser.setWindowBounds", {"windowId": 1, "bounds": {"width": 1280, "height": 720}}),
    (
        "Browser.setDownloadBehavior",
        {"behavior": "allowAndName", "downloadPath": "C:\\tmp\\x", "eventsEnabled": True},
    ),
    ("Target.setAutoAttach", {"autoAttach": True, "waitForDebuggerOnStart": True, "flatten": True}),
    ("Target.createBrowserContext", {"disposeOnDetach": True}),
    ("Target.createTarget", {"url": "about:blank", "browserContextId": "C1"}),
    ("Target.detachFromTarget", {"sessionId": "S1"}),
    ("Target.getTargetInfo", {}),
    ("Target.closeTarget", {"targetId": "T1"}),
    ("Page.enable", {}),
    ("Page.getFrameTree", {}),
    ("Page.setLifecycleEventsEnabled", {"enabled": True}),
    ("Page.addScriptToEvaluateOnNewDocument", {"source": "x", "worldName": "w"}),
    ("Page.createIsolatedWorld", {"frameId": "F", "grantUniveralAccess": True, "worldName": "w"}),
    ("Page.setFontFamilies", {"fontFamilies": {"standard": "Arial"}}),
    ("Page.navigate", {"url": "https://example.com/", "frameId": "F", "referrerPolicy": "x"}),
    ("Page.navigate", {"url": "about:blank", "frameId": "F"}),
    ("Page.captureScreenshot", {"format": "png"}),
    ("Page.getLayoutMetrics", {}),
    ("Page.handleJavaScriptDialog", {"accept": False}),
    ("Runtime.enable", {}),
    ("Runtime.evaluate", {"expression": "1"}),
    ("Runtime.callFunctionOn", {"functionDeclaration": "() => 1"}),
    ("Runtime.getProperties", {"objectId": "o"}),
    ("Runtime.releaseObject", {"objectId": "o"}),
    ("Runtime.runIfWaitingForDebugger", {}),
    ("DOM.describeNode", {"objectId": "o"}),
    ("DOM.resolveNode", {"backendNodeId": 1}),
    ("DOM.getContentQuads", {"objectId": "o"}),
    ("DOM.scrollIntoViewIfNeeded", {"objectId": "o"}),
    ("Input.dispatchMouseEvent", {"type": "mousePressed", "x": 1, "y": 1}),
    ("Input.insertText", {"text": "hello"}),
    ("Emulation.setDeviceMetricsOverride", {"mobile": False, "width": 1, "height": 1}),
    ("Emulation.setEmulatedMedia", {"media": ""}),
    ("Emulation.setFocusEmulationEnabled", {"enabled": True}),
    ("Emulation.setUserAgentOverride", {"userAgent": ""}),
    ("Network.enable", {}),
    ("Log.enable", {}),
]


def message(method, params=None, ident=1, **extra):
    return {"id": ident, "method": method, "params": params or {}, **extra}


# ------------------------------------------------------------------ guest CDP allowlist


@pytest.mark.parametrize("method,params", RECORDED)
def test_every_operation_playwright_needs_passes_the_guest_allowlist(method, params):
    forward, refused = guest.cdp_filter(message(method, params, sessionId="S"), guest.cdp_state())
    assert refused is None and forward is not None
    assert forward["method"] == method and forward["sessionId"] == "S"


def test_downloads_are_narrowed_to_deny_and_never_get_a_path():
    forward, refused = guest.cdp_filter(
        message("Browser.setDownloadBehavior", dict(RECORDED[3][1], browserContextId="C1")),
        guest.cdp_state(),
    )
    assert refused is None
    assert forward["params"] == {
        "behavior": "deny",
        "browserContextId": "C1",
        "eventsEnabled": True,
    }


@pytest.mark.parametrize(
    "method,params",
    [
        ("Tethering.bind", {"port": 8080}),
        ("Security.setIgnoreCertificateErrors", {"ignore": True}),
        ("Fetch.enable", {}),
        ("IO.read", {"handle": "h"}),
        ("Storage.clearDataForOrigin", {"origin": "*"}),
        ("SystemInfo.getInfo", {}),
        ("Browser.grantPermissions", {"permissions": ["geolocation"]}),
        ("Browser.crash", {}),
        ("Target.exposeDevToolsProtocol", {"targetId": "T"}),
        ("Page.setDownloadBehavior", {"behavior": "allow", "downloadPath": "/tmp"}),
        ("Runtime.compileScript", {"expression": "1"}),
        ("Network.setRequestInterception", {"patterns": []}),
        ("Target.createBrowserContext", {"proxyServer": "socks5://evil:1"}),
        ("Target.createBrowserContext", {"proxyBypassList": "*"}),
        ("Target.createTarget", {"url": "https://example.com/"}),
        ("Target.createTarget", {"url": "about:blank", "forTab": True}),
        ("Page.navigate", {"url": "file:///etc/passwd"}),
        ("Page.navigate", {"url": "chrome://settings"}),
        ("Page.navigate", {"url": "javascript:alert(1)"}),
        ("Page.navigate", {"url": "data:text/html,hi"}),
        ("Page.navigate", {"url": "view-source:https://example.com"}),
        ("Page.navigate", {"url": 7}),
    ],
)
def test_anything_else_is_refused_by_the_guest(method, params):
    forward, refused = guest.cdp_filter(message(method, params), guest.cdp_state())
    assert forward is None and refused
    reply = guest.cdp_refusal(message(method, params, sessionId="S"), refused)
    assert reply["id"] == 1 and reply["sessionId"] == "S" and "error" in reply


@pytest.mark.parametrize(
    "bad",
    [
        {"method": "Page.enable"},
        {"id": "1", "method": "Page.enable"},
        {"id": 1, "method": "Page.enable", "params": []},
        {"id": 1, "method": "Page.enable", "extra": 1},
        {"id": 1, "method": 3},
        [],
    ],
)
def test_malformed_messages_are_refused(bad):
    forward, refused = guest.cdp_filter(bad, guest.cdp_state())
    assert forward is None and refused


def test_pages_and_contexts_are_bounded_per_session():
    state = guest.cdp_state()
    for index in range(guest.MAX_TARGETS):
        assert guest.cdp_filter(
            message("Target.createTarget", {"url": "about:blank"}, ident=index), state
        )[0]
    assert (
        guest.cdp_filter(message("Target.createTarget", {"url": "about:blank"}), state)[0] is None
    )
    for index in range(guest.MAX_CONTEXTS):
        assert guest.cdp_filter(message("Target.createBrowserContext", ident=index), state)[0]
    assert guest.cdp_filter(message("Target.createBrowserContext"), state)[0] is None


def test_browser_flags_send_every_request_through_the_mediated_proxy():
    flags = guest.browser_flags(Path("/opt/zoro-browser/x/chrome-linux64/chrome"))
    assert "--remote-debugging-pipe" in flags
    assert "--proxy-server=http://127.0.0.1:18080" in flags
    assert "--proxy-bypass-list=<-loopback>" in flags
    assert "--user-data-dir=/tmp/profile" in flags
    assert not any(f.startswith("--remote-debugging-port") for f in flags)
    assert not any("allow-running-insecure" in f or "ignore-certificate" in f for f in flags)


def test_resolver_rules_refuse_every_name_but_never_the_proxy_literal():
    # Owner proof 2026-10-16: `MAP * ~NOTFOUND` also mapped the proxy's own 127.0.0.1, so the
    # pinned Chromium failed every navigation with net::ERR_PROXY_CONNECTION_FAILED.
    flags = guest.browser_flags(Path("/opt/zoro-browser/x/chrome-linux64/chrome"))
    rules = [f for f in flags if f.startswith("--host-resolver-rules=")]
    assert rules == ["--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1"]
    assert "--proxy-server=http://127.0.0.1:18080" in flags
    assert "--proxy-bypass-list=<-loopback>" in flags


# ------------------------------------------------------------------ frames


async def test_frames_round_trip_and_are_bounded():
    reader = asyncio.StreamReader()
    reader.feed_data(host.encode_frame(host.DATA, 7, b"abc"))
    assert await host.read_frame(reader) == (host.DATA, 7, b"abc")
    with pytest.raises(ValueError):
        host.encode_frame(host.DATA, 1, b"x" * (host.FRAME_MAX + 1))
    oversized = bytearray(host.encode_frame(host.DATA, 1, b"x"))
    oversized[5:9] = (host.FRAME_MAX + 1).to_bytes(4, "big")
    reader = asyncio.StreamReader()
    reader.feed_data(bytes(oversized))
    with pytest.raises(ValueError):
        await host.read_frame(reader)


def test_large_cdp_messages_are_chunked_and_capped():
    data = b"x" * (host.FRAME_MAX * 2 + 5)
    chunks = list(host.cdp_chunks(data))
    assert [kind for kind, _ in chunks] == [host.CDP_MORE, host.CDP_MORE, host.CDP_END]
    assert b"".join(chunk for _, chunk in chunks) == data
    with pytest.raises(ValueError):
        list(host.cdp_chunks(b"x" * (host.CDP_MAX + 1)))


# ------------------------------------------------------------------ host session


class WsClient:
    """A minimal WebSocket client (masked frames), as Playwright's would be."""

    def __init__(self, reader, writer):
        self.reader, self.writer = reader, writer

    @classmethod
    async def connect(cls, url: str) -> "WsClient":
        rest = url.removeprefix("ws://")
        address, _, path = rest.partition("/")
        hostname, _, port = address.partition(":")
        reader, writer = await asyncio.open_connection(hostname, int(port))
        key = base64.b64encode(os.urandom(16)).decode()
        writer.write(
            (
                f"GET /{path} HTTP/1.1\r\nHost: {address}\r\nUpgrade: websocket\r\n"
                f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n"
                "Sec-WebSocket-Version: 13\r\n\r\n"
            ).encode()
        )
        head = await reader.readuntil(b"\r\n\r\n")
        if b" 101 " not in head.split(b"\r\n", 1)[0]:
            raise ConnectionError(head.decode(errors="replace"))
        return cls(reader, writer)

    async def send(self, data: dict) -> None:
        payload = json.dumps(data).encode()
        mask = os.urandom(4)
        head = bytes([0x81])
        size = len(payload)
        head += (
            bytes([0x80 | size])
            if size < 126
            else bytes([0x80 | 126]) + size.to_bytes(2, "big")
            if size < 65536
            else bytes([0x80 | 127]) + size.to_bytes(8, "big")
        )
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.writer.write(head + mask + masked)
        await self.writer.drain()

    async def receive(self) -> dict:
        first, second = await self.reader.readexactly(2)
        size = second & 0x7F
        if size == 126:
            size = int.from_bytes(await self.reader.readexactly(2), "big")
        elif size == 127:
            size = int.from_bytes(await self.reader.readexactly(8), "big")
        return json.loads(await self.reader.readexactly(size))


def session(fake: FakeGuest, egress=("127.0.0.1", 9), **limits):
    return host.IsolatedBrowserSession(
        None, RUNTIME, BrowserLimits(**limits), egress, launch=fake.launch
    )


async def test_the_session_bridges_cdp_through_the_guest_allowlist_only():
    fake = FakeGuest()
    async with session(fake) as live:
        assert live.cdp_url.startswith("ws://127.0.0.1:")
        client = await WsClient.connect(live.cdp_url)
        await client.send(message("Browser.getVersion", ident=1))
        assert await client.receive() == {"id": 1, "result": {"method": "Browser.getVersion"}}
        await client.send(message("Tethering.bind", {"port": 80}, ident=2, sessionId="S"))
        refused = await client.receive()
        assert refused["id"] == 2 and refused["sessionId"] == "S" and "error" in refused
        big = "x" * (host.FRAME_MAX * 3)
        await client.send(message("Runtime.evaluate", {"expression": big}, ident=3))
        assert (await client.receive())["id"] == 3
        client.writer.close()
    assert [m["method"] for m in fake.received] == ["Browser.getVersion", "Runtime.evaluate"]
    assert fake.received[1]["params"]["expression"] == big
    (envelope,) = fake.envelopes
    assert envelope["profile"] == "browser" and envelope["browser"] == RUNTIME.model_dump()
    assert envelope["limits"] == BrowserLimits().model_dump()


async def test_the_cdp_endpoint_takes_one_client_on_its_secret_path_only():
    fake = FakeGuest()
    async with session(fake) as live:
        wrong = live.cdp_url.rsplit("/", 1)[0] + "/" + "0" * 32
        with pytest.raises((ConnectionError, OSError, asyncio.IncompleteReadError)):
            await WsClient.connect(wrong)
        first = await WsClient.connect(live.cdp_url)
        with pytest.raises((ConnectionError, OSError, asyncio.IncompleteReadError)):
            await WsClient.connect(live.cdp_url)
        first.writer.close()


class Origin:
    """A local HTTP origin that records every request it receives (the independent observer)."""

    def __init__(self, *, redirect_to: str | None = None):
        seen = self.seen = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append(self.path)
                if redirect_to is not None:
                    self.send_response(302)
                    self.send_header("Location", redirect_to)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                body = b"origin says hello"
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()


async def fetch_via_channel(fake: FakeGuest, url: str) -> bytes:
    """What Chromium does through its proxy: one absolute-form HTTP request per connection."""
    channel = fake.open_channel(
        f"GET {url} HTTP/1.1\r\nHost: {url.split('/')[2]}\r\nConnection: close\r\n\r\n".encode()
    )
    reader = fake.channels[channel]
    data = bytearray()
    async with asyncio.timeout(10):
        while chunk := await reader.read(65536):
            data.extend(chunk)
    return bytes(data)


async def test_egress_ends_only_at_the_knights_trust_gate():
    from zoro.tools.browser.egress import BrowserEgressGate
    from zoro.tools.browser.trust import DestinationTrust

    trusted, other = Origin(), Origin()
    gate = BrowserEgressGate(DestinationTrust((trusted.url,)))
    await gate.start()
    fake = FakeGuest()
    try:
        address = host.gate_address(gate.proxy_url)
        async with session(fake, egress=address):
            allowed = await fetch_via_channel(fake, trusted.url + "/ok")
            blocked = await fetch_via_channel(fake, other.url + "/secret")
        assert b"200" in allowed.split(b"\r\n", 1)[0] and allowed.endswith(b"origin says hello")
        assert b"403" in blocked.split(b"\r\n", 1)[0]
        assert trusted.seen == ["/ok"] and other.seen == []
    finally:
        await gate.close()
        trusted.close()
        other.close()


async def test_a_refused_runtime_ends_the_session_visibly_before_any_browser():
    for code in ("browser_runtime_unavailable", "browser_runtime_mismatch"):
        fake = FakeGuest(refusal=code)
        with pytest.raises(ToolError) as refused:
            async with session(fake):
                pass
        assert refused.value.code == code


async def test_readiness_check_uses_a_check_only_run():
    fake = FakeGuest()
    await host.check_runtime(None, RUNTIME, launch=fake.launch)
    assert fake.envelopes[0]["check_only"] is True
    bad = FakeGuest(refusal="browser_runtime_untrusted")
    with pytest.raises(ToolError) as refused:
        await host.check_runtime(None, RUNTIME, launch=bad.launch)
    assert refused.value.code == "browser_runtime_untrusted"


async def test_teardown_completes_even_if_cancelled_again():
    fake = FakeGuest()
    live = session(fake)
    await live.__aenter__()
    transport = live._transport
    closing = asyncio.create_task(live.aclose())
    await asyncio.sleep(0)
    closing.cancel()
    await asyncio.gather(closing, return_exceptions=True)
    assert transport.stopped


def test_limits_are_browser_specific_and_bounded():
    assert BrowserLimits().seconds == 300 and BrowserLimits().tasks == 256
    for field, value in (("seconds", 1801), ("memory_mb", 4096), ("tasks", 2048), ("tmp_mb", 2048)):
        with pytest.raises(ValueError):
            BrowserLimits(**{field: value})
    with pytest.raises(ValueError):
        BrowserRuntime(**{**RUNTIME.model_dump(), "version": "../153"})


# ------------------------------------------------------------------ knights


def knight_ctx(tools, knight="a" * 32, index=0):
    spec = KnightSpec(
        subgoal_id=f"part-{index + 1}", goal="g", tools=tools, provider="p", model="m"
    )
    return KnightContext(knight, ["Ash", "Briar"][index], index, spec, "t" * 32, None)


class Untouchable:
    def __getattr__(self, name):
        raise AssertionError(f"a knight reached the host session's {name}")


def isolated(tmp_path, *, runtime=RUNTIME):
    exchange = tmp_path / "exchange"
    exchange.mkdir(exist_ok=True)
    return SimpleNamespace(
        phase8=Phase8Config(exchange=str(exchange), browser=runtime),
        model=object(),
        browser=Untouchable(),
        reader=Untouchable(),
    )


async def test_browser_tools_exist_only_with_an_isolated_runtime(windows_knights, tmp_path):
    from zoro.knights.session import BROWSER_TOOLS, tool_names

    assert tool_names(isolated(tmp_path, runtime=None), browser=True) == ("execution.shell",)
    assert tool_names(isolated(tmp_path), browser=False) == ("execution.shell",)
    assert tool_names(isolated(tmp_path), browser=True) == ("execution.shell", *BROWSER_TOOLS)
    assert "browser.screenshot" not in BROWSER_TOOLS  # Least authority: no host-disk writes.


async def test_a_browser_knight_without_a_runtime_refuses_and_never_opens_a_host_browser(
    windows_knights, tmp_path, monkeypatch
):
    from zoro.knights.session import BROWSER_TOOLS, session_factory
    from zoro.tools.browser.playwright_backend import PlaywrightBackend

    async def host_browser(self):
        raise AssertionError("a host browser was opened")

    monkeypatch.setattr(PlaywrightBackend, "__aenter__", host_browser)
    factory = session_factory(isolated(tmp_path, runtime=None))
    with pytest.raises(ToolError) as refused:
        await factory(knight_ctx(("execution.shell", *BROWSER_TOOLS)))
    assert refused.value.code == "browser_runtime_unavailable"


async def test_each_browser_knight_gets_its_own_isolated_session(
    windows_knights, tmp_path, monkeypatch
):
    from zoro.knights.session import BROWSER_TOOLS, session_factory
    from zoro.tools.browser.isolated import IsolatedPlaywrightBackend

    opened = []

    async def enter(self):
        opened.append(self)
        return self

    async def leave(self, *exc):
        return None

    monkeypatch.setattr(IsolatedPlaywrightBackend, "__aenter__", enter)
    monkeypatch.setattr(IsolatedPlaywrightBackend, "__aexit__", leave)
    factory = session_factory(isolated(tmp_path))
    a = await factory(knight_ctx(("execution.shell", *BROWSER_TOOLS), "a" * 32, 0))
    b = await factory(knight_ctx(("execution.shell", *BROWSER_TOOLS), "b" * 32, 1))
    assert len(opened) == 2 and opened[0] is not opened[1]
    sessions = [backend.open_session(("127.0.0.1", 1)) for backend in opened]
    assert sessions[0] is not sessions[1]
    assert [s.controller.exchange.name for s in sessions] == ["a" * 32, "b" * 32]
    assert all(s.runtime == RUNTIME for s in sessions)
    for resources in (a, b):
        names = {spec.name for spec in resources.registry.specs()}
        assert set(BROWSER_TOOLS) <= names
        await resources.stack.aclose()


async def test_readiness_problem_is_reported_not_hidden(windows_knights, tmp_path):
    from zoro.knights.session import browser_problem

    assert await browser_problem(isolated(tmp_path, runtime=None)) == "browser_runtime_unavailable"

    async def refused(controller, runtime):
        raise ToolError("browser_runtime_mismatch", "x")

    assert await browser_problem(isolated(tmp_path), check=refused) == "browser_runtime_mismatch"

    async def ready(controller, runtime):
        return None

    assert await browser_problem(isolated(tmp_path), check=ready) is None


def test_digest_helpers_are_the_manifest_rule():
    entries = {"a/b": "1" * 64, "c": "2" * 64}
    expected = hashlib.sha256(
        "".join(f"{p}\0{d}\n" for p, d in sorted(entries.items())).encode()
    ).hexdigest()
    assert guest.manifest_digest(entries) == expected


# ------------------------------------------------------------- owner provisioning (no download)


def _provision_module():
    import importlib.util

    path = Path(__file__).resolve().parents[1] / "scripts" / "helper_browser_provision.py"
    spec = importlib.util.spec_from_file_location("helper_browser_provision", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _archive(tmp_path, entries):
    import zipfile

    path = tmp_path / "chrome-linux64.zip"
    with zipfile.ZipFile(path, "w") as archive:
        for name, mode in entries:
            info = zipfile.ZipInfo(name)
            info.external_attr = mode << 16
            archive.writestr(info, b"" if name.endswith("/") else b"x")
    return path, hashlib.sha256(path.read_bytes()).hexdigest()


def test_provisioning_refuses_a_wrong_hash_links_and_escaping_entries(tmp_path):
    module = _provision_module()
    good, digest = _archive(
        tmp_path, [("chrome-linux64/", 0o040755), ("chrome-linux64/chrome", 0o100755)]
    )
    module.check_archive(good, digest)
    with pytest.raises(SystemExit):
        module.check_archive(good, "0" * 64)
    for bad in (
        [("chrome-linux64/link", 0o120777)],
        [("chrome-linux64/../evil", 0o100644)],
        [("/etc/cron.d/x", 0o100644)],
        [("other/chrome", 0o100755)],
    ):
        (tmp_path / "chrome-linux64.zip").unlink()
        path, digest = _archive(tmp_path, bad)
        with pytest.raises(SystemExit):
            module.check_archive(path, digest)
    assert "urlopen" not in module.__doc__ and "download" in module.__doc__.lower()
    source = Path(module.__file__).read_text(encoding="utf-8")
    assert "urllib" not in source and "requests" not in source and "httpx" not in source


@pytest.fixture
def windows_knights(monkeypatch):
    """D127 L1c: these test the Windows knight-browser logic with fakes; on Linux the feature
    itself refuses (test_isolation_linux::test_knight_browser_refuses_typed_on_linux). Only that
    one platform check is stood in; on Windows it already answers None."""
    from zoro.knights import session as knights_session

    monkeypatch.setattr(knights_session, "knight_browser_refusal", lambda: None)
