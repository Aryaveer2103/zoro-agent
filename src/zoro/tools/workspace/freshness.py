"""D223: which files the model has read, and whether they still are what it saw.

A model does not look again by itself. Trusted code compares the versions, so an answer or an action
never rests on a file that another program changed meanwhile."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from zoro.tools.base import ToolError

Version = Callable[[], Awaitable[str]]
_KEEP = 32
_ENOUGH = 2  # A file that changes all the time (a log) is asked for again only this often.


@dataclass
class _Seen:
    version: str
    now: Version
    told: bool = False
    again: int = 0  # How often it was read again because it had changed.


class ReadFiles:
    def __init__(self) -> None:
        self._seen: dict[str, _Seen] = {}

    def shown(self, path: str, version: str, now: Version) -> None:
        """The model sees this version of the file. `now` asks for the version on the disk."""
        old = self._seen.pop(path, None)
        again = old.again + old.told if old is not None else 0
        self._seen[path] = _Seen(version, now, again=again)
        while len(self._seen) > _KEEP:
            del self._seen[next(iter(self._seen))]

    def new_task(self) -> None:
        """What an earlier task read is not what this one relies on."""
        self._seen.clear()

    async def changed(self) -> list[str]:
        """The files that the model has to read again."""
        found = []
        for path, seen in list(self._seen.items()):
            if seen.again >= _ENOUGH or (version := await _version(seen)) == seen.version:
                continue
            if version is None and seen.told:  # Gone, and the model knows it: nothing to read.
                del self._seen[path]
                continue
            seen.told = True
            found.append(path)
        return found

    async def own_change(self) -> None:
        """Zoro itself has just written in the folder: the model knows about that."""
        for path, seen in list(self._seen.items()):
            version = await _version(seen)
            if version is None:
                del self._seen[path]
            else:
                seen.version = version


async def _version(seen: _Seen) -> str | None:
    """None when it cannot be read any more."""
    try:
        return await seen.now()
    except ToolError:
        return None
