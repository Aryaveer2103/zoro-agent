"""Web search without a key (D139). Zoro opens a search page in its own browser, as the person
would, and reads the result links. No engine is asked twice, no captcha is answered, and the
result says which engine answered and which refused.

Engines treat automated browsers badly: some refuse, and one returns unrelated pages. So a result
counts only if it matches the question, and what is left falls back to open sources with public
APIs (Wikipedia, Stack Overflow, Hacker News), which are named as such."""

import asyncio
import base64
import binascii
import html
import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import parse_qs, quote, quote_plus, urlsplit

from pydantic import Field

from zoro.contracts import Model
from zoro.tools.base import ToolError
from zoro.tools.browser.page_state import validate_url


@dataclass(frozen=True)
class Engine:
    name: str
    template: str  # One {q}.
    api: bool = False  # Answers JSON (see _api_hits) instead of a results page.

    def url(self, query: str) -> str:
        return self.template.replace("{q}", quote_plus(query))


ENGINES = (Engine("Bing", "https://www.bing.com/search?q={q}"),)
OPEN_SOURCES = (
    Engine(
        "Wikipedia",
        "https://en.wikipedia.org/w/api.php?action=query&list=search&format=json&srlimit=5"
        "&srsearch={q}",
        api=True,
    ),
    Engine(
        "Stack Overflow",
        "https://api.stackexchange.com/2.3/search/advanced?order=desc&sort=relevance"
        "&site=stackoverflow&pagesize=5&q={q}",
        api=True,
    ),
    Engine("Hacker News", "https://hn.algolia.com/api/v1/search?hitsPerPage=5&query={q}", api=True),
)
_COMMON = frozenset(
    "a an and are at be best by can did do does for from has have how i in is it latest me my new "
    "of on or that the their there this to was what when where which who why will with you".split()
)

# Links that carry a heading, with the text around them. Works for the result pages of every
# engine above without naming their classes, so a redesign breaks it less easily.
_RESULTS = """({limit}) => {
    const compact = t => (t || '').replace(/\\s+/g, ' ').trim();
    const out = [];
    for (const a of document.querySelectorAll('a[href]')) {
        const heading = a.closest('h2,h3') || a.querySelector('h2,h3')
            || a.closest('.mw-search-result-heading');
        if (!heading || !a.getClientRects().length) continue;
        const title = compact(a.innerText).slice(0, 200);
        if (!title) continue;
        let box = heading.closest('li,article') || heading.parentElement;
        for (let i = 0; box && i < 4 && compact(box.innerText).length < title.length + 60; i++) {
            box = box.parentElement;
        }
        const text = compact(box && box.innerText).replace(title, '').slice(0, 300).trim();
        out.push({title, url: a.href, text});
        if (out.length >= limit) break;
    }
    return out;
}"""


_JSON = "() => document.body.innerText"


class Pages(Protocol):
    async def read_aside(
        self, url: str, script: str, options: dict[str, Any]
    ) -> tuple[str, str, Any]: ...


class SearchHit(Model):
    title: str = Field(max_length=200)
    url: str
    text: str = Field(max_length=300)


class SearchResult(Model):
    engine: str
    results: list[SearchHit]
    problems: list[str] = Field(default_factory=list, exclude_if=lambda v: not v)
    untrusted: bool = True


def real_url(link: str) -> str | None:
    """The address behind an engine's own redirect link, or None if it is not a web address."""
    parts = urlsplit(link)
    query = parse_qs(parts.query)
    host = parts.hostname or ""
    if host.endswith("bing.com") and parts.path.startswith("/ck/"):
        packed = query.get("u", [""])[0]
        try:
            link = base64.b64decode(
                packed[2:] + "=" * (-len(packed[2:]) % 4), altchars=b"-_", validate=True
            ).decode()
        except (binascii.Error, UnicodeDecodeError, ValueError):
            return None
    elif host.endswith("duckduckgo.com") and "uddg" in query:
        link = query["uddg"][0]
    try:
        return validate_url(link)
    except ToolError:
        return None


def _words(text: str) -> set[str]:
    words = re.findall(r"\w+", text.casefold())
    # A crude plural/verb trim, so "timeouts" matches "timeout".
    return {w[:-1] if len(w) > 4 and w.endswith("s") else w for w in words if w not in _COMMON}


def matches(query: str, hit: SearchHit) -> bool:
    """At least half of the question's own words appear in the result."""
    wanted = _words(query)
    return not wanted or 2 * len(wanted & _words(f"{hit.title} {hit.text} {hit.url}")) >= len(
        wanted
    )


def _plain(text: object) -> str:
    return html.unescape(re.sub(r"<[^>]*>", "", str(text or "")))


def _api_hits(raw: str) -> list[SearchHit]:
    """The three known public answers; anything else is no result."""
    data = json.loads(raw)
    rows: list[tuple[str, str, str]] = []
    if isinstance(data.get("query"), dict):  # Hacker News echoes the query as a string.
        for item in data["query"]["search"]:
            address = "https://en.wikipedia.org/wiki/" + quote(item["title"].replace(" ", "_"))
            rows.append((item["title"], address, item.get("snippet", "")))
    for item in data.get("items", []):
        note = f"{item.get('answer_count', 0)} answers; tags: {', '.join(item.get('tags', []))}"
        rows.append((item["title"], item["link"], note))
    for item in data.get("hits", []):
        address = item.get("url") or f"https://news.ycombinator.com/item?id={item['objectID']}"
        rows.append((item.get("title") or "", address, f"{item.get('points', 0)} points"))
    return [
        SearchHit(title=_plain(title)[:200], url=url, text=_plain(text)[:300])
        for title, url, text in rows
        if title and real_url(url)
    ]


def _site(url: str) -> str:
    return ".".join((urlsplit(url).hostname or "").split(".")[-2:])


class WebSearch:
    def __init__(
        self,
        pages: Pages,
        engines: Sequence[Engine] = ENGINES,
        open_sources: Sequence[Engine] = OPEN_SOURCES,
    ):
        self.pages, self.engines = pages, tuple(engines)
        self.open_sources = tuple(open_sources)

    async def search(self, query: str, limit: int) -> SearchResult:
        problems: list[str] = []
        for engine in self.engines:
            address = engine.url(query)
            try:
                _, _, found = await self.pages.read_aside(address, _RESULTS, {"limit": 30})
            except ToolError as exc:
                problems.append(f"{engine.name}: {exc}")
                continue
            hits: dict[str, SearchHit] = {}
            for item in found:
                url = real_url(str(item["url"]))
                if url is None or _site(url) == _site(address):
                    continue
                hit = SearchHit(title=item["title"], url=url, text=item["text"])
                if matches(query, hit):
                    hits.setdefault(url, hit)
            if hits:
                results = list(hits.values())[:limit]
                return SearchResult(engine=engine.name, results=results, problems=problems)
            problems.append(
                f"{engine.name}: "
                + ("its results did not match the question" if found else "no results on the page")
            )
        answers = await asyncio.gather(*(self._open(e, query) for e in self.open_sources))
        kept: list[SearchHit] = []
        names = []
        for source, answer in zip(self.open_sources, answers, strict=True):
            if isinstance(answer, str):
                problems.append(f"{source.name}: {answer}")
                continue
            good = [hit for hit in answer if matches(query, hit)][:4]
            if good:
                names.append(source.name)
                kept += good
        if kept:
            engine_name = f"{', '.join(names)} (open sources only, not the whole web)"
            return SearchResult(engine=engine_name, results=kept[:limit], problems=problems)
        raise ToolError(
            "search_unavailable", ("Web search did not work. " + "; ".join(problems))[:600]
        )

    async def _open(self, source: Engine, query: str) -> list[SearchHit] | str:
        try:
            _, _, raw = await self.pages.read_aside(source.url(query), _JSON, {})
            return _api_hits(str(raw))
        except ToolError as exc:
            return str(exc)
        except (ValueError, KeyError, TypeError):
            return "it answered something unexpected"
