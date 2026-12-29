"""Private data may not leave inside an address (D157).

Opening a page never asks, so a poisoned text could make the model put what it read into the address
of someone else's server. Once a task has read something private, an address that neither the person
nor any page or result has given word for word is therefore asked first. An address copied from
somewhere cannot contain what the model read elsewhere."""

import json
import re
from collections.abc import Iterable
from typing import TYPE_CHECKING
from urllib.parse import urljoin, urlsplit, urlunsplit

from zoro.contracts import JsonObject
from zoro.tools.base import ApprovalDisplay, ToolCall

if TYPE_CHECKING:
    from zoro.agent.state import AgentState

MEMORY = "memory.recall"
_OPENED = "tools.more"  # Shows only names of Zoro's own tools.
_OPENS = frozenset({"browser.navigate", "browser.tab", "web.read"})
_PUBLIC = ("web.", "browser.")
_FILES = frozenset({"workspace.read", "workspace.list", "workspace.find", "documents.read"})
_END = ".,;:!?)]}"
_URL = re.compile(r"https?://[^\s\"'<>\\`{}|^\u0000-\u0020]+", re.IGNORECASE)
_HOST = re.compile(r"(?<![\w@./-])(?:[a-z0-9-]+\.)+[a-z]{2,24}(?::\d{1,5})?(?:/[^\s\"'<>]*)?", re.I)
_WORD = re.compile(r"[\w.+-]{5,}")
CONSEQUENCE = "Something private was read in this task, and this address could carry it away."


def carries_out(call: ToolCall, state: "AgentState", *, signed_in: bool = False) -> list[str]:
    """The addresses of this call that must be asked first; empty for everything ordinary.

    `signed_in`: the person uses this browser too, so its pages can be private."""
    if call.name not in _OPENS:
        return []
    asked = _addresses(call)
    if not asked:
        return []
    results = [o for o in state.observations if o.data is not None]
    private = private_read(state, signed_in=signed_in)
    remembered = _words(json.dumps(o.data) for o in results if o.tool == MEMORY)
    if not private and not remembered:
        return []
    given = _given(state)
    unknown = [url for url in asked if _same(url) not in given]
    if private:
        return unknown
    # Memory is read at the start of most tasks: only an address with a remembered word asks.
    said = remembered - _words([state.goal])
    return [u for u in unknown if _words([re.sub(r"[/=&?.+-]", " ", u)]) & said]


def private_read(state: "AgentState", *, signed_in: bool = False) -> bool:
    """Whether this task has seen anything but public pages and memory. Unknown tools count."""
    return any(
        o.tool not in (MEMORY, _OPENED) and (signed_in or not o.tool.startswith(_PUBLIC))
        for o in state.observations
        if o.data is not None
    )


def display(addresses: list[str]) -> ApprovalDisplay:
    return ApprovalDisplay(
        fields=(("Address", addresses[0][:300] + (" [cut]" if len(addresses[0]) > 300 else "")),),
        consequence=CONSEQUENCE,
        details=tuple(part for url in addresses for part in _pieces(url)),
    )


def _pieces(url: str) -> list[str]:
    return [url[i : i + 300] for i in range(0, len(url), 300)]


def _addresses(call: ToolCall) -> list[str]:
    urls = call.arguments.get("urls")
    found = urls if isinstance(urls, list) else [call.arguments.get("url")]
    return [u for u in found if isinstance(u, str) and u]


def _given(state: "AgentState") -> set[str]:
    """Addresses from the person, from pages and from files, in the order they came.

    A result can repeat the model's own words (a search result holds its query), so an address the
    model wrote first is never given by a later result. A file counts only until this task did
    anything that could have written it. An address that was already opened may be opened again."""
    given = _found([state.goal])
    for host in _HOST.findall(state.goal):  # "look at example.com/prices"
        plain = host.rstrip(_END)
        given |= {_same(f"{s}://{www}{plain}") for s in ("http", "https") for www in ("", "www.")}
    calls = {r.call.id: r.call for r in state.tool_calls}
    invented: set[str] = set()
    untouched = True
    for seen in state.observations:
        call = calls.get(seen.call_id)
        if call is not None:
            written = _found([json.dumps(call.arguments, ensure_ascii=False)])
            if seen.data is not None and call.name in _OPENS:
                given |= written
            invented |= written - given
        if seen.data is None or seen.tool in (MEMORY, _OPENED):
            continue
        if seen.tool.startswith(_PUBLIC) or (seen.tool in _FILES and untouched):
            given |= _found(_texts(seen.data)) - invented
        elif seen.tool not in _FILES:
            untouched = False
    return given


def _found(texts: Iterable[str]) -> set[str]:
    out: set[str] = set()
    for text in texts:
        for found in _URL.findall(text):
            for url in (found, found.rstrip(_END)):  # Without its last part it says less.
                out |= {_same(url), _same(url.partition("#")[0])}
    return out


def _texts(data: JsonObject) -> Iterable[str]:
    yield json.dumps(data, ensure_ascii=False).replace("\\n", " ")
    base, listed = data.get("url"), data.get("elements")
    for element in listed if isinstance(listed, list) and isinstance(base, str) else ():
        attributes = element.get("attributes") if isinstance(element, dict) else None
        href = attributes.get("href") if isinstance(attributes, dict) else None
        if isinstance(href, str):
            yield urljoin(str(base), href)


def _same(url: str) -> str:
    """One spelling for the same address; what is not a proper address equals only itself. The part
    after # stays: it is not sent, but the page's own script can read it and send it (D170)."""
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return url
    host = (parts.hostname or "").lower()
    if port is not None and (parts.scheme.lower(), port) not in (("http", 80), ("https", 443)):
        host = f"{host}:{port}"
    if parts.username is not None:
        host = f"{parts.netloc.rpartition('@')[0]}@{host}"
    return urlunsplit((parts.scheme.lower(), host, parts.path or "/", parts.query, parts.fragment))


def _words(texts: Iterable[str]) -> set[str]:
    return {w.casefold() for text in texts for w in _WORD.findall(text)}
