"""D118: Zoro's browser backend for a knight, driving a browser that runs inside Phase 8 isolation.

Everything a page shows, and every action, is the unchanged `PlaywrightBackend` logic
(representation, element IDs, trust pre-check of each navigation, gate markers). Only the browser is
elsewhere: instead of launching one, this connects host Playwright over CDP to the knight's own
`IsolatedBrowserSession`, whose network ends at this backend's own `BrowserEgressGate`. There is no
host-browser path in this class: it never calls `launch`.
"""

import asyncio
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import Self

from playwright.async_api import Error, async_playwright

from zoro.isolation.browser import IsolatedBrowserSession, gate_address
from zoro.tools.browser.playwright_backend import PlaywrightBackend
from zoro.tools.browser.representations import DEFAULT_REPRESENTATION

CONNECT_TIMEOUT_MS = 30_000

OpenSession = Callable[[tuple[str, int]], IsolatedBrowserSession]


class IsolatedPlaywrightBackend(PlaywrightBackend):
    def __init__(
        self,
        *,
        open_session: OpenSession,
        artifact_dir: Path,
        trusted_destinations: tuple[str, ...] = (),
        representation: str = DEFAULT_REPRESENTATION,
        action_timeout_ms: float = 10_000,
        navigation_timeout_ms: float = 20_000,
    ):
        super().__init__(
            artifact_dir=artifact_dir,
            headless=True,
            action_timeout_ms=action_timeout_ms,
            navigation_timeout_ms=navigation_timeout_ms,
            trusted_destinations=trusted_destinations,
            representation=representation,
        )
        self.open_session = open_session
        self._session: IsolatedBrowserSession | None = None

    async def __aenter__(self) -> Self:
        try:
            gate = self._gate
            assert gate is not None  # Production trust always applies; no fixture proxy here.
            await gate.start()
            session = self.open_session(gate_address(gate.proxy_url))
            await session.__aenter__()
            self._session = session
            self._playwright = await async_playwright().start()
            self._browser = await self._playwright.chromium.connect_over_cdp(
                session.cdp_url, timeout=CONNECT_TIMEOUT_MS
            )
            context = await self._browser.new_context(accept_downloads=False)
            self._context = context
            self._page = await context.new_page()
            self._tabs = [self._page]
            self._prepare_page(self._page)
            context.on("page", self._on_new_page)
            return self
        except BaseException:
            await self.aclose()
            raise

    async def aclose(self) -> None:
        """Disconnect Playwright, stop the isolated unit (closing its egress channels), then
        close this knight's trust gate, which waits for those channels to end."""
        try:
            if self._popup_tasks:
                await asyncio.gather(*self._popup_tasks, return_exceptions=True)
            if self._browser is not None:
                with suppress(Error):
                    await self._browser.close()
        finally:
            try:
                if self._playwright is not None:
                    await self._playwright.stop()
            finally:
                try:
                    session, self._session = self._session, None
                    if session is not None:
                        await session.aclose()  # The unit and every descendant are stopped.
                finally:
                    if self._gate is not None:
                        await self._gate.close()
                    self._page = None
                    self._browser = None
                    self._playwright = None
