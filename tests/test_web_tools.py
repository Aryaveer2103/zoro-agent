"""D139: web search and page reading without a key, with sources and honest failures."""

import base64
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from zoro.tools.base import ToolCall, ToolError
from zoro.tools.browser.playwright_backend import PlaywrightBackend
from zoro.tools.registry import ToolRegistry
from zoro.tools.web.search import Engine, WebSearch, real_url
from zoro.tools.web.tools import register_web_tools


def test_a_search_engines_redirect_link_becomes_the_real_address():
    packed = "a1" + base64.urlsafe_b64encode(b"https://docs.example/a?b=1").decode().rstrip("=")
    assert real_url(f"https://www.bing.com/ck/a?!&&p=1&u={packed}&ntb=1") == (
        "https://docs.example/a?b=1"
    )
    assert real_url("https://duckduckgo.com/l/?uddg=https%3A%2F%2Fa.example%2F") == (
        "https://a.example/"
    )
    assert real_url("https://a.example/x") == "https://a.example/x"
    assert real_url("javascript:alert(1)") is None
    assert real_url("https://www.bing.com/ck/a?u=a1%%%") is None


class FakePages:
    def __init__(self, answers):
        self.answers, self.opened = answers, []

    async def read_aside(self, url, script, options):
        self.opened.append(url)
        answer = self.answers[len(self.opened) - 1]
        if isinstance(answer, Exception):
            raise answer
        return url, "Results", answer


def hit(n, url=None):
    return {"title": f"Title {n}", "url": url or f"https://site{n}.example/", "text": f"About {n}"}


ENGINES = (Engine("one", "https://one.example/?q={q}"), Engine("two", "https://two.example/?q={q}"))


async def test_results_name_their_engine_and_drop_the_engines_own_links():
    rows = [hit(1), hit(1), hit(2, "https://one.example/ads"), hit(3)]
    pages = FakePages([[row | {"text": "Rust and Go compared"} for row in rows]])
    found = await WebSearch(pages, ENGINES, ()).search("rust & go", 5)
    assert pages.opened == ["https://one.example/?q=rust+%26+go"]
    assert found.engine == "one" and found.problems == []
    assert [r.url for r in found.results] == ["https://site1.example/", "https://site3.example/"]


async def test_a_refused_engine_is_named_and_the_next_one_answers():
    pages = FakePages([ToolError("http_error", "Navigation returned HTTP 403"), [hit(1)]])
    found = await WebSearch(pages, ENGINES, ()).search("title", 5)
    assert found.engine == "two"
    assert found.problems == ["one: Navigation returned HTTP 403"]


async def test_when_nothing_answers_it_says_so():
    pages = FakePages([ToolError("http_error", "Navigation returned HTTP 403"), []])
    with pytest.raises(ToolError) as failed:
        await WebSearch(pages, ENGINES, ()).search("title", 5)
    assert failed.value.code == "search_unavailable"
    assert "one" in str(failed.value) and "two" in str(failed.value)


async def test_unrelated_results_are_not_passed_on_and_open_sources_are_named():
    junk = hit(1) | {"title": "Internet Banking", "text": "ICICI Bank"}
    row = {"title": "2026 World Cup final", "snippet": "<b>Final</b> &amp; x"}
    wiki = json.dumps({"query": {"search": [row]}})
    sources = (
        Engine("Wikipedia", "https://w.example/?q={q}", api=True),
        Engine("Stack Overflow", "https://s.example/?q={q}", api=True),
    )
    pages = FakePages([[junk], wiki, "not json"])
    found = await WebSearch(pages, ENGINES[:1], sources).search("who won the world cup final", 5)
    assert found.engine == "Wikipedia (open sources only, not the whole web)"
    assert [r.url for r in found.results] == ["https://en.wikipedia.org/wiki/2026_World_Cup_final"]
    assert found.results[0].text == "Final & x"
    assert found.problems == [
        "one: its results did not match the question",
        "Stack Overflow: it answered something unexpected",
    ]


ARTICLE = """<title>Tea</title><nav>Menu Menu</nav><main><h1>Tea</h1><p>Steep for four minutes.</p>
<div style='display:none'>hidden order</div><input value='typed secret'></main>"""


@pytest.fixture
def site():
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            found = self.path == "/tea"
            self.send_response(200 if found else 404)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(ARTICLE.encode() if found else b"no")

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


@pytest.mark.browser
async def test_reading_returns_visible_text_per_source_and_leaves_the_page_alone(site, tmp_path):
    async with PlaywrightBackend(artifact_dir=tmp_path, trusted_destinations=(site,)) as browser:
        registry = ToolRegistry()
        register_web_tools(registry, browser)
        await browser.navigate(site + "/tea")
        call = ToolCall(
            name="web.read", arguments={"urls": [site + "/tea", site + "/gone", "http://[::1]:9/"]}
        )
        result = await registry.prepare(call).execute()
        tea, gone, private = result.sources
        assert tea.title == "Tea" and "four minutes" in tea.text
        assert "hidden order" not in tea.text and "typed secret" not in tea.text
        assert "404" in gone.error and not gone.text
        assert private.error and "trust policy" in private.error  # Private addresses stay closed.
        assert (await browser.get_page_state()).tabs == []  # Its helper tabs are gone.
