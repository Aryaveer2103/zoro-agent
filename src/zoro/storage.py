"""10.1 disk envelopes. Call from a worker, never from the asyncio loop.

Missing envelope = committed legacy format 0; current envelope = 1. The payload
and any native version marker stay intact. Upgrades are explicit, never a retry
or restoration of authority. Backups are private data and need the same care.
"""

import json
import os
import stat
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from uuid import uuid4

FORMAT = "_format_version"
VERSION = 1
MAX_BYTES = 64 * 1024 * 1024


class FormatRefused(ValueError):
    """Fixed plain text, safe to display without exposing stored values."""


def check(data: Mapping[str, Any], *, native: str | None = "version") -> None:
    for field in (FORMAT, native):
        if field is None or field not in data:
            continue
        value = data[field]
        if type(value) is not int or value < 0:
            raise FormatRefused("The stored format marker is invalid; the file was left untouched")
        if value > VERSION:
            raise FormatRefused(
                "This file needs a newer Zoro; this version will not open or change it"
            )
        if value != VERSION:
            raise FormatRefused("The stored format is unknown; the file was left untouched")


def plain_file(path: Path) -> None:
    for entry in (path, *path.parents):
        if entry.is_symlink() or entry.is_junction():
            raise FormatRefused("A store path is a link; the file was left untouched")
    if path.exists() and not stat.S_ISREG(path.stat().st_mode):
        raise FormatRefused("A store must be an ordinary file; it was left untouched")


def read_bytes(path: Path, limit: int = MAX_BYTES) -> bytes:
    plain_file(path)
    with path.open("rb") as source:
        raw = source.read(limit + 1)
    if len(raw) > limit:
        raise FormatRefused("The store is too large to read safely; it was left untouched")
    return raw


def decode(raw: bytes, *, native: str | None = "version") -> dict[str, Any]:
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise FormatRefused("The store is not a JSON object; it was left untouched")
    check(data, native=native)
    return data


def read_document(
    path: Path, limit: int = MAX_BYTES, *, native: str | None = "version"
) -> dict[str, Any]:
    data = decode(read_bytes(path, limit), native=native)
    return {k: v for k, v in data.items() if k != FORMAT}


def backup_path(path: Path) -> Path:
    plain_file(path)
    directory = path.parent / ".upgrade-backups"
    if directory.is_symlink() or directory.is_junction():
        raise FormatRefused("The backup folder is a link; the file was left untouched")
    directory.mkdir(exist_ok=True)
    return directory / f"{path.name}.{uuid4().hex}.bak"


def backup(path: Path) -> Path:
    """Unique, byte-exact, flushed backup. Failure precedes any source change."""
    target = backup_path(path)
    try:
        with path.open("rb") as source, target.open("xb") as dest:
            for chunk in iter(lambda: source.read(1 << 20), b""):
                dest.write(chunk)
            dest.flush()
            os.fsync(dest.fileno())
    except BaseException:
        target.unlink(missing_ok=True)
        raise
    return target


def replace_bytes(path: Path, data: bytes) -> None:
    plain_file(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(handle, "wb") as dest:
            dest.write(data)
            dest.flush()
            os.fsync(dest.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def encoded(data: Mapping[str, Any], *, native: str | None = "version") -> bytes:
    check(data, native=native)
    return (json.dumps({**data, FORMAT: VERSION}, indent=2, ensure_ascii=True) + "\n").encode()


def before_write(
    path: Path, *, lines: bool = False, limit: int = MAX_BYTES, native: str | None = "version"
) -> None:
    if not path.exists():
        return
    raw = read_bytes(path, limit)
    rows, tail = records(raw) if lines else ([decode(raw, native=native)], b"")
    if tail or (rows and not any(FORMAT in row for row in rows)):
        backup(path)


def write_document(path: Path, data: Mapping[str, Any], *, native: str | None = "version") -> None:
    content = encoded(data, native=native)
    before_write(path, native=native)
    replace_bytes(path, content)


def records(raw: bytes) -> tuple[list[dict[str, Any]], bytes]:
    lines = raw.split(b"\n")
    rows = []
    for line in lines[:-1]:
        row = decode(line)
        check(row, native="v")
        rows.append(row)
    return rows, lines[-1]  # Torn suffix is retained by upgrades, never silently discarded.


def record(data: Mapping[str, Any]) -> dict[str, Any]:
    check(data, native="v")
    return {**data, FORMAT: VERSION}


def read_state(path: Path) -> dict[str, Any]:
    marker = path.with_name(path.name + ".format.json")
    if marker.exists():
        read_document(marker, 1024)
    return read_document(path)


def write_state(path: Path, data: bytes) -> None:
    marker = path.with_name(path.name + ".format.json")
    if marker.exists():
        read_document(marker, 1024)
    elif path.exists():
        backup(path)
    write_document(marker, {"kind": "state"})
    replace_bytes(path, data)
