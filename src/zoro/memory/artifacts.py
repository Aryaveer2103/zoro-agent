"""Zoro's own per-run folders (`<artifact root>/<task id>/state.json` and screenshots).

They sit outside the memory store but hold the same kind of text (a goal, page text), so a wipe
has to cover them, including folders whose database rows were pruned or deleted long ago.

Authority is the trusted artifact root the launcher gave the session and the exact names Zoro
itself writes there, nothing else: never a project note, a stored sentence or anything a model
produced. A folder that is a link is not entered. A file with a name Zoro does not write is left
alone and counted, so the caller can say truthfully that something remains. Zoro's
.upgrade-backups folders are owned too, but only plain files inside them may be removed.
"""

import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path

_FOLDER = re.compile(r"[0-9a-f]{32}")
_FILE = re.compile(r"state\.json(?:\.format\.json)?|screenshot-[0-9a-f]{32}\.png")
_BACKUPS = ".upgrade-backups"
_REPARSE = 0x400  # FILE_ATTRIBUTE_REPARSE_POINT: junctions and other Windows links.


@dataclass(frozen=True)
class Purged:
    folders: int  # Run folders removed whole.
    left: int  # Items that could not or may not be deleted (locked, linked, not Zoro's).


def _is_link(path: str) -> bool:
    try:
        info = os.lstat(path)
    except OSError:
        return True  # Cannot even look: do not touch it.
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & _REPARSE)


def _remove(path: str) -> bool:
    try:
        os.remove(path)
    except PermissionError:
        try:
            os.chmod(path, stat.S_IWRITE)  # A read-only attribute is not a lock.
            os.remove(path)
        except OSError:
            return False
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return True


def purge_backups(parent: Path | str) -> int:
    """Remove Zoro's backup folder, plain files only. Worker-only; return items left."""
    top = os.fspath(parent)
    if _is_link(top):
        return 1
    path = os.path.join(top, _BACKUPS)
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return 0
    except OSError:
        return 1
    if _is_link(path) or not stat.S_ISDIR(info.st_mode):
        return 1
    try:
        entries = os.listdir(path)
    except OSError:
        return 1
    left = 0
    for entry in entries:
        target = os.path.join(path, entry)
        if not _is_link(target) and os.path.isfile(target):
            if not _remove(target):
                left += 1
        else:
            left += 1  # Never recurse into a directory or follow a reparse point.
    if left == 0:
        try:
            os.rmdir(path)
        except OSError:
            left = 1
    return left


def purge(root: Path | str) -> Purged:
    """Delete every Zoro run folder under `root`. Blocking file work: call it off the event loop."""
    top = os.fspath(root)
    folders = left = 0
    try:
        os.lstat(top)
    except FileNotFoundError:
        return Purged(0, 0)
    except OSError:
        return Purged(0, 1)
    if _is_link(top) or not os.path.isdir(top):
        return Purged(0, 1)
    try:
        names = os.listdir(top)
    except OSError:
        return Purged(0, 1)
    for name in names:
        if not _FOLDER.fullmatch(name):
            continue
        path = os.path.join(top, name)
        if _is_link(path):
            left += 1
            continue
        if not os.path.isdir(path):
            continue
        remaining = 0
        try:
            entries = os.listdir(path)
        except OSError:
            left += 1
            continue
        for entry in entries:
            target = os.path.join(path, entry)
            if entry == _BACKUPS:
                remaining += purge_backups(path)
            elif _FILE.fullmatch(entry) and not _is_link(target) and os.path.isfile(target):
                if not _remove(target):
                    remaining += 1
            else:
                remaining += 1
        if remaining == 0:
            try:
                os.rmdir(path)
            except OSError:
                remaining = 1
        if remaining == 0:
            folders += 1
        else:
            left += remaining
    return Purged(folders, left)
