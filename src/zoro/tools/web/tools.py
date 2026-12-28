import asyncio
from typing import Any

from pydantic import Field, field_validator

from zoro.contracts import Model
from zoro.policy.risk import ActionRisk
from zoro.tools.base import Tool, ToolError
from zoro.tools.browser.page_state import validate_url
from zoro.tools.browser.representations import _VISIBLE_TEXT
from zoro.tools.registry import ToolRegistry
from zoro.tools.web.search import ENGINES, Engine, SearchResult, WebSearch

_TOTAL_CHARS = 7500


class SearchArgs(Model):
    query: str = Field(min_length=1, max_length=300)
    limit: int = Field(default=6, ge=1, le=10)


class ReadArgs(Model):
    urls: list[str] = Field(min_length=1, max_length=3)
    offset: int = Field(default=0, ge=0, le=200_000)

    @field_validator("urls")
    @classmethod
    def http(cls, urls: list[str]) -> list[str]:
        for url in urls:
            if len(url) > 4000:
                raise ValueError("URL too long")
            try:
                validate_url(url)
            except ToolError as exc:
                raise ValueError(str(exc)) from exc
        return urls


class Source(Model):
    url: str
    title: str = ""
    text: str = ""
    next_offset: int | None = None
    error: str | None = Field(default=None, exclude_if=lambda v: v is None)


class ReadResult(Model):
    sources: list[Source]
    untrusted: bool = True


def register_web_tools(registry: ToolRegistry, pages: Any, search_url: str | None = None) -> None:
    """`search_url`: the person's own SearXNG (or other) results page with one {q}, asked first."""
    own = (Engine("your search server", search_url),) if search_url else ()
    finder = WebSearch(pages, own + ENGINES)

    async def search(args: SearchArgs) -> SearchResult:
        return await finder.search(args.query, args.limit)

    async def read(args: ReadArgs) -> ReadResult:
        size = _TOTAL_CHARS // len(args.urls)

        async def one(url: str) -> Source:
            try:
                final, title, text = await pages.read_aside(url, _VISIBLE_TEXT, 200_000)
            except ToolError as exc:
                return Source(url=url, error=str(exc))
            end = args.offset + size
            return Source(
                url=final,
                title=title[:200],
                text=text[args.offset : end],
                next_offset=end if end < len(text) else None,
            )

        return ReadResult(sources=list(await asyncio.gather(*map(one, args.urls))))

    registry.register(
        Tool(
            "web.search",
            "Search the web; returns titles, links and snippets. Read the pages before relying "
            "on them",
            SearchArgs,
            SearchResult,
            ActionRisk.READ,
            search,
        )
    )
    registry.register(
        Tool(
            "web.read",
            "Read the text of up to 3 pages at once without opening them in the browser tab",
            ReadArgs,
            ReadResult,
            ActionRisk.READ,
            read,
        )
    )
