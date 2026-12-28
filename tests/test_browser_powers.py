"""D138 (Stage 2): scrolling, tabs, frames, downloads, uploads, secret fields, own profile."""

import asyncio
import hashlib
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from zoro.policy.approvals import resolve_target
from zoro.policy.risk import ActionRisk
from zoro.tools.base import ToolCall, ToolError
from zoro.tools.browser.playwright_backend import PlaywrightBackend
from zoro.tools.browser.tools import register_browser_tools, register_upload
from zoro.tools.registry import ToolRegistry

ROWS = "".join(f"<p>Row {n}</p><button>Pick {n}</button>" for n in range(200))
PAGES = {
    "/": """<title>Home</title><main>Home<a href='/second' target='_blank'>Open second</a>
        <a href='/file.csv' download>Get report</a>
        <a href='/evil' >Trap file</a>
        <form><input type=file aria-label='Attach'><p id=out></p></form>
        <script>document.querySelector('input').onchange = async e => {
            const f = e.target.files[0];
            document.querySelector('#out').textContent = f.name + ' ' + await f.text();
        }</script></main>""",
    "/second": "<title>Second</title><main>Second page</main>",
    "/long": f"<title>Long</title><main>{ROWS}</main>",
    "/framed": """<title>Outer</title><main>Outer text</main>
        <iframe src='/inner' width=400 height=200></iframe>""",
    "/inner": """<title>Inner</title><main>Inner text<button onclick="this.textContent='Done'">
        Agree</button></main>""",
    "/login": """<title>Login</title><main>
        <input type=password aria-label=Pass><input autocomplete=cc-number aria-label=Number>
        <input aria-label='One-time code'><input name=cvv aria-label=Extra>
        <input aria-label=City><button>Pay now</button><button>Place your order</button>
        <button>Payment help</button></main>""",
}


@pytest.fixture
def site():
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            path = self.path.split("?")[0]
            self.send_response(200)
            if path in ("/file.csv", "/evil"):
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Disposition", 'attachment; filename="../../a:b.csv"')
                body = b"x,y\n1,2\n"
            else:
                self.send_header("Content-Type", "text/html")
                body = PAGES.get(path, "").encode()
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


@pytest.fixture
async def browser(site, tmp_path):
    async with PlaywrightBackend(
        artifact_dir=tmp_path,
        trusted_destinations=(site,),
        downloads_dir=tmp_path / "downloads",
        action_timeout_ms=3000,
    ) as backend:
        yield backend


def find(view, name):
    return next(e for e in view.elements if e.name == name)


@pytest.mark.browser
async def test_scrolling_reaches_elements_past_the_limit(browser, site):
    top = await browser.navigate(site + "/long")
    assert top.elements_truncated and "Pick 199" not in {e.name for e in top.elements}
    down = await browser.scroll("down")
    assert down.more_above and down.more_below and down.view_text
    end = await browser.scroll("bottom")
    assert "Pick 199" in {e.name for e in end.elements}
    assert "Row 199" in end.view_text and not end.more_below
    await browser.click(find(end, "Pick 199").id)
    assert not (await browser.scroll("top")).more_above


@pytest.mark.browser
async def test_a_new_tab_is_kept_listed_and_never_switched_to_silently(browser, site):
    home = await browser.navigate(site + "/")
    after = await browser.click(find(home, "Open second").id)
    assert after.title == "Home"
    for _ in range(40):
        after = await browser.get_page_state()
        if len(after.tabs) == 2 and "Second" in after.tabs[1]:
            break
        await asyncio.sleep(0.05)
    assert after.tabs[0].startswith("1 (current)") and "Second" in after.tabs[1]
    second = await browser.tab("switch", 2)
    assert second.title == "Second"
    with pytest.raises(ToolError) as stale:  # The other tab's elements are no longer the page's.
        await browser.click(find(home, "Get report").id)
    assert stale.value.code == "stale_element"
    back = await browser.tab("close", 2)
    assert back.title == "Home" and back.tabs == []
    with pytest.raises(ToolError):
        await browser.tab("close", 1)  # The last tab stays.
    with pytest.raises(ToolError):
        await browser.tab("switch", 9)


@pytest.mark.browser
async def test_frames_are_read_acted_on_and_named_on_the_card(browser, site):
    page = await browser.navigate(site + "/framed")
    for _ in range(40):
        if any(e.name == "Agree" for e in page.elements):
            break
        page = await browser.get_page_state()
    button = find(page, "Agree")
    assert "Inner text" in page.text and button.attributes["frame"] == site
    after = await browser.click(button.id)
    assert find(after, "Done").id == button.id


def test_the_card_names_the_frames_own_site():
    from zoro.agent.state import Observation

    seen = Observation(
        call_id="c",
        tool="browser.navigate",
        data={
            "url": "https://shop.example/cart",
            "elements": [
                {
                    "id": "s1e1",
                    "role": "button",
                    "name": "Go",
                    "attributes": {"frame": "https://other.example"},
                }
            ],
        },
    )
    call = ToolCall(name="browser.click", arguments={"element_id": "s1e1"})
    target = resolve_target(call, [seen])
    assert target.origin == "https://other.example (inside https://shop.example)"


@pytest.mark.browser
async def test_a_download_is_saved_once_asked_and_a_surprise_one_is_not(browser, site, tmp_path):
    home = await browser.navigate(site + "/")
    saved = await browser.download(find(home, "Get report").id)
    path = Path(saved.path)
    assert path.parent == tmp_path / "downloads" and saved.bytes == 8
    assert await asyncio.to_thread(path.read_bytes) == b"x,y\n1,2\n"
    assert saved.sha256 == hashlib.sha256(b"x,y\n1,2\n").hexdigest()
    again = await browser.download(find(await browser.get_page_state(), "Get report").id)
    assert again.path != saved.path  # Never replaces a file.
    view = await browser.click(find(await browser.get_page_state(), "Trap file").id)
    view = await browser.get_page_state() if view.notice is None else view
    assert "browser.download" in view.notice
    assert len(list((tmp_path / "downloads").iterdir())) == 2


@pytest.mark.browser
async def test_upload_sends_exactly_the_shown_bytes(browser, site):
    async def read(path):
        assert path == "notes.txt"
        return b"hello"

    registry = ToolRegistry()
    register_upload(registry, browser, read)
    home = await browser.navigate(site + "/")
    call = ToolCall(
        name="browser.upload",
        arguments={"element_id": find(home, "Attach").id, "path": "notes.txt"},
    )
    prepared = registry.prepare(call)
    assert prepared.spec.risk == ActionRisk.EXTERNAL_WRITE
    assert ("File", "notes.txt") in prepared.approval_display.fields
    await prepared.execute()
    assert "notes.txt hello" in await browser.extract_text()


@pytest.mark.browser
async def test_secrets_and_purchases_are_left_to_the_person(browser, site):
    page = await browser.navigate(site + "/login")
    for name in ("Pass", "Number", "One-time code", "Extra"):
        with pytest.raises(ToolError) as refused:
            await browser.type(find(page, name).id, "4111")
        assert refused.value.code == "secret_field"
    for name in ("Pay now", "Place your order"):
        with pytest.raises(ToolError) as refused:
            await browser.click(find(page, name).id)
        assert refused.value.code == "purchase_refused"
    await browser.type(find(page, "City").id, "Pune")
    await browser.click(find(page, "Payment help").id)


@pytest.mark.browser
async def test_an_own_profile_keeps_sign_ins_between_sessions(site, tmp_path):
    options = {
        "artifact_dir": tmp_path,
        "trusted_destinations": (site,),
        "profile_dir": tmp_path / "profile",
    }
    async with PlaywrightBackend(**options) as first:
        await first.navigate(site + "/second")
        await first._current_page().evaluate("document.cookie = 'who=me; max-age=9999; path=/'")
    async with PlaywrightBackend(**options) as second:
        await second.navigate(site + "/second")
        assert "who=me" in await second._current_page().evaluate("document.cookie")
    assert (tmp_path / "profile").stat().st_mode & 0o077 == 0


def test_risks_reads_are_free_and_transfers_ask():
    registry = ToolRegistry()
    register_browser_tools(registry, None)
    risks = {s.name: s.risk for s in registry.specs()}
    assert risks["browser.scroll"] == risks["browser.tab"] == ActionRisk.READ
    assert risks["browser.download"] == ActionRisk.EXTERNAL_WRITE
