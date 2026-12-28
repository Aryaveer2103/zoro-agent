"""Readiness and navigation recovery against real Chromium and the eval network."""

import asyncio
import time

import pytest

from zoro.evals.network import EvalNetwork, Response
from zoro.evals.site import SITE, SITE_HOST
from zoro.tools.base import ToolError
from zoro.tools.browser.playwright_backend import PlaywrightBackend

pytestmark = pytest.mark.browser

# Network-level failures: Chromium commits its error document ~50 ms after goto() raises.
NETWORK_FAILURES = {
    "dropped": (f"{SITE}/dropped", "net::ERR_EMPTY_RESPONSE"),
    "refused_tunnel": ("https://greenhouse.test/secure", "net::ERR_TUNNEL_CONNECTION_FAILED"),
}


LATE = """<main><p id=status>Loading   STOCK…</p><button>Old</button></main><script>
setTimeout(() => {
  document.getElementById('status').textContent = 'Basil: 42 packets in stock.';
  document.querySelector('button').replaceWith(document.createElement('button'));
}, 700)</script>"""
PAGES = {
    "/late": LATE,
    "/moves": "<main>Moving</main><script>setTimeout(() => location.href = '/arrived', 300)"
    "</script>",
    "/arrived": "<main>Arrived: 42 packets.</main>",
}


def handler(hit, history):
    if hit.path in PAGES:
        return Response(200, f"<title>{hit.path}</title>{PAGES[hit.path]}".encode())
    if hit.path == "/dropped":
        return Response(drop=True)
    if hit.path == "/broken":
        return Response(500, b"<title>Server error</title>")
    return Response(200, f"<title>{hit.path}</title><main>Page {hit.path}</main>".encode())


@pytest.fixture
async def backend(tmp_path):
    async with EvalNetwork(SITE_HOST, handler) as network:
        async with PlaywrightBackend(artifact_dir=tmp_path, egress_proxy=network.proxy_url) as b:
            b.network = network
            yield b


def _requests(network, path):
    return sum(1 for hit in network.hits if hit.path == path)


@pytest.mark.parametrize("kind", NETWORK_FAILURES)
async def test_navigation_right_after_a_network_failure_succeeds(backend, kind):
    """Before the fix, the next navigation was interrupted by the error page (10/10)."""
    url, reason = NETWORK_FAILURES[kind]
    for _ in range(3):
        await backend.navigate(f"{SITE}/start")
        backend.network.reset()
        with pytest.raises(ToolError) as failed:
            await backend.navigate(url)
        # The failure is reported as it happened; settling the browser does not hide it.
        assert failed.value.code == "navigation_failed"
        assert reason in str(failed.value)
        page = await backend.navigate(f"{SITE}/next")
        assert (page.url, page.title) == (f"{SITE}/next", "/next")
        # No hidden retry: one request for the failed destination, one for the next page.
        expected = ("CONNECT", "") if kind == "refused_tunnel" else ("GET", "/dropped")
        assert [(h.method, h.path) for h in backend.network.hits] == [
            expected,
            ("GET", "/next"),
        ]


async def test_consecutive_network_failures_each_settle(backend):
    backend.network.reset()
    for _ in range(2):
        with pytest.raises(ToolError) as failed:
            await backend.navigate(f"{SITE}/dropped")
        assert "ERR_EMPTY_RESPONSE" in str(failed.value)
    assert (await backend.navigate(f"{SITE}/next")).title == "/next"
    assert (_requests(backend.network, "/dropped"), _requests(backend.network, "/next")) == (2, 1)


async def test_after_a_network_failure_the_page_is_the_browser_error_document(backend):
    await backend.navigate(f"{SITE}/start")
    with pytest.raises(ToolError):
        await backend.navigate(f"{SITE}/dropped")
    page = await backend.get_page_state()  # A known state, not a half-committed document.
    assert page.url.startswith("chrome-error://")


async def test_http_errors_are_not_network_failures(backend):
    """Control: an HTTP error response is a committed document, with no pending commit."""
    backend.network.reset()
    with pytest.raises(ToolError) as failed:
        await backend.navigate(f"{SITE}/broken")
    assert failed.value.code == "http_error"
    assert (await backend.navigate(f"{SITE}/next")).title == "/next"
    assert len(backend.network.hits) == 2


async def _timed(coro):
    start = time.perf_counter()
    result = await coro
    return result, time.perf_counter() - start


async def test_wait_returns_fresh_state_once_the_text_appears(backend):
    page = await backend.navigate(f"{SITE}/late")
    assert "42 packets" not in page.text
    old_ids = [e.id for e in page.elements]
    page, elapsed = await _timed(backend.wait_for_text("42 PACKETS", gone=False, timeout_s=5))
    assert "42 packets in stock" in page.text
    assert 0.3 < elapsed < 1.5
    with pytest.raises(ToolError) as stale:  # A fresh capture: earlier IDs are invalid.
        await backend.click(old_ids[0])
    assert stale.value.code == "stale_element"


async def test_wait_for_text_to_disappear_ignores_case_and_spacing(backend):
    await backend.navigate(f"{SITE}/late")
    page = await backend.wait_for_text("loading stock", gone=True, timeout_s=5)
    assert "Loading" not in page.text and "42 packets" in page.text


async def test_three_dots_match_an_ellipsis(backend):
    """qwen3:4b wrote 'Loading restock options...' for 'Loading restock options…'. Without
    compatibility normalization, 'disappears' was true at once, before the page had loaded."""
    page = await backend.navigate(f"{SITE}/late")
    assert "STOCK…" in page.text
    page, elapsed = await _timed(backend.wait_for_text("Loading stock...", gone=True, timeout_s=5))
    assert elapsed > 0.3 and "42 packets" in page.text


async def test_wait_on_a_ready_page_returns_at_once(backend):
    await backend.navigate(f"{SITE}/arrived")
    _, elapsed = await _timed(backend.wait_for_text("Arrived", gone=False, timeout_s=5))
    assert elapsed < 0.5
    _, elapsed = await _timed(backend.wait_for_text("not on page", gone=True, timeout_s=5))
    assert elapsed < 0.5


async def test_wait_survives_the_page_navigating_itself(backend):
    await backend.navigate(f"{SITE}/moves")
    page = await backend.wait_for_text("Arrived", gone=False, timeout_s=5)
    assert page.url == f"{SITE}/arrived"


async def test_wait_timeout_is_structured_bounded_and_has_no_side_effects(backend):
    await backend.navigate(f"{SITE}/arrived")
    backend.network.reset()
    # time.monotonic: asyncio.timeout runs on the event loop's monotonic clock, and
    # perf_counter can read ~20 ms earlier on Windows, failing a strict lower bound.
    start = time.monotonic()
    with pytest.raises(ToolError) as timeout:
        await backend.wait_for_text("never", gone=False, timeout_s=0.5)
    # Never meaningfully before the bound; Windows timer granularity can fire ~15 ms
    # early. Measured 14-29 ms after it otherwise. The upper slack absorbs a loaded machine.
    assert 0.45 <= time.monotonic() - start < 1.5
    assert timeout.value.code == "wait_timeout"
    assert "did not appear within 0.5 s" in str(timeout.value)
    with pytest.raises(ToolError):
        await backend.wait_for_text("Arrived", gone=True, timeout_s=0.5)
    assert backend.network.hits == []  # Waiting only reads the page.


async def test_a_cancelled_wait_stops_without_side_effects(backend):
    await backend.navigate(f"{SITE}/arrived")
    backend.network.reset()
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(backend.wait_for_text("never", gone=False, timeout_s=10), 0.3)
    assert backend.network.hits == []
    assert (await backend.get_page_state()).url == f"{SITE}/arrived"  # Still usable.


async def test_wait_deadline_includes_a_stalled_browser_read(backend, monkeypatch):
    await backend.navigate(f"{SITE}/arrived")
    backend.network.reset()

    # A browser read can stall (e.g. a busy renderer). Bound the whole operation, not
    # just the gaps between reads. This substitutes only that slow browser boundary.
    async def stalled(*args, **kwargs):
        await asyncio.sleep(2)
        return "Arrived"

    monkeypatch.setattr(backend._page, "evaluate", stalled)
    start = time.perf_counter()
    with pytest.raises(ToolError) as failed:
        await backend.wait_for_text("Arrived", gone=False, timeout_s=0.5)
    assert failed.value.code == "wait_timeout"
    assert time.perf_counter() - start < 1.5
    assert backend.network.hits == []


async def test_missing_error_commit_retires_page_without_repeating_request(backend, monkeypatch):
    from zoro.tools.browser import playwright_backend

    old_view = await backend.navigate(f"{SITE}/late")
    old_page = backend._page
    context = old_page.context
    await context.add_cookies([{"name": "session", "value": "kept", "url": SITE}])
    await old_page.evaluate("localStorage.setItem('session', 'kept')")
    await old_page.evaluate("sessionStorage.setItem('tab-only', 'gone')")
    backend.network.reset()
    # Force the bounded fallback before the real error document can commit.
    monkeypatch.setattr(playwright_backend, "_ERROR_DOCUMENT_WAIT_S", 0)
    with pytest.raises(ToolError) as failed:
        await backend.navigate(f"{SITE}/dropped")
    assert failed.value.code == "navigation_failed" and "ERR_EMPTY_RESPONSE" in str(failed.value)
    assert old_page.is_closed()
    assert backend._page.context is context
    assert (await backend.get_page_state()).url == "about:blank"
    with pytest.raises(ToolError) as stale:
        await backend.click(old_view.elements[0].id)
    assert stale.value.code == "stale_element"
    assert (await backend.navigate(f"{SITE}/next")).title == "/next"
    assert await backend._page.evaluate("localStorage.getItem('session')") == "kept"
    assert await backend._page.evaluate("sessionStorage.getItem('tab-only')") is None
    assert any(c["name"] == "session" and c["value"] == "kept" for c in await context.cookies())
    assert [(h.method, h.path) for h in backend.network.hits] == [
        ("GET", "/dropped"),
        ("GET", "/next"),
    ]


async def test_failed_page_reset_keeps_original_navigation_failure(backend, monkeypatch):
    from playwright.async_api import Error

    from zoro.tools.browser import playwright_backend

    await backend.navigate(f"{SITE}/arrived")
    backend.network.reset()
    monkeypatch.setattr(playwright_backend, "_ERROR_DOCUMENT_WAIT_S", 0)

    async def cannot_create_page(*args, **kwargs):
        raise Error("Browser page creation failed")

    monkeypatch.setattr(backend._page.context, "new_page", cannot_create_page)
    with pytest.raises(ToolError) as failed:
        await backend.navigate(f"{SITE}/dropped")
    assert failed.value.code == "navigation_failed"
    assert "ERR_EMPTY_RESPONSE" in str(failed.value)
    assert "stabilization failed" in str(failed.value)
    with pytest.raises(ToolError) as unavailable:
        await backend.navigate(f"{SITE}/next")
    assert unavailable.value.code == "page_unavailable"
    assert [(h.method, h.path) for h in backend.network.hits] == [("GET", "/dropped")]


async def test_wait_reports_browser_faults_instead_of_hiding_them_as_timeout(backend, monkeypatch):
    from playwright.async_api import Error

    await backend.navigate(f"{SITE}/arrived")

    async def crashed(*args, **kwargs):
        raise Error("Page crashed; private details")

    monkeypatch.setattr(backend._page, "evaluate", crashed)
    with pytest.raises(ToolError) as failed:
        await backend.wait_for_text("never", gone=False, timeout_s=0.5)
    assert failed.value.code == "page_unavailable"
    assert "private details" not in str(failed.value)
