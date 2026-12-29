"""Page representations: how `PlaywrightBackend` shows a page to the model and binds IDs.

Each representation owns two things: `capture` (turn the live page into a bounded `PageView`
with snapshot-scoped element IDs) and `resolve` (turn a model-supplied ID back into exactly the
node that was captured, or fail with `stale_element`). Nothing is retargeted by similarity,
and a failing representation raises; no representation falls back to another.

- `dom-snapshot-v2` (default): main text plus a flat list of up to 60 visible elements, with
  value-free form state: `filled` ("true"/"false") on text-entry fields and the live `checked`
  state of checkboxes/radios. Never a field's value. An ID maps to an ElementHandle taken in
  the same in-page pass.
- `dom-snapshot-v1`: the same pass without form state (the default until 2026-09-25).
- `hybrid-context-v1`: the same pass, plus each element's nearest heading or table-row label
  and the live checked state of checkboxes/radios.
- `aria-snapshot-v1`: Playwright's AI-mode ARIA tree, sanitized by `aria.sanitize`. An ID maps
  to Playwright's `aria-ref` in the latest snapshot, which only matches that exact node.
"""

from collections.abc import Iterable
from pathlib import Path
from typing import Protocol

from playwright.async_api import ElementHandle, Error, Frame, Page

from zoro.policy.approvals import page_origin
from zoro.tools.base import ToolError
from zoro.tools.browser import aria
from zoro.tools.browser.page_state import AriaPageState, InteractiveElement, PageState, PageView

_SNAPSHOT = Path(__file__).with_name("snapshot.js").read_text(encoding="utf-8")
_SELECTOR = "a[href],button,input:not([type=hidden]),textarea,select,[role],[tabindex]"
_MAX_SCAN = 5000  # Candidates examined inside the page; bounds pathological documents.
_MAX_ELEMENTS = 60  # Visible elements exported to the model.
_MAX_FRAMES = 5  # Child frames shown (v2 only); the rest are counted as truncated.
_MAX_FRAME_TEXT = 1500
_MAX_ARIA_CHARS = 8000  # Playwright's tree is unbounded (140,741 chars for 2,000 links).
_VISIBLE_TEXT = """limit => {
    const visible = el => el && el.getClientRects().length > 0
        && getComputedStyle(el).visibility !== 'hidden';
    // The main part; without one, the article; with several (a list of products or news), the
    // smallest part of the page that holds them all.
    const shown = what => Array.from(document.querySelectorAll(what)).filter(visible);
    const articles = shown('article');
    let root = shown('main,[role=main]')[0] || articles[0] || document.body;
    if (articles.includes(root))
        while (root !== document.body && !articles.every(a => root.contains(a)))
            root = root.parentElement;
    if (!visible(root) || root.isContentEditable) return '';
    const editable = el => el.isContentEditable
        || Array.from(el.querySelectorAll('[contenteditable]')).some(e => e.isContentEditable);
    if (!editable(root)) return root.innerText.slice(0, limit);
    // Text typed into an editable region is a field value, like an input's, so it is left out.
    // innerText cannot skip a subtree: walk down only toward editable regions, and use
    // innerText for every subtree without one, with line breaks around block elements.
    const read = node => {
        if (node.nodeType === Node.TEXT_NODE) {
            const style = getComputedStyle(node.parentElement);
            return style.visibility === 'visible' ? node.data.replace(/\\s+/g, ' ') : '';
        }
        if (node.nodeType !== Node.ELEMENT_NODE || node.isContentEditable) return '';
        const style = getComputedStyle(node);
        if (style.display === 'none') return '';
        const text = editable(node) ? Array.from(node.childNodes, read).join('') : node.innerText;
        return style.display.startsWith('inline') ? text : `\\n${text}\\n`;
    };
    return Array.from(root.childNodes, read).join('')
        .replace(/ *\\n */g, '\\n').replace(/\\n{3,}/g, '\\n\\n').trim().slice(0, limit);
}"""


def _stale() -> ToolError:
    return ToolError("stale_element", "Unknown or stale element ID; request page state again")


class Representation(Protocol):
    name: str

    async def capture(self, page: Page, snapshot: int) -> PageView:
        """Bounded page view. An ID is valid while its exact node is in the latest view."""
        ...

    async def resolve(self, page: Page, element_id: str) -> ElementHandle:
        """The exact captured node for an ID of the latest capture, or `stale_element`. A node
        whose role or name is no longer what the view showed fails with `target_changed`."""
        ...

    async def invalidate(self) -> None:
        """Forget every ID. Called before each capture and navigation."""
        ...


async def visible_text(page: Page | Frame, limit: int = 6001) -> str:
    text: str = await page.evaluate(_VISIBLE_TEXT, limit)
    return text


class DomSnapshot:
    """One in-page pass over visible candidates; Python keeps a handle to each exported node."""

    def __init__(self, name: str = "dom-snapshot-v2", *, context: bool = False, state: bool = True):
        self.name = name
        self.context = context
        self.state = state
        self._elements: dict[str, ElementHandle] = {}
        self._shown: dict[str, tuple[str, str]] = {}  # Role and name each ID was shown with.
        self._frames: dict[str, Frame] = {}  # The frame each ID's node lives in.
        self.from_view = False  # Set by browser.scroll; a navigation clears it.

    async def invalidate(self) -> None:
        previous, self._elements, self._shown = self._elements, {}, {}
        self._frames = {}
        self.from_view = False
        await self._dispose(previous.values())

    @staticmethod
    async def _dispose(handles: Iterable[ElementHandle]) -> None:
        for handle in handles:
            try:
                await handle.dispose()
            except Error:
                pass  # Navigation already destroyed these handles.

    async def capture(self, page: Page, snapshot: int) -> PageState:
        previous, self._elements, self._shown = self._elements, {}, {}
        frames, self._frames = self._frames, {}
        try:
            return await self._capture(page, snapshot, previous, frames)
        finally:
            await self._dispose(previous.values())

    async def _capture(
        self,
        page: Page,
        snapshot: int,
        previous: dict[str, ElementHandle],
        frames: dict[str, Frame],
    ) -> PageState:
        main = page.main_frame
        elements, truncated = await self._scan(
            main, f"s{snapshot}e", {i: h for i, h in previous.items() if frames.get(i) is main}
        )
        text = await visible_text(page)
        if self.state:
            shown = 0
            for frame in page.frames[1:]:
                if len(elements) >= _MAX_ELEMENTS or shown >= _MAX_FRAMES:
                    truncated = True
                    break
                try:
                    if not await self._frame_visible(frame):
                        continue
                    own = {i: h for i, h in previous.items() if frames.get(i) is frame}
                    found, cut = await self._scan(
                        frame, f"s{snapshot}f{shown + 1}e", own, _MAX_ELEMENTS - len(elements)
                    )
                    inner = (await visible_text(frame, _MAX_FRAME_TEXT)).strip()
                except Error:
                    continue  # The frame went away or is still loading; the page is still read.
                shown += 1
                site = page_origin(frame.url) or page_origin(page.url) or "unknown"
                for element in found:
                    element.attributes["frame"] = site  # Also what the approval card names.
                elements += found
                truncated = truncated or cut
                if inner and len(text) <= 6000:
                    text += f"\n[Frame from {site}]\n{inner}"
        title = await page.title()
        return PageState(
            url=page.url,
            title=title[:300],
            text=text[:6000],
            elements=elements,
            text_truncated=len(text) > 6000,
            elements_truncated=truncated,
        )

    @staticmethod
    async def _frame_visible(frame: Frame) -> bool:
        if frame.is_detached() or not frame.url.startswith(("http:", "https:", "about:srcdoc")):
            return False
        owner = await frame.frame_element()
        try:
            box = await owner.bounding_box() if await owner.is_visible() else None
        finally:
            await owner.dispose()
        return box is not None and box["width"] > 20 and box["height"] > 20

    async def _scan(
        self,
        frame: Frame,
        prefix: str,
        previous: dict[str, ElementHandle],
        limit: int = _MAX_ELEMENTS,
    ) -> tuple[list[InteractiveElement], bool]:
        elements: list[InteractiveElement] = []
        options: dict[str, object] = {
            "selector": _SELECTOR,
            "maxScan": _MAX_SCAN,
            "maxElements": limit,
        }
        if self.context:
            options["context"] = True
        if self.state:
            options["state"] = True
        if self.from_view:
            options["fromView"] = True
        known = list(previous)
        try:
            result = await frame.evaluate_handle(
                _SNAPSHOT, {**options, "known": [previous[i] for i in known]}
            )
        except Error:
            # A new document: handles of the old one cannot be passed in. No ID carries over.
            known = []
            result = await frame.evaluate_handle(_SNAPSHOT, options)
        try:
            summaries, truncated, same = await result.evaluate(
                "s => [s.summaries, s.truncated, s.same]"
            )
            array = await result.get_property("elements")
            nodes = await array.get_properties()
            await array.dispose()
        finally:
            await result.dispose()
        for index, summary in enumerate(summaries):
            handle = nodes[str(index)].as_element()
            if handle is None:
                continue
            element_id = known[same[index]] if same[index] >= 0 else f"{prefix}{index + 1}"
            self._elements[element_id] = handle
            self._frames[element_id] = frame
            self._shown[element_id] = (summary["role"], summary["name"])
            elements.append(InteractiveElement(id=element_id, **summary))
        return elements, truncated

    async def resolve(self, page: Page, element_id: str) -> ElementHandle:
        handle = self._elements.get(element_id)
        if handle is None:
            raise _stale()
        try:
            now = await self._frames[element_id].evaluate(
                _SNAPSHOT, {"only": handle, "context": self.context, "state": self.state}
            )
        except Error as exc:
            raise _stale() from exc
        if now is not None and (now["role"], now["name"]) != self._shown[element_id]:
            raise ToolError(
                "target_changed",
                "This element now says something else than when it was shown; request page state",
            )
        return handle


class AriaSnapshot:
    """Playwright's AI-mode ARIA snapshot (`page.aria_snapshot(mode="ai")`), sanitized.

    Playwright resolves `aria-ref=<ref>` only against the most recent AI snapshot of each
    frame, and only if that exact node is still connected. Zoro accepts an ID only if the
    parser found its ref in the text sent from the latest capture, which also keeps model
    text out of the selector string.
    """

    name = "aria-snapshot-v1"

    def __init__(self) -> None:
        self._refs: dict[str, str] = {}
        self._resolved: list[ElementHandle] = []

    async def invalidate(self) -> None:
        self._refs = {}
        previous, self._resolved = self._resolved, []
        for handle in previous:
            try:
                await handle.dispose()
            except Error:
                pass

    async def capture(self, page: Page, snapshot: int) -> AriaPageState:
        await self.invalidate()
        await self._reject_editable_regions(page)
        raw = await page.aria_snapshot(mode="ai")
        await self._reject_editable_regions(page)
        title = await page.title()
        sanitized = aria.sanitize(raw, snapshot, _MAX_ARIA_CHARS)
        self._refs = sanitized.refs
        return AriaPageState(
            url=page.url,
            title=title[:300],
            snapshot=sanitized.snapshot,
            # Withheld unparseable lines also make the view incomplete (0 on every fixture).
            truncated=sanitized.truncated or sanitized.dropped_lines > 0,
        )

    @staticmethod
    async def _reject_editable_regions(page: Page) -> None:
        # The comparison-only ARIA tree does not identify role-less editors, or their
        # text used in another node's name. Do not emit an unsafe tree or change views.
        # Playwright CSS locators include open shadow roots; ARIA also includes frames.
        for frame in page.frames:
            if await frame.locator("[contenteditable], html").evaluate_all(
                "els => document.designMode === 'on' || els.some(el => el.isContentEditable)"
            ):
                raise ToolError(
                    "page_unavailable",
                    "ARIA comparison view does not support editable regions; use dom-snapshot-v2",
                )

    async def resolve(self, page: Page, element_id: str) -> ElementHandle:
        ref = self._refs.get(element_id)
        if ref is None or not aria.PLAYWRIGHT_REF.fullmatch(ref):
            raise _stale()
        handles = await page.locator(f"aria-ref={ref}").element_handles()
        if len(handles) != 1:
            for handle in handles:
                await handle.dispose()
            raise _stale()
        self._resolved.append(handles[0])
        return handles[0]


REPRESENTATIONS = ("dom-snapshot-v2", "dom-snapshot-v1", "hybrid-context-v1", "aria-snapshot-v1")
DEFAULT_REPRESENTATION = "dom-snapshot-v2"


def create(name: str) -> Representation:
    """A fresh representation by identifier. Unknown names are a configuration error."""
    if name == "dom-snapshot-v2":
        return DomSnapshot()
    if name == "dom-snapshot-v1":
        return DomSnapshot(name, state=False)
    if name == "hybrid-context-v1":
        return DomSnapshot(name, context=True, state=False)
    if name == "aria-snapshot-v1":
        return AriaSnapshot()
    raise ValueError(f"Unknown page representation: {name!r}")
