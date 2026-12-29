"""The window's browser: it starts when a task first needs it, not when Zoro starts.

Without this, opening Zoro also opened an empty browser window and kept it in memory. The same class
opens a new one when the person closed the window. Every rule lives in PlaywrightBackend."""

import asyncio
from collections.abc import Callable
from pathlib import Path
from types import TracebackType
from typing import Any, Self

from playwright.async_api import Error

from zoro.tools.base import ToolError
from zoro.tools.browser.playwright_backend import PlaywrightBackend

_TOOLS = frozenset(
    "begin_lesson navigate get_page_state "
    "click type select wait_for_text extract_text screenshot look scroll "
    "tab download upload read_aside".split()
)


class OnDemandBrowser:
    def __init__(
        self,
        *,
        artifact_dir: Path,
        backend: Callable[..., Any] = PlaywrightBackend,
        **options: Any,
    ) -> None:
        self._artifact_dir = artifact_dir
        self._backend, self._options = backend, options
        self._now: Any = None
        self._starting = asyncio.Lock()
        self._next_snapshot = 0
        self._unused = False

    @property
    def started(self) -> bool:
        return self._now is not None

    @property
    def artifact_dir(self) -> Path:
        return self._artifact_dir

    @artifact_dir.setter
    def artifact_dir(self, folder: Path) -> None:
        self._artifact_dir = folder
        if self._now is not None:
            self._now.artifact_dir = folder

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self._close()

    def __getattr__(self, name: str) -> Any:
        if name not in _TOOLS:
            raise AttributeError(name)

        async def call(*args: Any, **kwargs: Any) -> Any:
            self._unused = False
            return await getattr(await self._running(), name)(*args, **kwargs)

        return call

    async def warm(self) -> None:
        """Start it, empty, before a task needs it (D197)."""
        if self._now is None:
            self._unused = True
            await self._running()

    async def rest(self) -> None:
        """Close it again if it was started early and nobody needed it."""
        async with self._starting:
            if self._unused:
                self._unused = False
                await self._close()

    async def doubts(self) -> list[str]:
        return [] if self._now is None else list(await self._now.doubts())

    async def invalidate_snapshot(self) -> None:
        if self._now is not None:
            await self._now.invalidate_snapshot()

    async def _running(self) -> Any:
        async with self._starting:
            if self._now is not None and not self._now.usable:
                # Element IDs go on counting, so an ID from the closed window never fits a new page.
                self._next_snapshot = self._now.snapshot + 1
                await self._close()
            if self._now is None:
                fresh = self._backend(
                    artifact_dir=self._artifact_dir,
                    first_snapshot=self._next_snapshot,
                    **self._options,
                )
                try:
                    self._now = await fresh.__aenter__()
                except Error as exc:
                    if "Executable doesn't exist" not in str(exc):
                        raise ToolError(
                            "browser_failed", "The browser could not start; try again"
                        ) from exc
                    raise ToolError(
                        "browser_missing",
                        "The browser is not installed. Run `zoro update`, or in a source folder "
                        "`uv run playwright install chromium`",
                    ) from exc
            return self._now

    async def _close(self) -> None:
        now, self._now = self._now, None
        if now is not None:
            await now.__aexit__(None, None, None)
