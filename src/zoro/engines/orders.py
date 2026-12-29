"""What an agent program left in its own settings folder (D174, D181).

Something new there could give orders to the person's own later sessions, so the program stays
switched off in Zoro until the person has removed it or said that it is theirs. Only names are
kept, and nothing in that folder is ever opened."""

import json
import os
import re
from pathlib import Path

from zoro.platform import local_data
from zoro.product import DATA_FOLDER


def record_path() -> Path | None:
    base = local_data()
    return Path(base) / DATA_FOLDER / "engines-left.json" if base else None


def _load() -> dict[str, list[str]]:
    path = record_path()
    try:
        told = json.loads(path.read_text(encoding="utf-8")) if path is not None else {}
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        return {"": ["?"]}  # Unreadable: nothing may be assumed about any folder.
    return told if isinstance(told, dict) else {"": ["?"]}


def left(folder: Path, own: re.Pattern[str] | None = None) -> tuple[str, ...]:
    """The names that are still there. `own`: names that turned out to be the program's locks."""
    known = _load()
    if "" in known:
        return ("something that Zoro could not read about",)
    names = [str(n) for n in known.get(str(folder), [])]
    if own is not None:
        names = [n for n in names if not own.fullmatch(n)]
    return tuple(n for n in names if os.path.lexists(folder / n))


def remember(folder: Path, names: list[str]) -> None:
    known = _load()
    known.pop("", None)
    known[str(folder)] = sorted({*known.get(str(folder), []), *names})[:100]
    _save(known)


def allow(folder: Path) -> None:
    """The person says that these are theirs."""
    known = _load()
    known.pop("", None)
    known.pop(str(folder), None)
    _save(known)


def _save(known: dict[str, list[str]]) -> None:
    path = record_path()
    if path is None:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    fresh = path.with_suffix(".new")
    fresh.write_text(json.dumps(known), encoding="utf-8")
    fresh.replace(path)
