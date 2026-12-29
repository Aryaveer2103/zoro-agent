"""What the background service waits for: one small private file, shared with the window (D180).

Only the standard library: the service must stay small. The file holds times, a folder and the
person's own note. It holds no goal, no key and no permission."""

import contextlib
import json
import os
import re
import secrets
import tempfile
import time
from collections.abc import Iterator
from dataclasses import asdict, dataclass, replace
from pathlib import Path

MAX_WAITS = 40
MAX_NOTE = 120
_ID = re.compile(r"[0-9a-f]{16}")
KINDS = ("timer", "download")


@dataclass(frozen=True)
class Wait:
    id: str
    kind: str  # "timer" or "download"
    made: float  # Wall clock, so that a computer that slept still knows.
    at: float = 0.0  # A timer's end.
    note: str = ""
    folder: str = ""  # Where a download is watched.


@dataclass(frozen=True)
class State:
    waits: tuple[Wait, ...] = ()
    # When the next routine is due, as Zoro itself worked it out; the service only compares times.
    next_job: float | None = None
    # Folders of routines that start when something new appears in them.
    folders: tuple[str, ...] = ()


def folder(base: Path | None = None) -> Path:
    given = os.environ.get("ZORO_BACKGROUND_DIR")
    if given:
        return Path(given)
    if base is not None:
        return base / "background"
    data = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(data) / "Zoro" / "background"


def load(where: Path) -> State:
    """An unreadable or damaged file is an empty one: nothing is due, and it is left as it is."""
    try:
        raw = (where / "waiting.json").read_bytes()
        if len(raw) > 65536:
            return State()
        data = json.loads(raw)
        waits = tuple(w for w in (_wait(item) for item in data["waits"][:MAX_WAITS]) if w)
        job = data.get("next_job")
        folders = tuple(f for f in data.get("folders", [])[:20] if _folder(f))
        return State(waits, float(job) if job is not None else None, folders)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return State()


def _wait(item: dict[str, object]) -> Wait | None:
    wait = Wait(
        id=str(item["id"]),
        kind=str(item["kind"]),
        made=float(str(item["made"])),
        at=float(str(item.get("at", 0))),
        note=str(item.get("note", ""))[:MAX_NOTE],
        folder=str(item.get("folder", "")),
    )
    good = _ID.fullmatch(wait.id) and wait.kind in KINDS
    return wait if good and (wait.kind != "download" or _folder(wait.folder)) else None


def _folder(value: object) -> bool:
    return isinstance(value, str) and os.path.isabs(value) and "\0" not in value


def save(where: Path, state: State) -> None:
    where.mkdir(mode=0o700, parents=True, exist_ok=True)
    body = {
        "waits": [asdict(w) for w in state.waits],
        "next_job": state.next_job,
        "folders": list(state.folders),
    }
    handle, name = tempfile.mkstemp(dir=where, prefix=".waiting-")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as file:
            json.dump(body, file)
        os.replace(name, where / "waiting.json")
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(name)
        raise


@contextlib.contextmanager
def changing(where: Path) -> Iterator[None]:
    """One writer at a time: the window and the service both take things off the list."""
    where.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock = where / "lock"
    for _ in range(300):
        try:
            os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
            break
        except FileExistsError:
            with contextlib.suppress(OSError):
                if time.time() - lock.stat().st_mtime > 10:  # Left by a program that died.
                    lock.unlink()
            time.sleep(0.01)
    else:
        raise TimeoutError("The background list is busy")
    try:
        yield
    finally:
        with contextlib.suppress(OSError):
            lock.unlink()


def add(where: Path, kind: str, *, at: float = 0.0, note: str = "", watch: str = "") -> Wait:
    if kind not in KINDS or (kind == "download" and not _folder(watch)):
        raise ValueError("Unknown wait")
    wait = Wait(
        secrets.token_hex(8), kind, time.time(), at, " ".join(note.split())[:MAX_NOTE], watch
    )
    with changing(where):
        now = load(where)
        if len(now.waits) >= MAX_WAITS:
            raise ValueError(f"I am already waiting for {MAX_WAITS} things")
        save(where, replace(now, waits=(*now.waits, wait)))
    return wait


def remove(where: Path, wait_id: str | None = None) -> int:
    """Take one off, or all. Returns how many were there: only who took it off tells the person."""
    with changing(where):
        now = load(where)
        left = tuple(w for w in now.waits if wait_id is not None and w.id != wait_id)
        gone = len(now.waits) - len(left)
        if gone:
            save(where, replace(now, waits=left))
    return gone


def plan(where: Path, next_job: float | None, folders: tuple[str, ...]) -> None:
    with changing(where):
        now = load(where)
        if (now.next_job, now.folders) != (next_job, folders):
            save(where, replace(now, next_job=next_job, folders=folders))
