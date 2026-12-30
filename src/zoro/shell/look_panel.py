"""The look of the window as the core sees it (D230): files are read and written off the loop, and
the system's own dialog is the person's choice for every one of them."""

import asyncio
import dataclasses
from collections.abc import Callable
from pathlib import Path
from typing import Any

from zoro.persona.settings import Companion
from zoro.shell import looks

PICTURES = ("Pictures and clips (*.png;*.jpg;*.jpeg;*.webp;*.gif;*.mp4;*.webm)",)
LOOK_FILES = ("Zoro look (*.json)",)


class LookPanel:
    def __init__(self, core: Any, folder: Path | None) -> None:
        self._core = core
        self._folder = folder
        self.saver: Callable[..., bool] | None = None
        self.opener: Callable[..., bool] | None = None
        self._desktop = looks.desktop_folder()
        self._colours = looks.desktop_colours(self._desktop)
        self._stamp = self._read_stamp()
        self._key: tuple[Any, ...] | None = None
        self._computed: dict[str, Any] | None = None

    def view(self, companion: Companion) -> dict[str, Any]:
        key = (companion.palette, companion.own_base, companion.own_accent, self._colours)
        if key != self._key:
            self._key, self._computed = key, looks.colours(companion, self._colours)
        return {
            "background": self._stamp,
            "colours": self._computed,
            "desktop": None if self._colours is None else list(self._colours),
            "wallpaper": looks.wallpaper(self._desktop) is not None,
        }

    def _read_stamp(self) -> str:
        path = looks.current(self._folder) if self._folder else None
        return f"{path.stat().st_mtime_ns:x}{path.suffix}" if path else ""

    def refresh(self) -> None:
        """The desktop's colours again, when the window opens: its theme may have changed."""
        self._desktop = looks.desktop_folder()
        self._colours = looks.desktop_colours(self._desktop)

    def act(self, action: str) -> None:
        folder = self._folder
        if folder is None:
            return self._refuse("This shell keeps no look")
        if action == "no_picture":
            self._core._spawn(self._drop(folder))
        elif action == "wallpaper":
            found = looks.wallpaper(looks.desktop_folder())
            if found is None:
                return self._refuse("This desktop does not say which wallpaper it shows")
            self._core._spawn(self._take(found, folder))
        elif action == "picture":
            self._ask(self.opener, lambda chosen: self._take(chosen, folder), PICTURES)
        elif action == "open":
            self._ask(self.opener, self._read, LOOK_FILES)
        else:
            self._ask(self.saver, self._write, "zoro-look.json")

    def _refuse(self, words: str) -> None:
        self._core._refuse(words)

    def _ask(
        self, dialog: Callable[..., bool] | None, then: Callable[[Path], Any], how: Any
    ) -> None:
        loop = asyncio.get_running_loop()

        def chosen(path: str | None) -> None:
            if path and not loop.is_closed():
                loop.call_soon_threadsafe(lambda: self._core._spawn(then(Path(path))))

        if dialog is None or not dialog(chosen, how):
            self._refuse("The file dialog is unavailable")

    async def _take(self, source: Path, folder: Path) -> None:
        try:
            await asyncio.to_thread(looks.keep, source, folder)
        except (OSError, ValueError) as exc:
            words = str(exc) if isinstance(exc, ValueError) else "That file could not be read"
            return self._refuse(words)
        self._stamp = self._read_stamp()
        self._core.settings({"scene": "picture"})

    async def _drop(self, folder: Path) -> None:
        await asyncio.to_thread(looks.remove, folder)
        self._stamp = ""
        self._core.settings({"scene": "none"})

    async def _write(self, path: Path) -> None:
        try:
            await asyncio.to_thread(
                path.write_text, looks.share(self._core.companion), encoding="utf-8"
            )
        except OSError:
            self._refuse("The look could not be saved there")

    async def _read(self, path: Path) -> None:
        try:
            changes = await asyncio.to_thread(looks.read_shared, path)
            updated = dataclasses.replace(self._core.companion, **changes)
        except (OSError, TypeError, ValueError) as exc:
            words = str(exc)[:200] if isinstance(exc, ValueError) else "That is not a Zoro look"
            return self._refuse(words)
        self._core.settings({key: getattr(updated, key) for key in changes})

    async def part(self, at: int) -> dict[str, Any]:
        if self._folder is None:
            return {"kind": "", "size": 0, "data": ""}
        return await asyncio.to_thread(looks.part, self._folder, at)
