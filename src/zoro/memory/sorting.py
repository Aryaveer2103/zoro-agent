"""Sorting a folder by file type, kept as a rule that can be repeated (D187).

A plan of moves names files of one day. What can be repeated is the rule behind it: every pdf went
to Documents. The rule is only kept when the listing that the model had seen proves it: all files
of each type went to one folder, under their own names. A repeat reads the folder again and makes
a new plan from the rule; that plan gets the same card as a plan from a model."""

import re
from collections.abc import Iterable, Mapping
from typing import Any

MAX_TYPES = 40
MAX_RULE_CHARS = 500
_TYPE = re.compile(r"[a-z0-9]{1,10}")
_FOLDER = re.compile(r"[^\W_][\w &'()+-]{0,39}")  # One plain folder name.


def _type(name: str) -> str | None:
    """The last ending, or None for a name without one ("Makefile", ".profile")."""
    stem, dot, ending = name.rpartition(".")
    ending = ending.casefold()
    return ending if dot and stem.strip(".") and _TYPE.fullmatch(ending) else None


def _within(path: str, folder: str) -> str | None:
    """The name of an item directly in `folder`, or None."""
    if folder != ".":
        if not path.startswith(folder + "/"):
            return None
        path = path[len(folder) + 1 :]
    return path if path and "/" not in path else None


def _files(listing: Mapping[str, Any] | None) -> tuple[str, dict[str, str]] | None:
    """The folder and its own files (name -> path) of one whole listing."""
    if listing is None or listing.get("complete") is not True:
        return None
    folder, entries = listing.get("path"), listing.get("entries")
    if not isinstance(folder, str) or not isinstance(entries, list):
        return None
    files = {}
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("path"), str):
            return None
        name = _within(entry["path"], folder)
        if entry.get("kind") == "file" and name is not None:
            files[name] = entry["path"]
    return folder, files


def write(rule: Mapping[str, str]) -> str:
    folders: dict[str, list[str]] = {}
    for ending, folder in sorted(rule.items()):
        folders.setdefault(folder, []).append(ending)
    return "; ".join(f"{' '.join(types)}: {name}" for name, types in sorted(folders.items()))


def read(text: object) -> dict[str, str]:
    """The rule in `text`, or ValueError. Only what `write` makes is read."""
    rule: dict[str, str] = {}
    if not isinstance(text, str) or len(text) > MAX_RULE_CHARS:
        raise ValueError("a rule for sorting is short text")
    for part in text.split("; "):
        types, colon, folder = part.partition(": ")
        if not colon or not _FOLDER.fullmatch(folder) or folder != folder.strip():
            raise ValueError("a rule for sorting names types and one folder")
        for ending in types.split(" "):
            if not _TYPE.fullmatch(ending) or ending in rule:
                raise ValueError("a rule for sorting names each file type once")
            rule[ending] = folder
    if len(rule) > MAX_TYPES or write(rule) != text:
        raise ValueError("a rule for sorting is not in its usual form")
    return rule


def learn(goal: str, listing: Mapping[str, Any] | None, moves: object) -> tuple[str, str] | None:
    """(folder, rule) if these moves were exactly "each of these types into its folder"."""
    seen = _files(listing)
    if seen is None or not isinstance(moves, list) or len(moves) < 2:
        return None
    folder, files = seen
    rule: dict[str, str] = {}
    moved = set()
    said = goal.casefold()
    for move in moves:
        if not isinstance(move, dict):
            return None
        source, there = str(move.get("from", "")), str(move.get("to", ""))
        name = _within(source, folder)
        if name is None or files.get(name) != source or name in moved:
            return None
        ending = _type(name)
        place, _, last = there.rpartition("/")
        target = _within(place, folder)
        if ending is None or last != name or target is None or not _FOLDER.fullmatch(target):
            return None
        if rule.setdefault(ending, target) != target or name.casefold() in said:
            return None  # Not by type, or the person meant this one file.
        moved.add(name)
    if any(_type(name) in rule for name in files if name not in moved):
        return None  # One stayed behind: something other than the type decided.
    try:
        text = write(rule)
        read(text)
    except ValueError:
        return None
    return folder, text


def plan(folder: str, text: str, listing: Mapping[str, Any] | None) -> list[dict[str, str]] | None:
    """The moves that the rule asks for now; None when the folder could not be seen whole."""
    seen = _files(listing)
    if seen is None or seen[0] != folder:
        return None
    rule = read(text)
    before = "" if folder == "." else folder + "/"
    return [
        {"from": path, "to": f"{before}{rule[ending]}/{name}"}
        for name, path in sorted(seen[1].items())
        if (ending := _type(name)) in rule and ending is not None
    ]


def join(old: str, new: str) -> str:
    """Both rules in one; where they differ, the newer one counts."""
    text = write({**read(old), **read(new)})
    try:
        read(text)
    except ValueError:
        return new
    return text


def words(text: str) -> str:
    rule = read(text)
    folders: dict[str, list[str]] = {}
    for ending, folder in rule.items():
        folders.setdefault(folder, []).append(ending)
    return "; ".join(f"{', '.join(types)} to {name}" for name, types in folders.items())


def counted(moves: Iterable[Mapping[str, str]]) -> str:
    """ "2 files to Documents, 1 file to Music"."""
    folders: dict[str, int] = {}
    for move in moves:
        name = move["to"].split("/")[-2]
        folders[name] = folders.get(name, 0) + 1
    return ", ".join(f"{n} file{'' if n == 1 else 's'} to {name}" for name, n in folders.items())
