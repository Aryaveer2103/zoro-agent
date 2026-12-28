import pytest

from zoro.tools.base import ToolCall, ToolError
from zoro.tools.browser.tools import register_browser_tools
from zoro.tools.registry import ToolRegistry


class TextBackend:
    def __init__(self, text):
        self.text = text

    async def extract_text(self):
        return self.text


def _text(n):
    return "".join(chr(97 + i % 26) + str(i % 10) for i in range(n))[:n]


async def _read(backend, **arguments):
    registry = ToolRegistry()
    register_browser_tools(registry, backend)
    prepared = registry.prepare(ToolCall(name="browser.extract_text", arguments=arguments))
    return (await prepared.execute()).model_dump()


async def test_offsets_page_through_a_long_text():
    backend = TextBackend(_text(15_000))
    pages = [await _read(backend, offset=offset) for offset in (0, 6000, 12000)]
    assert [len(p["text"]) for p in pages] == [6000, 6000, 3000]
    assert [p["next_offset"] for p in pages] == [6000, 12000, None]
    assert [p["total_chars"] for p in pages] == [15_000] * 3
    assert "".join(p["text"] for p in pages) == backend.text


@pytest.mark.parametrize("offset", [15_000, 200_000])
async def test_an_offset_at_or_past_the_end_is_empty_not_an_error(offset):
    page = await _read(TextBackend(_text(15_000)), offset=offset)
    assert page["text"] == "" and page["next_offset"] is None and page["total_chars"] == 15_000


@pytest.mark.parametrize("offset", [-1, 200_001])
async def test_an_offset_out_of_range_is_an_invalid_argument(offset):
    with pytest.raises(ToolError) as caught:
        await _read(TextBackend(_text(100)), offset=offset)
    assert caught.value.code == "invalid_arguments"


async def test_total_chars_is_capped_at_200000():
    page = await _read(TextBackend(_text(250_000)), offset=0)
    assert page["total_chars"] == 200_000 and page["next_offset"] == 6000
    last = await _read(TextBackend(_text(250_000)), offset=198_000)
    assert len(last["text"]) == 2000 and last["next_offset"] is None


async def test_no_offset_returns_the_first_six_thousand_characters():
    backend = TextBackend(_text(15_000))
    page = await _read(backend)
    assert page["text"] == backend.text[:6000]
    assert page == await _read(backend, offset=0)
