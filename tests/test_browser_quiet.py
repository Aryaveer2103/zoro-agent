"""D183: after an action Zoro waits while the page really changes, and reads back what it typed."""

import asyncio
from contextlib import asynccontextmanager
from time import perf_counter

import pytest

from zoro.tools.browser.playwright_backend import STILL_LOADING, PlaywrightBackend

pytestmark = pytest.mark.browser

LIST = """<button id=go>Go</button><ul id=list></ul><script>go.onclick = async () => {
const r = await fetch('/late'); for (const w of (await r.text()).split(' ')) {
await new Promise(d => setTimeout(d, 20)); const li = document.createElement('li');
li.textContent = w; list.append(li); } };</script>"""
RESTLESS = """<button>Nothing</button><p id=clock></p><video></video><canvas id=c></canvas>
<input id=i><script>setInterval(() => clock.textContent = performance.now(), 20);
setInterval(() => i.classList.toggle('on'), 100);</script>"""
FOREVER = "<button onclick=\"fetch('/never')\">Go</button>"
FIELDS = """<form><label>Upper <input id=a maxlength=3></label>
<label>Gone <input id=b oninput="this.value=''"></label><label>Plain <input id=c></label>
<label>Need <input id=d required></label></form>"""
APP = """<div id=app></div><script>fetch('/late').then(r => r.text()).then(t => app.textContent = t)
</script>"""
NEXT = "<button onclick=\"location.href='/app'\">Next</button>"
LONG = "".join(
    f"<h2 id=s{n}>Section {n}</h2><p>{'word ' * 400}</p><p>fact {n}</p>" for n in range(150)
)
ITEM = "<li><article><h3>Book {0}</h3><p>{0}.50 EUR</p></article></li>"
SHOP = f"""<nav>Menu</nav><div><h1>Travel</h1><ul>{"".join(ITEM.format(n) for n in range(9))}</ul>
<p>1 to 9</p></div><footer>Imprint</footer>"""
BLOG = "<nav>Menu</nav><article><h1>One story</h1></article><footer>Imprint</footer>"
PAGES = {
    "goes": """<label>Find <input id=q oninput="location.href='/app'"></label>""",
    "swaps": """<label>Find <input id=q oninput="const n = this.cloneNode(); n.value = this.value;
    this.replaceWith(n)"></label>""",
    "shop": SHOP,
    "blog": BLOG,
    "main": "<nav>Menu</nav><main><p>Intro</p><article>A</article></main>",
    "long": LONG,
    "list": LIST,
    "restless": RESTLESS,
    "forever": FOREVER,
    "fields": FIELDS,
    "app": APP,
    "next": NEXT,
}


@asynccontextmanager
async def opened(tmp_path, name):
    async def respond(reader, writer):
        path = (await reader.readuntil(b"\r\n\r\n")).split(b" ")[1].decode().strip("/")
        if path == "never":
            await asyncio.sleep(30)
        if path == "late":
            await asyncio.sleep(0.4)
        body = PAGES.get(path, "apples pears plums").encode()
        writer.write(
            b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nConnection: close\r\n"
            + f"Content-Length: {len(body)}\r\n\r\n".encode()
            + body
        )
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(respond, "127.0.0.1", 0)
    base = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"
    try:
        async with PlaywrightBackend(
            artifact_dir=tmp_path, trusted_destinations=(base,)
        ) as browser:
            yield browser, await browser.navigate(f"{base}/{name}")
    finally:
        server.close()


def named(view, name):
    return next(e.id for e in view.elements if e.name == name)


async def test_results_that_arrive_a_moment_later_are_in_the_view(tmp_path):
    async with opened(tmp_path, "list") as (browser, view):
        view = await browser.click(named(view, "Go"))
        assert all(word in view.text for word in ("apples", "pears", "plums"))
        assert view.notice is None


async def test_a_clock_a_cursor_and_a_video_do_not_hold_it_up(tmp_path):
    async with opened(tmp_path, "restless") as (browser, view):
        began = perf_counter()
        view = await browser.click(named(view, "Nothing"))
        assert perf_counter() - began < 1.0 and view.notice is None


async def test_there_is_always_an_upper_limit_and_the_view_says_so(tmp_path):
    async with opened(tmp_path, "forever") as (browser, view):
        began = perf_counter()
        view = await browser.click(named(view, "Go"))
        assert 1.5 < perf_counter() - began < 4 and view.notice == STILL_LOADING
        assert await browser.doubts() == ["loading"]


async def test_what_was_typed_is_read_back(tmp_path):
    async with opened(tmp_path, "fields") as (browser, view):
        view = await browser.type(named(view, "Plain"), "hello  there")
        assert view.notice is None
        view = await browser.type(named(view, "Gone"), "hello")
        assert "empty after typing" in view.notice
        view = await browser.type(named(view, "Upper"), "ab")
        assert view.notice is None
        assert await browser.doubts() == ["missing"]  # The form is still there, with a gap.
        view = await browser.type(named(view, "Need"), "x")
        assert await browser.doubts() == []
        assert "hello" not in str(await browser.doubts())


async def test_an_app_that_fills_its_page_late_and_a_click_that_leads_to_it(tmp_path):
    async with opened(tmp_path, "app") as (_, view):
        assert "apples" in view.text
    async with opened(tmp_path, "next") as (browser, view):
        view = await browser.click(named(view, "Next"))
        assert view.url.endswith("/app") and "apples" in view.text


async def test_a_link_to_a_section_shows_that_section(tmp_path):
    async with opened(tmp_path, "long") as (browser, view):
        assert view.text_truncated and not hasattr(view, "view_text")
        section = await browser.navigate(f"{view.url}#s120")
        assert section.view_text.startswith("Section 120") and section.more_above
        assert len(section.text) <= 400
        nowhere = await browser.navigate(f"{view.url}#none")
        assert not hasattr(nowhere, "view_text") and nowhere.text_truncated


async def test_words_far_down_a_long_page_are_found(tmp_path):
    async with opened(tmp_path, "long") as (browser, _):
        text = await browser.extract_text()
        assert len(text) > 250_000 and "fact 149" in text


async def test_a_list_of_articles_is_read_as_a_whole_and_one_article_alone(tmp_path):
    async with opened(tmp_path, "shop") as (browser, view):
        assert "Book 0" in view.text and "8.50 EUR" in view.text and "Imprint" not in view.text
        view = await browser.navigate(view.url.replace("shop", "blog"))
        assert view.text.strip() == "One story"
        view = await browser.navigate(view.url.replace("blog", "main"))
        assert "Intro" in view.text and "Menu" not in view.text


@pytest.mark.parametrize("name", ["goes", "swaps"])
async def test_typing_that_moves_the_page_is_not_a_failure(tmp_path, name):
    async with opened(tmp_path, name) as (browser, view):
        after = await browser.type(next(e.id for e in view.elements if e.name == "Find"), "lamp")
        assert after.url.endswith("/app") if name == "goes" else after.elements
