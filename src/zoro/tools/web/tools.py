import asyncio
import hashlib
from typing import Any

from pydantic import Field, field_validator

from zoro.contracts import Model
from zoro.policy.risk import ActionRisk
from zoro.tools.base import Tool, ToolError
from zoro.tools.browser.backend import MAX_PAGE_TEXT_CHARS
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
    offset: int = Field(default=0, ge=0, le=MAX_PAGE_TEXT_CHARS)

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
    # Of each whole text, for code that watches a page (D182). Never shown to a model.
    marks: list[str] = Field(default_factory=list, exclude=True)


def register_web_tools(registry: ToolRegistry, pages: Any, search_url: str | None = None) -> None:
    """`search_url`: the person's own SearXNG (or other) results page with one {q}, asked first."""
    own = (Engine("your search server", search_url),) if search_url else ()
    finder = WebSearch(pages, own + ENGINES)

    async def search(args: SearchArgs) -> SearchResult:
        return await finder.search(args.query, args.limit)

    async def read(args: ReadArgs) -> ReadResult:
        size = _TOTAL_CHARS // len(args.urls)

        marks: dict[int, str] = {}

        async def one(place: int, url: str) -> Source:
            try:
                final, title, text = await pages.read_aside(url, _VISIBLE_TEXT, MAX_PAGE_TEXT_CHARS)
            except ToolError as exc:
                return Source(url=url, error=str(exc))
            plain = " ".join(text.split())
            marks[place] = hashlib.sha256(plain.encode("utf-8", "replace")).hexdigest()
            end = args.offset + size
            return Source(
                url=final,
                title=title[:200],
                text=text[args.offset : end],
                next_offset=end if end < len(text) else None,
            )

        sources = await asyncio.gather(*(one(n, url) for n, url in enumerate(args.urls)))
        return ReadResult(
            sources=list(sources), marks=[marks.get(n, "") for n in range(len(sources))]
        )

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
