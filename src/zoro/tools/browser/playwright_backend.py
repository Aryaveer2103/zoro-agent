"""Single disposable browser context. IDs bind to exact nodes; nothing is retargeted.

How a page is shown to the model, and how an ID finds its node, is the job of the
`Representation` (see `representations.py`). The default is `dom-snapshot-v2`.
"""

import asyncio
import hashlib
import os
import re
import shutil
import unicodedata
from collections.abc import Coroutine, Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from time import monotonic
from types import TracebackType
from typing import Any, Literal, Self
from urllib.parse import urlsplit
from uuid import uuid4

from playwright.async_api import (
    Browser,
    BrowserContext,
    Download,
    ElementHandle,
    Error,
    FilePayload,
    Frame,
    Page,
    Playwright,
    ProxySettings,
    Request,
    async_playwright,
)
from playwright.async_api import TimeoutError as PlaywrightTimeout

from zoro.contracts import Picture
from zoro.tools.base import ToolError
from zoro.tools.browser.backend import MAX_PAGE_TEXT_CHARS
from zoro.tools.browser.egress import BrowserEgressGate
from zoro.tools.browser.guards import SECRET_FIELD, is_purchase
from zoro.tools.browser.page_state import (
    AriaPageState,
    DownloadResult,
    PageState,
    PageView,
    ScrolledPageState,
    SelectedAriaPageState,
    SelectedPageState,
    validate_url,
)
from zoro.tools.browser.representations import (
    DEFAULT_REPRESENTATION,
    DomSnapshot,
    create,
    visible_text,
)
from zoro.tools.browser.trust import DestinationTrust
from zoro.tools.browser.window import keep_the_keyboard

_NET_ERROR = re.compile(r"net::ERR_[A-Z_]+")
_INTERRUPTED = "interrupted by another navigation"
_ERROR_DOCUMENT = "chrome-error://"
# Upper bound on waiting for Chromium's error document after a network-level failure. It
# committed 43-65 ms after the exception in every trial; the bound only matters if it never does.
_ERROR_DOCUMENT_WAIT_S = 2.0
_PAGE_RESET_S = 2.0
_SCROLL = Path(__file__).with_name("scroll.js").read_text(encoding="utf-8")
# D183: after an action, wait while the page really changes, instead of a fixed time or none.
_QUIET = Path(__file__).with_name("quiet.js").read_text(encoding="utf-8")
_DOUBT = Path(__file__).with_name("doubt.js").read_text(encoding="utf-8")
_QUIET_MS = 60
_CHANGING_S = 2.0
_ANSWERS = frozenset({"document", "xhr", "fetch", "script"})
_TOP_OF_SECTION = 400  # With a link to a section, this much of the page's start says what it is.
_THIN_TEXT = 200  # A page that shows less than this just after loading is probably still filling.
_HELD = {
    "empty": "The field is empty after typing: the page took the text out again.",
    "other": "The field holds something else than was typed: the page changed or shortened it.",
}
STILL_LOADING = "The page was still loading something when I read it."
_MAX_TABS = 8
_KEPT_S = 20.0  # A page changes by itself too, so a kept reading is not kept long.
_MAX_DOWNLOAD_BYTES = 200_000_000
_MIN_FREE_BYTES = 1_000_000_000  # A download never fills the disk.
_DOWNLOAD_START_S = 15.0
_DOWNLOAD_S = 120.0
_DOWNLOAD_BLOCKED = "A file download was stopped. Use browser.download on the link to save it."
MAX_LOOK_FRAMES = 6
_SECRET_MARK = "data-zoro-hidden"
_MARK_SECRETS = f"""mark => {{ const secret = {SECRET_FIELD};
    for (const el of document.querySelectorAll('input, textarea'))
        secret(el) ? el.setAttribute(mark, '') : el.removeAttribute(mark); }}"""
_WAIT_POLL_S = 0.1  # browser.wait_for re-reads the page text this often.


def _fold(text: str) -> str:
    # NFKC makes "..." match "…" (a model wrote one for the other) and a no-break space match
    # a space; case and runs of whitespace are ignored.
    return " ".join(unicodedata.normalize("NFKC", text).split()).casefold()


def _safe_name(suggested: str) -> str:
    """The site's file name without folders, control characters or a leading dot."""
    last = re.split(r"[/\\]", unicodedata.normalize("NFC", suggested))[-1]
    kept = "".join(
        "_" if c in '<>:"|?*' else c for c in last if unicodedata.category(c)[0] != "C"
    ).strip(" .")
    stem, dot, suffix = kept.rpartition(".")
    name = f"{stem[:80]}{dot}{suffix[:16]}" if stem else kept[:80]
    return name or "download"


def display_arguments() -> list[str]:
    """Chromium looks for X11 first; a Wayland desktop without XWayland has none."""
    wayland = os.environ.get("WAYLAND_DISPLAY") and not os.environ.get("DISPLAY")
    return ["--ozone-platform=wayland"] if wayland else []


# Calls between browsers (WebRTC) do not use the proxy, so the gate cannot see them (D170).
_NO_WAY_AROUND = ["--force-webrtc-ip-handling-policy=disable_non_proxied_udp"]


class PlaywrightBackend:
    def __init__(
        self,
        *,
        artifact_dir: Path,
        headless: bool = True,
        action_timeout_ms: float = 10_000,
        navigation_timeout_ms: float = 20_000,
        egress_proxy: str | None = None,
        trusted_destinations: tuple[str, ...] = (),
        representation: str = DEFAULT_REPRESENTATION,
        downloads_dir: Path | None = None,
        profile_dir: Path | None = None,
        first_snapshot: int = 0,
    ):
        self.artifact_dir = artifact_dir
        self.headless = headless
        self.action_timeout_ms = action_timeout_ms
        self.navigation_timeout_ms = navigation_timeout_ms
        # The eval harness supplies its own fixture proxy; normal sessions get a separate
        # production gate. Route interception misses redirect targets.
        self.egress_proxy = egress_proxy
        # The caller-owned eval proxy remains a separate, fixture-only confinement layer.
        # Normal operation always uses the production gate; model actions cannot set either.
        self._trust = DestinationTrust(trusted_destinations) if egress_proxy is None else None
        self._gate = BrowserEgressGate(self._trust) if self._trust is not None else None
        self.representation = create(representation)  # Unknown names fail here, not later.
        self._playwright: Playwright | None = None
        self._browser: Browser | None = None
        self._page: Page | None = None
        self._context: BrowserContext | None = None
        self.downloads_dir = downloads_dir or artifact_dir / "downloads"
        # D138: a separate profile the person signs into themselves; None keeps nothing.
        self.profile_dir = profile_dir
        self._tabs: list[Page] = []
        self._asked: set[Request] = set()  # What the page asked for and still waits for.
        self._answered = asyncio.Event()
        self._typed: list[ElementHandle] = []  # Fields of the page itself that Zoro filled.
        self._expecting_download = False
        self._notice: str | None = None
        self._keyboard: asyncio.Task[None] | None = None  # D224
        self._snapshot = first_snapshot
        self._kept_text: tuple[tuple[int, str, int], float, str] | None = None
        self._popup_tasks: set[asyncio.Task[None]] = set()
        self._allow_new_page = False
        self.person_used = False  # Set for good once the person takes over (Session.private_pages).

    async def __aenter__(self) -> Self:
        try:
            if self._gate is not None:
                await self._gate.start()
            self._playwright = await async_playwright().start()
            proxy_url = self.egress_proxy or (self._gate.proxy_url if self._gate else None)
            proxy = ProxySettings(server=proxy_url, bypass="<-loopback>") if proxy_url else None
            shown = _NO_WAY_AROUND + ([] if self.headless else display_arguments())
            self._keyboard = None if self.headless else keep_the_keyboard()
            if self.profile_dir is None:
                self._browser = await self._playwright.chromium.launch(
                    headless=self.headless, proxy=proxy, args=shown
                )
                context = await self._browser.new_context(accept_downloads=True)
                self._context = context
                self._page = await context.new_page()
            else:
                await asyncio.to_thread(self.profile_dir.mkdir, 0o700, True, True)
                await asyncio.to_thread(self.profile_dir.chmod, 0o700)
                context = await self._playwright.chromium.launch_persistent_context(
                    self.profile_dir,
                    headless=self.headless,
                    proxy=proxy,
                    accept_downloads=True,
                    args=shown,
                )
                self._context = context
                # Pages restored from last time are not this task's: start with an empty one.
                self._page = await context.new_page()
                for old in context.pages:
                    if old is not self._page:
                        await old.close(run_before_unload=False)
            self._tabs = [self._page]
            self._prepare_page(self._page)
            context.on("page", self._on_new_page)
            return self
        except BaseException:
            await self.aclose()
            raise

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        if self._keyboard is not None:
            self._keyboard.cancel()
        try:
            if self._popup_tasks:
                await asyncio.gather(*self._popup_tasks)
            if self._browser:
                await self._browser.close()
            elif self._context:
                await self._context.close()  # Writes the profile to disk.
        finally:
            try:
                if self._playwright:
                    await self._playwright.stop()
            finally:
                if self._gate is not None:
                    await self._gate.close()
                self._page = None
                self._context = None
                self._tabs = []
                self._browser = None
                self._playwright = None

    @property
    def usable(self) -> bool:
        """False once the person closed the window (its last page) or the browser ended."""
        if self._context is None or (self._browser and not self._browser.is_connected()):
            return False
        return any(not page.is_closed() for page in self._context.pages)

    @property
    def snapshot(self) -> int:
        return self._snapshot

    def _prepare_page(self, page: Page) -> None:
        page.set_default_timeout(self.action_timeout_ms)
        page.set_default_navigation_timeout(self.navigation_timeout_ms)
        page.on("download", self._on_download)
        page.on("request", self._on_request)
        page.on("requestfinished", self._on_request_over)
        page.on("requestfailed", self._on_request_over)
        page.on("framenavigated", self._on_navigated)

    def _on_navigated(self, frame: Frame) -> None:
        if frame.parent_frame is None:
            self._typed = []  # Those fields are gone.

    def _on_request(self, request: Request) -> None:
        if request.resource_type in _ANSWERS and len(self._asked) < 200:
            self._asked.add(request)

    def _on_request_over(self, request: Request) -> None:
        self._asked.discard(request)
        self._answered.set()

    async def _calm(self, limit: float = _CHANGING_S) -> bool:
        """Wait while the page changes or an answer it asked for since the action is under way, at
        most `limit` seconds. False: it was still going on. The page can only make this longer."""
        page, end = self._current_page(), monotonic() + limit
        while (left := end - monotonic()) > 0:
            try:
                async with asyncio.timeout(left + 0.5):  # A page that hangs answers nothing.
                    options = {"quiet": _QUIET_MS, "limit": left * 1000}
                    quiet = await page.evaluate(_QUIET, options)
            except TimeoutError:
                return False
            except Error:  # The document is being replaced: wait for the new one.
                if page.is_closed() or (left := end - monotonic()) <= 0:
                    return False
                try:
                    await page.wait_for_load_state("domcontentloaded", timeout=left * 1000)
                except Error:
                    return False
                continue
            if not self._asked:
                return bool(quiet)
            self._answered.clear()
            with suppress(TimeoutError):
                await asyncio.wait_for(self._answered.wait(), max(0.0, end - monotonic()))
        return False

    def _acts(self) -> None:
        """Only what the page asks for from now on belongs to this action."""
        self._asked.clear()

    async def _after(self) -> PageView:
        if not await self._calm():
            self._notice = self._notice or STILL_LOADING
        return await self.get_page_state()

    async def doubts(self) -> list[str]:
        """What on the page speaks against "done": `loading`, `invalid` or `missing`."""
        if self._page is None or self._page.is_closed():
            return []
        found = ["loading"] if self._asked else []
        try:
            async with asyncio.timeout(1):
                found += await self._page.evaluate(_DOUBT, self._typed)
        except (Error, TimeoutError):
            return found
        return list(dict.fromkeys(found))

    def _on_download(self, download: Download) -> None:
        if self._expecting_download:
            return

        async def stop() -> None:
            with suppress(Error):
                await download.cancel()

        self._notice = _DOWNLOAD_BLOCKED
        self._track(stop())

    def _on_new_page(self, page: Page) -> None:
        """Keep a tab the page opened, up to a limit. It is listed, never switched to by itself."""
        if self._allow_new_page:
            return  # Our own page; the caller places it.
        self._tabs = [tab for tab in self._tabs if not tab.is_closed()]
        if len(self._tabs) >= _MAX_TABS:
            self._close_secondary_page(page)
            return
        self._prepare_page(page)
        self._tabs.append(page)

    def _close_secondary_page(self, page: Page) -> None:
        if self._allow_new_page:
            return  # The bounded network-failure reset is creating the new primary page.

        async def close() -> None:
            with suppress(Error):
                await page.close(run_before_unload=False)

        self._track(close())

    def _track(self, work: Coroutine[None, None, None]) -> None:
        task = asyncio.create_task(work)
        self._popup_tasks.add(task)
        task.add_done_callback(self._popup_tasks.discard)

    async def begin_lesson(self) -> Any:
        from zoro.memory.teach import Demonstration

        return await Demonstration.start(self._current_page())

    def _current_page(self) -> Page:
        if self._page is None:
            if self._browser is not None or self._context is not None:
                raise ToolError(
                    "page_unavailable", "Browser stabilization failed; reopen the session"
                )
            raise ToolError("browser_closed", "Open the browser context before using it")
        return self._page

    async def navigate(self, url: str) -> PageView:
        """Navigate once. Network failure stays failed after bounded internal stabilization.

        Normally the error document has committed; if it does not, retire the page. A failed
        reset leaves the backend unavailable. A navigation timeout can still commit later.
        """
        validate_url(url)
        if self._trust is not None:
            await self._trust.check(url)  # Reject the initial destination before goto().
        await self.representation.invalidate()
        page = self._current_page()
        self._acts()
        blocked_before = self._blocked_count()
        failed_before = self._gate.failed_count if self._gate is not None else 0
        error_page = asyncio.Event()

        def on_navigated(frame: Frame) -> None:
            if frame == page.main_frame and frame.url.startswith(_ERROR_DOCUMENT):
                error_page.set()

        # Registered before goto(), so a commit that lands before the exception is handled
        # is still seen.
        page.on("framenavigated", on_navigated)
        try:
            response = await page.goto(url, wait_until="domcontentloaded")
        except PlaywrightTimeout as exc:
            # The gate answers refusals and connection failures quickly. A timeout
            # with concurrent background gate activity is still a timeout for this
            # navigation; background subresources are refused independently.
            seconds = self.navigation_timeout_ms / 1000
            raise ToolError(
                "navigation_timeout", f"Page did not load within {seconds:g} s"
            ) from exc
        except Error as exc:
            self._raise_if_blocked(blocked_before)
            if self._gate is not None and self._gate.failed_count > failed_before:
                await self._settle(error_page)
                raise ToolError(
                    "navigation_failed", "Navigation failed (connection failed)"
                ) from exc
            # Chromium's network error name is safe and actionable; full text can echo page data.
            match = _NET_ERROR.search(exc.message)
            if match:
                reason = match.group()
            elif _INTERRUPTED in exc.message:
                reason = _INTERRUPTED
            else:
                reason = "browser error"
            if match and reason != "net::ERR_ABORTED":
                if not await self._settle(error_page):
                    reason += "; stabilization failed; reopen the session"
            raise ToolError("navigation_failed", f"Navigation failed ({reason})") from exc
        finally:
            page.remove_listener("framenavigated", on_navigated)
        # Gate counters are session-wide, so a concurrent background refusal
        # cannot identify this navigation's response. The gate marks its own
        # response with a per-session token; ordinary site 403/503 responses
        # remain HTTP errors even when a background request was refused.
        if self._gate is not None and response is not None:
            marker = response.headers.get("x-zoro-gate-response")
            if marker == f"blocked/{self._gate.response_marker}" and response.status == 403:
                raise ToolError(
                    "network_trust_blocked",
                    "Destination rejected by browser network trust policy",
                )
            if marker == f"failed/{self._gate.response_marker}" and response.status == 503:
                raise ToolError("navigation_failed", "Navigation failed (connection failed)")
        if response and response.status >= 400:
            raise ToolError("http_error", f"Navigation returned HTTP {response.status}")
        view = await self.get_page_state()
        if self._asked and isinstance(view, PageState) and len(view.text) < _THIN_TEXT:
            return await self._after()  # An app that fills its page only now.
        if urlsplit(url).fragment and isinstance(view, PageState) and view.text_truncated:
            return await self._at_section(page) or view
        return view

    async def _at_section(self, page: Page) -> PageView | None:
        """D186: the address names a place on a long page, and the browser has gone there. The
        model gets the text of that place, not only the first lines of the page."""
        representation = self.representation
        if not isinstance(representation, DomSnapshot):
            return None
        with self._reading():
            there = await page.evaluate(
                "() => document.querySelector(':target') !== null && scrollY > 2"
            )
        if not there:
            return None
        view = await self._from_here(page, representation)
        return view.model_copy(update={"text": view.text[:_TOP_OF_SECTION]})

    def _blocked_count(self) -> int:
        return self._gate.blocked_count if self._gate is not None else 0

    def _raise_if_blocked(self, before: int) -> None:
        if self._blocked_count() > before:
            raise ToolError(
                "network_trust_blocked", "Destination rejected by browser network trust policy"
            )

    async def _settle(self, error_page: asyncio.Event) -> bool:
        """Wait for the error document of a network-level navigation failure to commit.

        A navigation started before that commit can be interrupted although its request was
        sent. Wait for the lifecycle signal; on timeout replace only the page, in the same
        context. No external navigation is repeated, including if internal reset fails.
        `ERR_ABORTED` (for example HTTP 204) and downloads commit no document.
        """
        try:
            async with asyncio.timeout(_ERROR_DOCUMENT_WAIT_S):
                await error_page.wait()
            return True
        except TimeoutError:
            page = self._current_page()
            self._page = None  # Never reuse a page with an unresolved commit.
            try:
                async with asyncio.timeout(_PAGE_RESET_S):
                    await page.close(run_before_unload=False)
                    self._allow_new_page = True
                    try:
                        fresh = await page.context.new_page()
                    finally:
                        self._allow_new_page = False
                    self._prepare_page(fresh)
                    self._tabs = [fresh if tab is page else tab for tab in self._tabs]
                    self._page = fresh
                return True
            except (Error, TimeoutError):
                return False  # Keep the original navigation failure and expose unavailability.

    @contextmanager
    def _reading(self) -> Iterator[None]:
        try:
            yield
        except Error as exc:
            raise ToolError(
                "page_unavailable",
                "Could not read the page (it may be navigating or closed); request page state",
            ) from exc

    async def extract_text(self) -> str:
        """The last reading is kept a moment: reading on or searching it costs nothing more."""
        page = self._current_page()
        key = (id(page), page.url, self._snapshot)
        if self._kept_text is not None and self._kept_text[0] == key:
            _, until, text = self._kept_text
            if monotonic() < until:
                return text
        with self._reading():
            text = await visible_text(page, MAX_PAGE_TEXT_CHARS)
        self._kept_text = (key, monotonic() + _KEPT_S, text)
        return text

    async def get_page_state(self) -> PageView:
        page = self._current_page()
        self._snapshot += 1
        with self._reading():
            view = await self.representation.capture(page, self._snapshot)
        if isinstance(view, PageState):
            notice, self._notice = self._notice, None
            view = view.model_copy(update={"tabs": await self._tab_list(), "notice": notice})
        return view

    async def _tab_list(self) -> list[str]:
        """One line per tab, only when there is more than one."""
        self._tabs = [tab for tab in self._tabs if not tab.is_closed()]
        if len(self._tabs) < 2:
            return []
        lines = []
        for number, tab in enumerate(self._tabs, 1):
            try:
                async with asyncio.timeout(0.5):  # A busy background tab must not hold this one.
                    title = await tab.title()
            except (Error, TimeoutError):
                title = "(loading)"
            mark = " (current)" if tab is self._page else ""
            lines.append(f"{number}{mark} {title[:80]} {tab.url[:120]}")
        return lines

    async def tab(
        self, action: Literal["switch", "open", "close"], number: int | None = None, url: str = ""
    ) -> PageView:
        """Switch to, open or close a tab. Element IDs of the tab left behind are forgotten."""
        current = self._current_page()
        self._tabs = [tab for tab in self._tabs if not tab.is_closed()]
        if action == "open":
            validate_url(url)
            if len(self._tabs) >= _MAX_TABS:
                raise ToolError("tab_limit", f"At most {_MAX_TABS} tabs; close one first")
            self._allow_new_page = True
            try:
                with self._acting():
                    page = await current.context.new_page()
            finally:
                self._allow_new_page = False
            self._prepare_page(page)
            self._tabs.append(page)
            await self.representation.invalidate()
            self._page = page
            return await self.navigate(url)
        if number is None or not 1 <= number <= len(self._tabs):
            raise ToolError("unknown_tab", f"Choose a tab from 1 to {len(self._tabs)}")
        chosen = self._tabs[number - 1]
        if action == "close":
            if len(self._tabs) == 1:
                raise ToolError("unknown_tab", "The last tab stays open")
            self._tabs.remove(chosen)
            with self._acting():
                await chosen.close(run_before_unload=False)
            chosen = current if chosen is not current else self._tabs[max(0, number - 2)]
        if chosen is not current:
            await self.representation.invalidate()
            self._page = chosen
            with suppress(Error):
                await chosen.bring_to_front()
        return await self.get_page_state()

    async def read_aside(self, url: str, script: str, options: Any) -> tuple[str, str, Any]:
        """Load one page in a helper tab, read it with trusted `script`, and close the tab. The
        person's tab and its element IDs stay as they are; the same gate and limits apply."""
        validate_url(url)
        if self._trust is not None:
            await self._trust.check(url)
        context = self._current_page().context
        self._allow_new_page = True
        try:
            with self._acting():
                page = await context.new_page()
        finally:
            self._allow_new_page = False
        self._prepare_page(page)
        try:
            blocked_before = self._blocked_count()
            response = await page.goto(url, wait_until="domcontentloaded", timeout=15_000)
            if response is not None and response.status >= 400:
                self._raise_if_blocked(blocked_before)
                raise ToolError("http_error", f"The page answered HTTP {response.status}")
            with suppress(PlaywrightTimeout):  # Pages that fill themselves in; never required.
                await page.wait_for_load_state("networkidle", timeout=1500)
            return page.url, await page.title(), await page.evaluate(script, options)
        except PlaywrightTimeout as exc:
            raise ToolError("navigation_timeout", "The page did not load in time") from exc
        except Error as exc:
            reason = _NET_ERROR.search(exc.message)
            raise ToolError(
                "navigation_failed",
                f"The page could not be read ({reason.group() if reason else 'browser error'})",
            ) from exc
        finally:
            with suppress(Error):
                await page.close(run_before_unload=False)

    async def scroll(self, direction: Literal["down", "up", "top", "bottom"]) -> ScrolledPageState:
        """Move the page, then read it from there. Changes nothing on the site by itself."""
        page = self._current_page()
        options = {"direction": direction, "limit": 3000}
        self._acts()
        with self._reading():
            await page.evaluate(_SCROLL, options)
        await self._calm()  # A page that loads more on scroll does so now.
        if not isinstance(self.representation, DomSnapshot):
            raise ToolError("page_unavailable", "Scrolling needs the DOM page view")
        return await self._from_here(page, self.representation)

    async def _from_here(self, page: Page, representation: DomSnapshot) -> ScrolledPageState:
        """The page as before, and the text and elements of the part that is in view first."""
        representation.from_view = True
        view = await self.get_page_state()
        with self._reading():
            seen = await page.evaluate(_SCROLL, {"direction": None, "limit": 3000})
        return ScrolledPageState(
            **view.model_dump(),
            view_text=seen["text"],
            more_above=seen["above"],
            more_below=seen["below"],
        )

    async def download(self, element_id: str) -> DownloadResult:
        """Click one element that starts a download and save that file. Never opened, never
        replacing a file, bounded in size; the site's file name is only a hint."""
        target = await self._target(element_id)
        await self._refuse_purchase(target)
        page = self._current_page()
        blocked_before = self._blocked_count()
        self._expecting_download = True
        try:
            with self._acting():
                try:
                    async with page.expect_download(timeout=_DOWNLOAD_START_S * 1000) as waiting:
                        await target.click()
                    download = await waiting.value
                except PlaywrightTimeout as exc:
                    self._raise_if_blocked(blocked_before)
                    raise ToolError(
                        "no_download", "Nothing was downloaded; look at the page again"
                    ) from exc
            return await self._save(download)
        finally:
            self._expecting_download = False

    async def _save(self, download: Download) -> DownloadResult:
        try:
            async with asyncio.timeout(_DOWNLOAD_S):
                source = await download.path()
        except TimeoutError as exc:
            with suppress(Error):
                await download.cancel()
            raise ToolError(
                "download_failed", "The download took too long and was stopped"
            ) from exc
        except Error as exc:
            raise ToolError("download_failed", "The download did not finish") from exc
        try:
            return await asyncio.to_thread(self._keep, source, download.suggested_filename)
        finally:
            with suppress(Error):
                await download.delete()

    def _keep(self, source: Path, suggested: str) -> DownloadResult:
        size = source.stat().st_size
        self.downloads_dir.mkdir(parents=True, exist_ok=True)
        if size > _MAX_DOWNLOAD_BYTES or (
            shutil.disk_usage(self.downloads_dir).free - size < _MIN_FREE_BYTES
        ):
            raise ToolError("download_failed", "The file is too large or the disk is nearly full")
        stem, dot, suffix = _safe_name(suggested).rpartition(".")
        if not stem:
            stem, dot, suffix = suffix, "", ""
        for number in range(1, 1000):
            extra = "" if number == 1 else f" ({number})"
            path = self.downloads_dir / f"{stem}{extra}{dot}{suffix}"
            try:
                with path.open("xb") as out, source.open("rb") as data:
                    digest = hashlib.sha256()
                    while chunk := data.read(1 << 20):
                        digest.update(chunk)
                        out.write(chunk)
            except FileExistsError:
                continue
            path.chmod(0o600)  # Private and never executable.
            return DownloadResult(path=str(path), bytes=size, sha256=digest.hexdigest())
        raise ToolError("download_failed", "Too many files with this name")

    async def upload(self, element_id: str, name: str, data: bytes) -> PageView:
        """Give one file to one file field (or to the button that opens the file chooser)."""
        target = await self._target(element_id)
        files = [FilePayload(name=name, mimeType="application/octet-stream", buffer=data)]
        blocked_before = self._blocked_count()
        with self._acting():
            if await target.evaluate("el => el.tagName === 'INPUT' && el.type === 'file'"):
                await target.set_input_files(files)
            else:
                async with self._current_page().expect_file_chooser(timeout=5000) as waiting:
                    await target.click()
                await (await waiting.value).set_files(files)
        self._raise_if_blocked(blocked_before)
        return await self._after()

    async def _refuse_purchase(self, target: ElementHandle) -> None:
        with self._reading():
            name = await target.evaluate(
                "el => (el.getAttribute('aria-label') || el.innerText || el.value || '')"
                ".slice(0, 200)"
            )
        if is_purchase(str(name)):
            raise ToolError(
                "purchase_refused",
                "Zoro never pays or orders. Ask the person to press this button themselves",
            )

    async def invalidate_snapshot(self) -> None:
        """Forget every element ID without a capture (after take over, D21).

        The counter moves on, so the next capture gets new IDs, and the representation drops
        its handles, so every ID seen before fails with `stale_element`."""
        self._snapshot += 1
        await self.representation.invalidate()

    async def _target(self, element_id: str) -> ElementHandle:
        page = self._current_page()
        with self._reading():
            handle = await self.representation.resolve(page, element_id)
        try:
            attached = await handle.evaluate("el => el.isConnected")
        except Error as exc:
            raise ToolError("stale_element", "Element is stale; request page state again") from exc
        if not attached:
            raise ToolError("stale_element", "Element is stale; request page state again")
        return handle

    @contextmanager
    def _acting(self) -> Iterator[None]:
        try:
            yield
        except PlaywrightTimeout as exc:
            seconds = self.action_timeout_ms / 1000
            raise ToolError(
                "action_timeout",
                f"Element was not actionable within {seconds:g} s (it may be covered, hidden, "
                "disabled or moving); request page state",
            ) from exc
        except Error as exc:
            raise ToolError(
                "action_failed", "Browser could not perform the action; request page state"
            ) from exc

    async def click(self, element_id: str) -> PageView:
        target = await self._target(element_id)
        await self._refuse_purchase(target)
        blocked_before = self._blocked_count()
        self._acts()
        with self._acting():
            await target.click()
        self._raise_if_blocked(blocked_before)
        return await self._after()

    async def type(self, element_id: str, text: str) -> PageView:
        target = await self._target(element_id)
        with self._reading():
            secret = await target.evaluate(SECRET_FIELD)
        if secret:
            self.person_used = True  # They will sign in themselves (D170).
            raise ToolError(
                "secret_field",
                "Zoro never types passwords, one-time codes or card numbers. "
                "Ask the person to fill this in themselves",
            )
        blocked_before = self._blocked_count()
        self._acts()
        with self._reading():  # Before typing: what is typed may lead to another page.
            bound = (await target.evaluate_handle("el => el")).as_element()
        assert bound is not None
        with self._acting():
            await target.fill(text)
        self._raise_if_blocked(blocked_before)
        await self._calm()
        with suppress(Error):  # Read back what the field holds now; its text stays in the page.
            held = await bound.evaluate(
                """(el, typed) => { const plain = t => (t || '').replace(/\\s+/g, ' ').trim();
                const now = plain(el.value ?? el.innerText);
                return now === plain(typed) ? 'same' : now === '' ? 'empty' : 'other'; }""",
                text,
            )
            self._notice = _HELD.get(held) or self._notice
            if await bound.owner_frame() == self._current_page().main_frame:
                self._typed = [*self._typed[-9:], bound]
        return await self.get_page_state()

    async def select(self, element_id: str, label: str) -> PageView:
        target = await self._target(element_id)
        with self._reading():
            matches = await target.evaluate(
                "(el, label) => el.tagName === 'SELECT' "
                "? Array.from(el.options).filter(o => o.label === label && !o.disabled).length "
                ": 0",
                label,
            )
        if matches != 1:
            raise ToolError("invalid_option", "Select exactly one enabled option by its label")
        # Capture invalidates the representation's handles. Retain this exact node,
        # without resolving it again, for the action and final verification. A handle
        # still in flight when cancellation arrives is not chased: navigation or backend
        # close releases it, as for capture's own handles.
        with self._reading():
            bound = await target.evaluate_handle("el => el")
        try:
            retained = bound.as_element()
            assert retained is not None  # The retained object is the original SELECT.
            blocked_before = self._blocked_count()
            self._acts()
            with self._acting():
                await retained.select_option(label=label)
            self._raise_if_blocked(blocked_before)
            await self._calm()
            view = await self.get_page_state()
            with self._acting():
                selected = await retained.evaluate(
                    "(el, label) => el.isConnected && el.selectedOptions.length === 1 "
                    "&& el.selectedOptions[0].label === label",
                    label,
                )
            if not selected:
                raise ToolError(
                    "action_failed", "Selected option or target changed; request page state"
                )
            # No await between verification and construction. This confirms that instant;
            # the page can still change later, including during handle cleanup.
            if isinstance(view, AriaPageState):
                return SelectedAriaPageState(**view.model_dump(), selected=label)
            return SelectedPageState(**view.model_dump(), selected=label)
        finally:
            with suppress(Error):
                await bound.dispose()

    async def wait_for_text(self, text: str, *, gone: bool, timeout_s: float) -> PageView:
        """Wait until `text` is in (or, with `gone`, absent from) the page's main text, then
        capture a fresh view. Case- and whitespace-insensitive. Only reads the page: it clicks,
        types and navigates nothing, so a timeout or cancellation has no external effect."""
        page = self._current_page()
        wanted = _fold(text)
        try:
            async with asyncio.timeout(timeout_s):
                while True:
                    try:
                        present = wanted in _fold((await visible_text(page))[:6000])
                    except Error as exc:
                        if page.is_closed() or not any(
                            message in exc.message
                            for message in (
                                "Execution context was destroyed",
                                "Cannot find context with specified id",
                            )
                        ):
                            raise ToolError("page_unavailable", "Could not read the page") from exc
                        present = None  # A document is being replaced; check the next one.
                    if present is not None and present != gone:
                        return await self.get_page_state()
                    await asyncio.sleep(_WAIT_POLL_S)
        except TimeoutError as exc:
            raise ToolError(
                "wait_timeout",
                f"Text did not {'disappear' if gone else 'appear'} within {timeout_s:g} s; "
                "request page state to see the page",
            ) from exc

    async def look(self) -> tuple[Picture, int, int]:
        """D142: the viewport as a small JPEG in memory, with secret fields painted over."""
        page = self._current_page()
        for frame in page.frames[:MAX_LOOK_FRAMES]:
            await frame.evaluate(_MARK_SECRETS, _SECRET_MARK)
        size = page.viewport_size or {"width": 1280, "height": 720}
        masks = [frame.locator(f"[{_SECRET_MARK}]") for frame in page.frames[:MAX_LOOK_FRAMES]]
        data = await page.screenshot(
            type="jpeg", quality=70, scale="css", mask=masks, mask_color="#000000", timeout=10_000
        )
        return Picture(data=data, media_type="image/jpeg"), size["width"], size["height"]

    async def screenshot(self) -> str:
        self.artifact_dir.mkdir(parents=True, exist_ok=True)
        path = self.artifact_dir / f"screenshot-{uuid4().hex}.png"
        await self._current_page().screenshot(path=str(path))
        return str(path.resolve())
