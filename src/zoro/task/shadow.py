"""A shadow copy of the person's folder, the exact difference, and a checked apply (D154).

Every path is opened part by part without following links. Links, special files and `.git` are left
alone and named. Applying first checks that every file involved is still the one that was copied;
anything replaced or removed is kept, so `take_back` can restore it byte for byte."""

import difflib
import hashlib
import json
import os
import shutil
import stat
import sys
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from zoro.storage import read_document, write_document
from zoro.tools.base import ToolError, display_lines, whole

MAX_FILES = 5000
MAX_BYTES = 300 * 1024 * 1024
MAX_DEPTH = 32
SPARE_BYTES = 2 * 1024 * 1024 * 1024  # Left free on the disk that holds the copy.
_TEXT = 256 * 1024
_BLOCK = 1024 * 1024
AVAILABLE = sys.platform != "win32"
_DIR = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_FILE = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)


class ShadowError(ValueError):
    """Fixed words (and paths of the person's own folder)."""


Kind = Literal["added", "changed", "removed"]


@dataclass(frozen=True)
class Seen:
    size: int
    sha256: str
    mode: int


@dataclass(frozen=True)
class Change:
    kind: Kind
    path: str
    before: Seen | None
    after: Seen | None


@dataclass
class Listing:
    files: dict[str, Seen] = field(default_factory=dict)
    folders: set[str] = field(default_factory=set)
    left_alone: list[str] = field(default_factory=list)


class Tree:
    """File operations below one folder; no step follows a link or leaves the folder."""

    def __init__(self, root: Path):
        if not AVAILABLE:
            raise ShadowError("Rehearsal works on Linux only for now")
        self.root = root
        try:
            self._fd = os.open(root, _DIR)
        except OSError:
            raise ShadowError(f"This folder cannot be opened: {root}") from None

    def close(self) -> None:
        os.close(self._fd)

    def __enter__(self) -> "Tree":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    @contextmanager
    def _parent(self, path: str, *, make: list[str] | None = None) -> Iterator[tuple[int, str]]:
        parts = path.split("/")
        if any(p in ("", ".", "..") or "\0" in p for p in parts) or len(parts) > MAX_DEPTH:
            raise ShadowError(f"This path is not allowed: {path[:200]}")
        current = os.dup(self._fd)
        try:
            for index, part in enumerate(parts[:-1]):
                if make is not None:
                    with suppress(FileExistsError):
                        os.mkdir(part, 0o755, dir_fd=current)
                        make.append("/".join(parts[: index + 1]))
                deeper = os.open(part, _DIR, dir_fd=current)
                os.close(current)
                current = deeper
            yield current, parts[-1]
        finally:
            os.close(current)

    def look(self, path: str) -> Seen | None:
        """None when nothing is there; an error when something other than a file is."""
        try:
            with self._parent(path) as (parent, name):
                fd = os.open(name, _FILE, dir_fd=parent)
        except FileNotFoundError:
            return None
        except OSError:
            raise ShadowError(f"This is no longer a plain file: {path}") from None
        with os.fdopen(fd, "rb") as handle:
            return _seen(handle, path)

    def read(self, path: str, limit: int) -> bytes | None:
        with self._parent(path) as (parent, name):
            fd = os.open(name, _FILE, dir_fd=parent)
        with os.fdopen(fd, "rb") as handle:
            data = handle.read(limit + 1)
        return data if len(data) <= limit else None

    def copy_out(self, path: str, target: "Tree", as_path: str) -> Seen:
        """Copy one file; the target must not exist. Returns what was copied."""
        with self._parent(path) as (parent, name):
            fd = os.open(name, _FILE, dir_fd=parent)
        with os.fdopen(fd, "rb") as source:
            info = os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode):
                raise ShadowError(f"This is no longer a plain file: {path}")
            mode = stat.S_IMODE(info.st_mode) & 0o777
            digest, size = hashlib.sha256(), 0
            with target._parent(as_path, make=[]) as (into, new):
                flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW
                out = os.open(new, flags, mode | 0o200, dir_fd=into)
                with os.fdopen(out, "wb") as handle:
                    while block := source.read(_BLOCK):
                        digest.update(block)
                        size += len(block)
                        if size > MAX_BYTES:
                            raise ShadowError(f"This file is too large: {path}")
                        handle.write(block)
                    handle.flush()
                    os.fsync(handle.fileno())
                    os.chmod(handle.fileno(), mode)
        return Seen(size, digest.hexdigest(), mode)

    def put(self, path: str, source: "Tree", from_path: str, *, over: bool) -> list[str]:
        """Place a copy of `from_path` at `path` in one step; returns the folders it made."""
        made: list[str] = []
        with self._parent(path, make=made) as (parent, name):
            temporary = f".zoro-{os.urandom(8).hex()}"
            prefix = path.rpartition("/")[0]
            source.copy_out(from_path, self, f"{prefix}/{temporary}" if prefix else temporary)
            try:
                if over:
                    os.replace(temporary, name, src_dir_fd=parent, dst_dir_fd=parent)
                else:  # A link, unlike a rename, refuses when something is already there.
                    os.link(temporary, name, src_dir_fd=parent, dst_dir_fd=parent)
            finally:
                with suppress(FileNotFoundError):
                    os.unlink(temporary, dir_fd=parent)
            os.fsync(parent)
        return made

    def drop(self, path: str) -> None:
        """Only after a verified copy exists elsewhere."""
        with self._parent(path) as (parent, name):
            os.unlink(name, dir_fd=parent)
            os.fsync(parent)

    def drop_folder(self, path: str) -> None:
        """Only when it is empty."""
        with suppress(OSError), self._parent(path) as (parent, name):
            os.rmdir(name, dir_fd=parent)

    def list(self) -> Listing:
        found, total = Listing(), 0
        walk = getattr(os, "fwalk")  # noqa: B009  (not on Windows; see AVAILABLE)
        for folder, folders, files, fd in walk(".", dir_fd=self._fd, follow_symlinks=False):
            base = "" if folder == "." else folder.removeprefix("./") + "/"
            for name in list(folders):
                info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                if name == ".git" or stat.S_ISLNK(info.st_mode):
                    folders.remove(name)
                    found.left_alone.append(base + name)
                else:
                    found.folders.add(base + name)
            if base.count("/") >= MAX_DEPTH - 1:
                raise ShadowError("This folder is nested too deeply to rehearse")
            for name in files:
                info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                if name == ".git" or not stat.S_ISREG(info.st_mode):
                    found.left_alone.append(base + name)
                    continue
                total += info.st_size
                if len(found.files) >= MAX_FILES or total > MAX_BYTES:
                    raise ShadowError(
                        f"This folder is too large to rehearse (more than {MAX_FILES:,} files "
                        f"or {MAX_BYTES // 1024**2} MB)"
                    )
                with os.fdopen(os.open(name, _FILE, dir_fd=fd), "rb") as handle:
                    found.files[base + name] = _seen(handle, base + name)
        return found


def _seen(handle: Any, path: str) -> Seen:
    info = os.fstat(handle.fileno())
    if not stat.S_ISREG(info.st_mode):
        raise ShadowError(f"This is no longer a plain file: {path}")
    digest, size = hashlib.sha256(), 0
    while block := handle.read(_BLOCK):
        digest.update(block)
        size += len(block)
    return Seen(size, digest.hexdigest(), stat.S_IMODE(info.st_mode) & 0o777)


@dataclass
class Shadow:
    real: Path
    copy: Path
    start: Listing

    @classmethod
    def make(cls, real: Path, copy: Path) -> "Shadow":
        real = real.resolve()
        if copy.resolve().is_relative_to(real):
            raise ShadowError("Choose a smaller folder: this one holds Zoro's own data")
        with Tree(real) as source:
            before = source.list()
            size = sum(f.size for f in before.files.values())
            if shutil.disk_usage(copy.parent).free < size + SPARE_BYTES:
                raise ShadowError("There is not enough free disk space for a rehearsal")
            copy.mkdir(mode=0o700)
            with Tree(copy) as target:
                for folder in sorted(before.folders):
                    (copy / folder).mkdir(mode=0o755, parents=True, exist_ok=True)
                for path, seen in before.files.items():
                    if source.copy_out(path, target, path) != seen:
                        raise ShadowError(f"This file changed while it was copied: {path}")
        return cls(real, copy, before)

    def changes(self) -> list[Change]:
        with Tree(self.copy) as tree:
            now = tree.list()
        if now.left_alone:
            raise ShadowError(
                "The rehearsal made links or special files, which are never applied: "
                + ", ".join(sorted(now.left_alone)[:5])
            )
        out = []
        for path in sorted(self.start.files.keys() | now.files.keys()):
            before, after = self.start.files.get(path), now.files.get(path)
            if before == after:
                continue
            kind: Kind = "added" if before is None else "removed" if after is None else "changed"
            if kind == "added" and any(
                path == p or path.startswith(p + "/") for p in self.start.left_alone
            ):
                raise ShadowError(f"This place holds something Zoro leaves alone: {path}")
            out.append(Change(kind, path, before, after))
        return out

    def describe(self, changes: list[Change], *, lines: int = 5_000) -> list[str]:
        """The exact difference in words and text; what does not fit is said, never hidden."""
        moved = _moves(changes)
        out: list[str] = []
        with Tree(self.real) as real, Tree(self.copy) as copy:
            for change in changes:
                if change.path in moved.values():
                    continue
                if change.path in moved:
                    out.append(f"MOVE {change.path} -> {moved[change.path]}")
                    continue
                size = (change.after or change.before or Seen(0, "", 0)).size
                word = {"added": "NEW", "changed": "CHANGE", "removed": "REMOVE"}[change.kind]
                out.append(f"{word} {change.path} ({size:,} bytes)")
                if change.before and change.after and change.before.mode != change.after.mode:
                    out.append(
                        f"  Permissions: {change.before.mode:04o} to {change.after.mode:04o}"
                    )
                elif change.before is None and change.after is not None:
                    out.append(f"  Permissions: {change.after.mode:04o}")
                if change.kind != "removed":
                    out += _difference(
                        real.read(change.path, _TEXT) if change.kind == "changed" else b"",
                        copy.read(change.path, _TEXT),
                    )
        try:
            shown = [part for line in out for part in whole(line)]
            if len(shown) <= lines and sum(len(json.dumps(x)) for x in shown) < 500_000:
                return shown
        except ToolError:
            pass
        heads = [x for x in out if x.split(" ", 1)[0] in ("NEW", "CHANGE", "REMOVE", "MOVE")]
        kept = heads[: min(lines, 500) - 1]
        more = f"; {len(heads) - len(kept)} more files" if len(heads) > len(kept) else ""
        return [f"[text differences left out: too long{more}]", *kept]

    def still_same(self, changes: list[Change]) -> None:
        with Tree(self.real) as real:
            _check(real, [(c.path, c.before) for c in changes])

    def apply(self, changes: list[Change], store: Path) -> None:
        """All checks first, then every step. `store` keeps what `take_back` needs."""
        with Tree(self.real) as real, Tree(self.copy) as copy:
            _check(copy, [(c.path, c.after) for c in changes])
            _check(real, [(c.path, c.before) for c in changes])
            (store / "kept").mkdir(mode=0o700, parents=True)
            record: dict[str, Any] = {"root": str(self.real), "steps": []}
            with Tree(store / "kept") as kept:
                for change in changes:  # Everything is safe before anything changes.
                    if change.before is not None and (
                        real.copy_out(change.path, kept, change.path) != change.before
                    ):
                        raise ShadowError(_moved_on(change.path))
                for change in changes:
                    record["steps"].append(
                        {
                            "path": change.path,
                            "before": _plain(change.before),
                            "after": _plain(change.after),
                            "made": [],
                        }
                    )
                    write_document(store / "steps.json", record)
                    _check(real, [(change.path, change.before)])
                    if change.after is None:
                        real.drop(change.path)
                        continue
                    made = real.put(change.path, copy, change.path, over=change.before is not None)
                    if made:
                        record["steps"][-1]["made"] = made
                        write_document(store / "steps.json", record)


def take_back(store: Path) -> tuple[list[str], list[str]]:
    """Undo an applied rehearsal, newest step first. (restored, left as they are and why)"""
    record = json.loads(json.dumps(read_document(store / "steps.json")))
    done, left = [], []
    with Tree(Path(record["root"])) as real, Tree(store / "kept") as kept:
        (store / "undone").mkdir(mode=0o700, exist_ok=True)
        with Tree(store / "undone") as undone:
            for step in reversed(record["steps"]):
                path, before, after = step["path"], _back(step["before"]), _back(step["after"])
                try:
                    now = real.look(path)
                    if now == before:  # This step never happened, or was already taken back.
                        done.append(path)
                    elif now != after:
                        left.append(f"{path}: changed since then")
                        continue
                    else:
                        if after is not None and undone.look(path) != after:
                            real.copy_out(path, undone, path)
                        if before is None:
                            real.drop(path)
                        else:
                            real.put(path, kept, path, over=after is not None)
                        done.append(path)
                except (ShadowError, OSError):
                    left.append(f"{path}: could not be restored")
                    continue
                for folder in reversed(step["made"]):
                    real.drop_folder(folder)
    return done, left


def _check(tree: Tree, expected: list[tuple[str, Seen | None]]) -> None:
    for path, seen in expected:
        if tree.look(path) != seen:
            raise ShadowError(_moved_on(path))


def _moved_on(path: str) -> str:
    return f"This file changed in the meantime, so nothing more was done: {path}"


def _plain(seen: Seen | None) -> list[Any] | None:
    return None if seen is None else [seen.size, seen.sha256, seen.mode]


def _back(row: list[Any] | None) -> Seen | None:
    return None if row is None else Seen(*row)


def _moves(changes: list[Change]) -> dict[str, str]:
    gone: dict[Seen, list[str]] = {}
    new: dict[Seen, list[str]] = {}
    for change in changes:
        if change.kind == "removed" and change.before is not None:
            gone.setdefault(change.before, []).append(change.path)
        elif change.kind == "added" and change.after is not None:
            new.setdefault(change.after, []).append(change.path)
    return {
        paths[0]: new[seen][0]
        for seen, paths in gone.items()
        if len(paths) == 1 and len(new.get(seen, ())) == 1
    }


def _difference(before: bytes | None, after: bytes | None) -> list[str]:
    try:
        if before is None or after is None:
            raise ValueError
        old, new = before.decode("utf-8"), after.decode("utf-8")
        if "\0" in old + new:
            raise ValueError
    except ValueError:
        return ["  (not shown: not plain text, or too long)"]
    rows = difflib.unified_diff(display_lines(old), display_lines(new), lineterm="", n=1)
    # The first two rows are its header. By place, not by looks: "++i" in a file looks the same.
    return ["  " + row for row in list(rows)[2:]]
