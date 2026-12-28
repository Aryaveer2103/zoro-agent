"""Append-only, fsynced, bounded per-operation write-ahead records in Zoro's data dir.

Retention (D71): before a new operation, the oldest final operations (applied, undone,
refused) are pruned so at most `history` operations and the byte budget minus one
operation's reserve remain. In-progress or uncertain operations are never pruned; they
block until resolved. An index (sequence, status, size) spares begin() from re-reading and
re-verifying every file; files undo reads are still fully verified. No silent recovery
from ambiguous/corrupt records. All methods run in the capability worker while a
nonblocking OS mutex is owned.
"""

import hashlib
import json
import os
import re
import threading
from contextlib import contextmanager
from ctypes import wintypes as w
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, BinaryIO
from uuid import uuid4

from zoro.storage import FormatRefused, before_write, check
from zoro.storage import record as stamped
from zoro.tools.base import ToolError
from zoro.tools.workspace import mutation_io, windows, windows_create
from zoro.tools.workspace.mutation_contracts import MAX_JOURNAL_BYTES, MAX_OPERATION_BYTES

type Record = dict[str, Any]

DEFAULT_HISTORY = 64
MAX_HISTORY = 1000
INDEX_NAME = "index.json"
_INDEX_TEMP = "index.json.tmp"
_FINAL = frozenset({"applied", "undone", "refused"})
_STATUSES = _FINAL | {"open", "partial", "uncertain"}
_OPERATION = re.compile("[0-9a-f]{32}")


def classify(records: list[Record]) -> str:
    """Status from the full record stream; only final statuses may ever be pruned."""
    events = [record.get("event") for record in records]
    if "undone" in events:
        return "undone"
    if "undo_intent" in events:
        return "uncertain"
    intents = {r.get("index") for r in records if r.get("event") == "intent"}
    done = {r.get("index") for r in records if r.get("event") == "done"}
    if intents - done:
        return "uncertain"
    if "complete" in events:
        return "applied"
    return "partial" if intents else "refused"


def history_text(history: int) -> str:
    return f"Undo history: last {history} operations"


class Journal:
    # D127 L1b: the mutation I/O module behind _verify_file/_read_index (PosixJournal: posix_io).
    _io: Any = mutation_io

    def __init__(self, directory: Path, root: windows.Root, history: int = DEFAULT_HISTORY):
        if type(history) is not int or not 1 <= history <= MAX_HISTORY:
            raise ValueError(f"Undo history must be 1..{MAX_HISTORY} operations")
        self.directory, self.root, self.history = directory, root, history
        self.data_root: windows.Root | None = None
        self._streams: dict[str, BinaryIO] = {}
        self._index: Record | None = None
        self._pending_sizes: dict[str, int] = {}
        # Per-session tracking: operation -> (status at session start or None if new, events).
        self._touched: dict[str, tuple[str | None, list[Record]]] = {}

    @contextmanager
    def locked(self) -> Any:
        directory = self.directory.absolute()
        # Configuration cannot store preimages in the grant. Use the same Win32 containment.
        if windows._same(str(directory), self.root.path) or windows._same(
            str(directory)[: len(self.root.path) + 1], self.root.path + "\\"
        ):
            raise ToolError(
                "workspace_path_blocked", "Undo data directory must be outside the grant"
            )
        # Refuse existing reparse ancestors before creating even an empty data folder.
        for ancestor in (directory, *directory.parents):
            try:
                handle = windows.open_handle(str(ancestor), access=0x80, share=7)
            except ToolError as exc:
                if exc.code != "workspace_not_found":
                    raise
                continue
            try:
                if windows._info(handle).attributes & windows._REPARSE:
                    raise ToolError(
                        "workspace_path_blocked", "Undo data ancestor is a reparse point"
                    )
                try:
                    windows._under(self.root, windows._final_path(handle))
                except ToolError as exc:
                    if exc.code != "workspace_path_blocked":
                        raise
                else:
                    raise ToolError("workspace_path_blocked", "Undo data must be outside the grant")
            finally:
                handle.close()
        directory.mkdir(parents=True, exist_ok=True)
        admitted = windows.admit_root(directory)
        self.data_root = admitted
        self._index, self._touched, self._pending_sizes = None, {}, {}
        try:
            api = windows._api()
            api.CreateMutexW.argtypes, api.CreateMutexW.restype = (
                [w.LPVOID, w.BOOL, w.LPCWSTR],
                w.HANDLE,
            )
            api.WaitForSingleObject.argtypes, api.WaitForSingleObject.restype = (
                [w.HANDLE, w.DWORD],
                w.DWORD,
            )
            api.ReleaseMutex.argtypes, api.ReleaseMutex.restype = [w.HANDLE], w.BOOL
            key = hashlib.sha256(
                windows._final_path(admitted.handle).casefold().encode()
            ).hexdigest()
            mutex = api.CreateMutexW(None, False, "Local\\ZoroUndo-" + key)
            if not mutex:
                raise windows._os_error()
            owned = False
            try:
                result = api.WaitForSingleObject(mutex, 0)
                if result not in (0, 0x80):
                    raise ToolError("workspace_limit", "Another undo journal operation is active")
                owned = True
                failed = True
                try:
                    yield self
                    failed = False
                finally:
                    try:
                        self._close_streams()
                    finally:
                        # After any failure touched operations stay "open" in the persisted
                        # index, so the next session re-derives them from their files.
                        if not failed:
                            self._settle()
            finally:
                if owned:
                    api.ReleaseMutex(mutex)
                api.CloseHandle(mutex)
        finally:
            try:
                self._close_streams()
            finally:
                self._streams.clear()
                self._index, self._touched = None, {}
                self.data_root = None
                admitted.handle.close()

    def _close_streams(self) -> None:
        failure = False
        for stream in self._streams.values():
            try:
                stream.close()
            except OSError:
                failure = True
        self._streams.clear()
        if failure:
            raise ToolError(
                "workspace_cleanup_failed", "Undo journal close failed; effects uncertain"
            )

    def _verify_file(self, path: Path) -> None:
        if self.data_root is None:
            raise ToolError("workspace_unavailable", "Undo journal is not locked")
        handle, _, _ = self._io.authorised(self.data_root, path.name, False, threading.Event())
        handle.close()

    def _files(self) -> list[Path]:
        """Full scan with per-file verification; used only to rebuild a lost index."""
        paths: list[Path] = []
        with os.scandir(self.directory) as scan:
            for entry in scan:
                if len(paths) >= 1024:
                    raise ToolError("workspace_limit", "Undo journal exceeds 1,024 files")
                if entry.name.endswith(".jsonl"):
                    if not entry.is_file(follow_symlinks=False):
                        raise ToolError(
                            "workspace_path_blocked", "Undo journal must contain ordinary files"
                        )
                    path = Path(entry.path)
                    self._verify_file(path)
                    paths.append(path)
                elif entry.name == ".upgrade-backups" and entry.is_dir(follow_symlinks=False):
                    continue
                elif entry.name not in (INDEX_NAME, _INDEX_TEMP):
                    raise ToolError("workspace_unavailable", "Unexpected undo journal entry")
        return paths

    # Index (D71): a cache of (sequence, status, size), never authority for undo content.

    def _require_index(self) -> Record:
        if self.data_root is None:
            raise ToolError("workspace_unavailable", "Undo journal is not locked")
        if self._index is None:
            self._index = self._load_index()
        return self._index

    def _load_index(self) -> Record:
        index = self._read_index()
        if index is None:
            return self._rebuild()
        changed = False
        for operation in list(index["pending_delete"]):
            path = self.directory / (operation + ".jsonl")
            if path.exists():
                self._delete_file(path, None)
            index["pending_delete"].remove(operation)
            changed = True
        for operation, entry in list(index["operations"].items()):
            if entry["status"] != "open":
                continue
            path = self.directory / (operation + ".jsonl")
            if not path.exists():
                # begin() persists the entry before creating its file; nothing was written.
                del index["operations"][operation]
            else:
                records = self.records(path)
                if self._header(path)["sequence"] != entry["sequence"]:
                    return self._rebuild()
                entry["status"], entry["size"] = classify(records), path.stat().st_size
            changed = True
        if changed:
            self._write_index(index)
        return index

    def _read_index(self) -> Record | None:
        if self.data_root is None or not (self.directory / INDEX_NAME).exists():
            return None
        try:
            data, _ = self._io.read_file(self.data_root, INDEX_NAME, threading.Event())
            index = json.loads(data)
            if isinstance(index, dict):
                check(index)
            operations = index["operations"]
            valid = (
                index.get("version") == 1
                and type(index.get("next_sequence")) is int
                and 0 < index["next_sequence"] < 2**63
                and type(index.get("pruned_undoable")) is int
                and isinstance(index.get("pending_delete"), list)
                and isinstance(operations, dict)
                and len(operations) <= 1024
                and all(
                    _OPERATION.fullmatch(op)
                    and type(entry.get("sequence")) is int
                    and 0 < entry["sequence"] < index["next_sequence"]
                    and entry.get("status") in _STATUSES
                    and type(entry.get("size")) is int
                    and entry["size"] >= 0
                    and isinstance(entry.get("tool", ""), str)
                    and len(entry.get("tool", "")) <= 40
                    and isinstance(entry.get("time", ""), str)
                    and len(entry.get("time", "")) <= 40
                    for op, entry in operations.items()
                )
                and all(
                    isinstance(op, str) and _OPERATION.fullmatch(op) and op not in operations
                    for op in index["pending_delete"]
                )
            )
            if valid and "_format_version" not in index:
                from zoro.storage import backup

                backup(self.directory / INDEX_NAME)
            return index if valid else None
        except FormatRefused as exc:
            raise ToolError("workspace_unavailable", str(exc)) from exc
        except (ToolError, ValueError, KeyError, TypeError, AttributeError):
            return None  # A lost or torn cache is rebuilt from verified journal files.

    def _rebuild(self) -> Record:
        operations: dict[str, Record] = {}
        for path in self._files():
            header = self._header(path)
            operations[path.stem] = {
                "sequence": header["sequence"],
                "status": classify(self.records(path)),
                "size": path.stat().st_size,
                "tool": str(header.get("tool", ""))[:40],
                "time": str(header.get("time", ""))[:40],
            }
        index: Record = {
            "version": 1,
            "next_sequence": max((e["sequence"] for e in operations.values()), default=0) + 1,
            "pruned_undoable": 0,
            "pending_delete": [],
            "operations": operations,
        }
        self._write_index(index)
        return index

    def _write_index(self, index: Record, durable: bool = True) -> None:
        """Atomic replace. Durable before any journal file is created, appended or deleted;
        a lost non-durable settle leaves entries "open", which the next load re-derives."""
        temporary, final = self.directory / _INDEX_TEMP, self.directory / INDEX_NAME
        if final.exists() and self._index is None:
            self._verify_file(final)
            try:
                before_write(final)
            except FormatRefused as exc:
                raise ToolError("workspace_unavailable", str(exc)) from exc
            except ValueError:
                from zoro.storage import backup

                backup(final)  # A damaged derived index can rebuild; its old bytes survive.
        if temporary.exists():
            self._delete_file(temporary, None)
        encoded = json.dumps(stamped(index), ensure_ascii=True, separators=(",", ":")).encode()
        with temporary.open("xb") as stream:
            stream.write(encoded)
            stream.flush()
            if durable:
                os.fsync(stream.fileno())
        os.replace(temporary, final)  # Replaces the directory entry; never follows a link.

    def _delete_pending(self) -> None:
        index = self._require_index()
        for operation in list(index["pending_delete"]):
            path = self.directory / (operation + ".jsonl")
            self._delete_file(path, self._pending_sizes.pop(operation, None))
            index["pending_delete"].remove(operation)

    def _delete_file(self, path: Path, size: int | None) -> None:
        """Delete one journal file by handle after the same Win32 containment checks."""
        if self.data_root is None:
            raise ToolError("workspace_unavailable", "Undo journal is not locked")
        handle = windows.open_handle(str(path), access=0x00010080, share=0)
        try:
            info = windows._info(handle)
            if (
                info.attributes & (windows._REPARSE | windows._DIRECTORY)
                or info.links != 1
                or info.volume != self.data_root.identity[0]
                or windows._under(self.data_root, windows._final_path(handle)) != path.name
            ):
                raise ToolError("workspace_path_blocked", "Undo journal file failed path checks")
            if size is not None and (info.size_high << 32) | info.size_low != size:
                raise ToolError("workspace_unavailable", "Undo journal index disagrees; kept")
            windows_create._delete(handle)
        finally:
            handle.close()

    def _size(self) -> int:
        index = self._require_index()
        return sum(int(entry["size"]) for entry in index["operations"].values())

    def prune(self) -> None:
        """Oldest-first; stop at the first non-final operation so the undo chain stays whole.

        Plans in memory only: begin() persists the plan durably, then deletes the files."""
        index = self._require_index()
        operations = index["operations"]
        budget = MAX_JOURNAL_BYTES - MAX_OPERATION_BYTES
        ordered = sorted(operations.items(), key=lambda item: item[1]["sequence"])
        victims: list[tuple[str, Record]] = []
        count, total = len(ordered), self._size()
        for operation, entry in ordered:
            if count <= self.history - 1 and total <= budget:
                break
            if entry["status"] not in _FINAL:
                raise ToolError(
                    "workspace_limit",
                    f"{history_text(self.history)} is full and its oldest operation is "
                    f"unfinished ({entry['status']}); undo back to it first. Nothing changed",
                )
            victims.append((operation, entry))
            count, total = count - 1, total - int(entry["size"])
        if count > self.history - 1 or total > budget:
            raise ToolError(
                "workspace_limit", "Undo journal capacity exhausted; no further step applied"
            )
        for operation, entry in victims:
            del operations[operation]
            index["pending_delete"].append(operation)
            self._pending_sizes[operation] = int(entry["size"])
            if entry["status"] == "applied":
                index["pruned_undoable"] += 1

    def _touch(self, operation: str) -> None:
        """Mark an operation open in the persisted index before its first append."""
        index = self._require_index()
        entry = index["operations"].get(operation)
        if entry is None:
            raise ToolError("workspace_unavailable", "Unknown undo journal operation")
        self._touched[operation] = (entry["status"], [])
        entry["status"] = "open"
        self._write_index(index)

    def _settle(self) -> None:
        if self._index is None or not self._touched:
            return
        for operation, (before, events) in self._touched.items():
            entry = self._index["operations"].get(operation)
            if entry is None:
                continue
            names = [record["event"] for record in events]
            if before is None:
                entry["status"] = classify(events)
            elif "undone" in names:
                entry["status"] = "undone"
            elif "undo_intent" in names:
                entry["status"] = "uncertain"
            else:
                entry["status"] = before
        self._touched = {}
        self._write_index(self._index, durable=False)

    def append(self, operation: str, record: Record) -> None:
        if not _OPERATION.fullmatch(operation):
            raise ToolError("workspace_unavailable", "Invalid journal operation")
        path = self.directory / (operation + ".jsonl")
        if path.exists() and operation not in self._streams:
            self._verify_file(path)
            try:
                before_write(path, lines=True, limit=MAX_OPERATION_BYTES)
            except FormatRefused as exc:
                raise ToolError("workspace_unavailable", str(exc)) from exc
        encoded = (
            json.dumps(stamped(record), ensure_ascii=True, separators=(",", ":")) + "\n"
        ).encode()
        total = self._size()
        if operation not in self._touched:
            self._touch(operation)
        entry = self._require_index()["operations"][operation]
        size = int(entry["size"])
        # Reserve room for status and undo events before any forward write is authorised.
        if size + len(encoded) > MAX_OPERATION_BYTES or total + len(encoded) > MAX_JOURNAL_BYTES:
            raise ToolError(
                "workspace_limit", "Undo journal capacity exhausted; no further step applied"
            )
        stream: BinaryIO
        if operation not in self._streams:
            if path.exists():
                self._verify_file(path)
                stream = path.open("ab")
            else:
                stream = path.open("xb")
            self._streams[operation] = stream
        stream = self._streams[operation]
        stream.write(encoded)
        stream.flush()
        os.fsync(stream.fileno())  # Keep every write-ahead barrier; only reuse the handle.
        entry["size"] = size + len(encoded)
        self._touched[operation][1].append({"event": record["event"], "index": record.get("index")})

    def begin(self, tool: str) -> str:
        self.prune()
        index = self._require_index()
        if len(index["operations"]) >= self.history:
            raise ToolError("workspace_limit", "Undo journal operation cap reached")
        if self._size() > MAX_JOURNAL_BYTES - MAX_OPERATION_BYTES:
            raise ToolError("workspace_limit", "Insufficient reserved undo journal capacity")
        operation = uuid4().hex
        sequence = index["next_sequence"]
        stamp = datetime.now(UTC).isoformat()
        # Persist the entry and the pruning plan before any file is created or deleted,
        # so no journal file is ever unindexed and no deletion is ever unrecorded.
        index["operations"][operation] = {
            "sequence": sequence,
            "status": "open",
            "size": 0,
            "tool": tool[:40],
            "time": stamp[:40],
        }
        index["next_sequence"] = sequence + 1
        self._write_index(index)
        self._delete_pending()
        self._touched[operation] = (None, [])
        self.append(
            operation,
            {
                "event": "begin",
                "operation_id": operation,
                "sequence": sequence,
                "time": stamp,
                "tool": tool,
                "root": self.root.final,
                "root_id": list(self.root.identity),
            },
        )
        return operation

    def _header(self, path: Path) -> Record:
        try:
            with path.open("rb") as stream:
                line = stream.readline(16385)
            header = json.loads(line)
            if isinstance(header, dict):
                check(header)
            if (
                len(line) > 16384
                or not line.endswith(b"\n")
                or not isinstance(header, dict)
                or header.get("event") != "begin"
                or header.get("operation_id") != path.stem
                or type(header.get("sequence")) is not int
                or not 0 < header["sequence"] < 2**63
            ):
                raise ValueError("invalid header")
            return header
        except FormatRefused as exc:
            raise ToolError("workspace_unavailable", str(exc)) from exc
        except (ValueError, OSError) as exc:
            raise ToolError(
                "workspace_unavailable", "Undo journal header is corrupt; nothing changed"
            ) from exc

    def reserve(self, steps: list[Record]) -> None:
        """Budget both directions before the first filesystem effect; prune final history only."""
        self.prune()
        required = 2048
        for step in steps:
            durable = {k: v for k, v in step.items() if k != "payload"}
            # Intent + done + reverse intent + reverse done, including timestamps/indices.
            required += len(json.dumps(durable, ensure_ascii=True).encode())
            required += 2 * len(json.dumps([step["before"], step["after"]]).encode())
            required += 2048  # Generated folder fingerprint and all record envelopes.
        if required > MAX_OPERATION_BYTES or self._size() + required > MAX_JOURNAL_BYTES:
            raise ToolError(
                "workspace_limit", "Insufficient journal capacity for operation and undo"
            )

    def records(self, path: Path) -> list[Record]:
        self._verify_file(path)
        if path.stat().st_size > MAX_OPERATION_BYTES:
            raise ToolError("workspace_limit", "Operation journal exceeds 8 MiB")
        try:
            with path.open("rb") as stream:
                raw = stream.read(MAX_OPERATION_BYTES + 1)
            if not raw.endswith(b"\n"):
                raise ValueError("incomplete record")
            records = [json.loads(line) for line in raw.splitlines()]
            if not records or any(not isinstance(record, dict) for record in records):
                raise ValueError("invalid journal")
            for record in records:
                check(record)
            return records
        except FormatRefused as exc:
            raise ToolError("workspace_unavailable", str(exc)) from exc
        except (ValueError, OSError) as exc:
            raise ToolError(
                "workspace_unavailable", "Undo journal is corrupt or incomplete; nothing changed"
            ) from exc

    def rows(self) -> list[Record]:
        """Index rows only (no journal file is read), newest first, for the work view."""
        index = self._require_index()
        rows = sorted(index["operations"].values(), key=lambda e: e["sequence"], reverse=True)
        return [
            {
                "sequence": row["sequence"],
                "tool": row.get("tool", ""),
                "time": row.get("time", ""),
                "status": row["status"],
            }
            for row in rows
        ]

    def one(self, operation: str) -> tuple[str, list[Record]]:
        """One chosen operation (D155), with the same checks as `latest`."""
        entry = self._require_index()["operations"].get(operation)
        if entry is None:
            raise ToolError("workspace_not_found", "This change is no longer in the undo history")
        path = self.directory / (operation + ".jsonl")
        records = self.records(path)
        if self._header(path)["sequence"] != entry["sequence"]:
            raise ToolError("workspace_unavailable", "Undo journal index disagrees")
        if entry["status"] == "undone" or any(r.get("event") == "undone" for r in records):
            raise ToolError("workspace_already_undone", "This change was already undone")
        if records[0].get("root") != self.root.final or records[0].get("root_id") != list(
            self.root.identity
        ):
            raise ToolError("workspace_path_blocked", "This change belongs to another folder")
        return operation, records

    def latest(self) -> tuple[str, list[Record]]:
        index = self._require_index()
        candidates = sorted(
            (
                (entry["sequence"], operation)
                for operation, entry in index["operations"].items()
                if entry["status"] != "undone"
            ),
            reverse=True,
        )
        for sequence, operation in candidates:
            path = self.directory / (operation + ".jsonl")
            records = self.records(path)  # Full verification of every file undo reads.
            if self._header(path)["sequence"] != sequence:
                raise ToolError(
                    "workspace_unavailable", "Undo journal index disagrees; nothing changed"
                )
            if any(r.get("event") == "undone" for r in records):
                index["operations"][operation]["status"] = "undone"
                self._write_index(index)
                continue
            if records[0].get("root") != self.root.final or records[0].get("root_id") != list(
                self.root.identity
            ):
                raise ToolError(
                    "workspace_path_blocked", "Latest operation belongs to another write grant"
                )
            return operation, records
        if index["pruned_undoable"]:
            raise ToolError(
                "workspace_not_found",
                "The next operation to undo is no longer in history "
                f"({history_text(self.history)})",
            )
        raise ToolError("workspace_not_found", "No un-undone workspace operation")
