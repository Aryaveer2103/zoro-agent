"""D118 isolated browser through real WSL2/Bubblewrap, with the production session, launcher,
units and host trust gate. The browser binary is a pinned TEST-ONLY stub (p8_browser_fixture) that
reports what it can see from inside its sandbox. Missing WSL is a FAILURE here, never a skip.

The real pinned Chromium launch is the owner-run readiness proof: no
production browser is installed by tests.
"""

import asyncio

import pytest
from p8_browser_fixture import provisioned
from test_isolated_browser import Origin, WsClient
from workspace_platform import WINDOWS_ONLY

from zoro.isolation.browser import IsolatedBrowserSession, check_runtime, gate_address
from zoro.isolation.models import BrowserLimits
from zoro.tools.base import ToolError
from zoro.tools.browser.egress import BrowserEgressGate
from zoro.tools.browser.trust import DestinationTrust

# D127 L1c: Windows/WSL-only plane; Linux refuses it typed.
pytestmark = WINDOWS_ONLY("test_isolation_linux.py::test_knight_browser_refuses_typed_on_linux")


class Live:
    """One knight's session plus a CDP client on its single-use endpoint."""

    def __init__(self, session, client):
        self.session, self.client, self.ident = session, client, 0

    async def call(self, method, params=None, limit=30):
        self.ident += 1
        await self.client.send({"id": self.ident, "method": method, "params": params or {}})
        async with asyncio.timeout(limit):
            while True:
                reply = await self.client.receive()
                if reply.get("id") == self.ident:
                    return reply

    async def evaluate(self, expression):
        return (await self.call("Runtime.evaluate", {"expression": expression}))["result"]


async def unit_state(controller, unit):
    process = await asyncio.create_subprocess_exec(
        *controller._prefix(), "/usr/bin/systemctl", "is-active", "--quiet", unit
    )
    return await process.wait()


@pytest.fixture
async def browser_env(tmp_path, monkeypatch):
    trusted, untrusted = Origin(), Origin()
    hop = Origin(redirect_to=untrusted.url + "/after-redirect")
    gate = BrowserEgressGate(DestinationTrust((trusted.url, hop.url)))
    await gate.start()
    async with provisioned(tmp_path, monkeypatch) as (controller, records):

        async def open_live(name, limits=None):
            limits = limits or BrowserLimits(seconds=120)
            session = IsolatedBrowserSession(
                controller(name), records["good"], limits, gate_address(gate.proxy_url)
            )
            await session.__aenter__()
            return Live(session, await WsClient.connect(session.cdp_url))

        yield open_live, {"trusted": trusted, "untrusted": untrusted, "hop": hop}
    await gate.close()
    for origin in (trusted, untrusted, hop):
        origin.close()


async def test_the_browser_runs_alone_in_its_sandbox_with_no_host_path_or_network(browser_env):
    open_live, _ = browser_env
    live = await open_live("a")
    try:
        refused = await live.call("Tethering.bind", {"port": 9222})
        assert "error" in refused  # Stopped by the launcher; the browser never saw it.
        report = (await live.evaluate("probe"))["report"]
        received = (await live.evaluate("probe"))["received"]
    finally:
        await live.session.aclose()
    assert report["uid"] == 65534 and report["gid"] == 65534
    assert report["interfaces"] == ["lo"]  # Its own network namespace: loopback only.
    assert report["netlink"] is False  # The workload seccomp filter applies to the browser.
    assert report["direct"] == []
    assert not any(report["paths"].values()), report["paths"]
    assert report["unix_connects"] == ["/run/egress.sock"]  # Its one mediated relay socket.
    assert "--remote-debugging-pipe" in report["argv"]
    assert "--proxy-server=http://127.0.0.1:18080" in report["argv"]
    assert "Tethering.bind" not in received
    assert set(received) <= {"Runtime.evaluate"}


async def test_two_knights_have_separate_browser_units_state_and_links(browser_env):
    open_live, _ = browser_env
    a = await open_live("a")
    b = await open_live("b")
    try:
        assert a.session.unit != b.session.unit
        assert a.session.cdp_url != b.session.cdp_url
        await a.evaluate("write:only-a")
        assert "only-a" in (await a.evaluate("list-tmp"))["tmp"]
        assert "only-a" not in (await b.evaluate("list-tmp"))["tmp"]
        report = (await b.evaluate("probe"))["report"]
        assert report["unix_connects"] == ["/run/egress.sock"]  # Not A's socket: none other.
    finally:
        await a.session.aclose()
        await b.session.aclose()


async def test_egress_is_decided_by_the_trust_gate_including_redirects_and_page_text(
    browser_env,
):
    open_live, origins = browser_env
    live = await open_live("a")
    try:
        ok = await live.call("Page.navigate", {"url": origins["trusted"].url + "/page"})
        assert "200" in ok["result"]["hops"][0][1]
        assert ok["result"]["body"] == "origin says hello"
        # Page text naming another destination grants nothing: the gate decides each request.
        blocked = await live.call("Page.navigate", {"url": origins["untrusted"].url + "/named"})
        assert "403" in blocked["result"]["hops"][0][1]
        redirected = await live.call("Page.navigate", {"url": origins["hop"].url + "/start"})
        hops = redirected["result"]["hops"]
        assert "302" in hops[0][1] and "403" in hops[1][1]  # The redirect target re-checked.
        refused = await live.call("Page.navigate", {"url": "file:///etc/passwd"})
        assert "error" in refused
    finally:
        await live.session.aclose()
    assert origins["trusted"].seen == ["/page"]
    assert origins["hop"].seen == ["/start"]
    assert origins["untrusted"].seen == []


async def test_cancelled_teardown_kills_the_browser_and_every_descendant(browser_env):
    open_live, origins = browser_env
    live = await open_live("a")
    unit, controller = live.session.unit, live.session.controller
    await live.evaluate("late:" + origins["trusted"].url + "/late-effect")
    closing = asyncio.create_task(live.session.aclose())
    await asyncio.sleep(0.05)
    closing.cancel()  # A second cancellation while it tears down.
    await asyncio.gather(closing, return_exceptions=True)
    assert await unit_state(controller, unit) in {3, 4}
    await asyncio.sleep(6)  # The detached descendant would have acted by now.
    assert origins["trusted"].seen == []


async def test_the_unit_ends_by_itself_at_its_time_bound(browser_env):
    open_live, _ = browser_env
    live = await open_live("a", BrowserLimits(seconds=10))
    try:
        await live.client.send(
            {"id": 1, "method": "Runtime.evaluate", "params": {"expression": "hang"}}
        )
        async with asyncio.timeout(40):
            await live.session.ended.wait()
    finally:
        await live.session.aclose()
    assert await unit_state(live.session.controller, live.session.unit) in {3, 4}


async def test_absent_untrusted_or_mismatched_runtimes_are_refused_before_any_browser(
    tmp_path, monkeypatch
):
    runtimes = {
        "good": {"version": "1.0.0.1"},
        "writable": {"version": "1.0.0.2", "group_writable": True},
    }
    async with provisioned(tmp_path, monkeypatch, runtimes) as (controller, records):
        await check_runtime(controller("ready"), records["good"])  # The pin holds.
        cases = {
            "browser_runtime_unavailable": records["good"].model_copy(
                update={"version": "9.9.9.9"}
            ),
            "browser_runtime_untrusted": records["writable"],
            "browser_runtime_mismatch": records["good"].model_copy(update={"sha256": "0" * 64}),
        }
        mismatched_version = records["good"].model_copy(update={"version_output": "Other 1"})
        for code, record in cases.items():
            with pytest.raises(ToolError) as refused:
                await check_runtime(controller(code), record)
            assert refused.value.code == code
            session = IsolatedBrowserSession(
                controller(code + "-s"), record, BrowserLimits(), ("127.0.0.1", 9)
            )
            with pytest.raises(ToolError) as refused:
                await session.__aenter__()
            assert refused.value.code == code
            assert await unit_state(session.controller, session.unit) in {3, 4}
        with pytest.raises(ToolError) as refused:
            await check_runtime(controller("version"), mismatched_version)
        assert refused.value.code == "browser_runtime_mismatch"
