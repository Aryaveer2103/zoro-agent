import functools
import http.server
import re
import threading
from pathlib import Path

import pytest

from zoro.tools.base import ToolCall
from zoro.tools.browser.playwright_backend import PlaywrightBackend
from zoro.tools.browser.tools import register_browser_tools
from zoro.tools.registry import ToolRegistry

pytestmark = pytest.mark.browser

FIXTURES = Path(__file__).with_name("fixtures")


@pytest.fixture
def long_page_url():
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(FIXTURES))
    handler.log_message = lambda *args: None  # type: ignore[method-assign]
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


async def test_a_page_of_15000_visible_characters_is_read_in_three_calls(long_page_url, tmp_path):
    expected = re.search(r"<p>(.*)</p>", (FIXTURES / "long_page.html").read_text())[1]
    assert len(expected) == 15_000
    async with PlaywrightBackend(
        artifact_dir=tmp_path, trusted_destinations=(long_page_url,)
    ) as browser:
        registry = ToolRegistry()
        register_browser_tools(registry, browser)
        await browser.navigate(long_page_url + "/long_page.html")
        pages, offset = [], 0
        while offset is not None:
            call = ToolCall(name="browser.extract_text", arguments={"offset": offset})
            page = (await registry.prepare(call).execute()).model_dump()
            pages.append(page)
            offset = page["next_offset"]
    assert [len(p["text"]) for p in pages] == [6000, 6000, 3000]
    assert {p["total_chars"] for p in pages} == {15_000}
    assert "".join(p["text"] for p in pages) == expected
