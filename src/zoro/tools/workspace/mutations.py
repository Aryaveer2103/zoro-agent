"""Worker preparation and execution for edit, ordered moves and exact shared undo."""

import asyncio
import base64
import codecs
import copy
import difflib
import json
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from zoro.contracts import Model
from zoro.platform import local_data
from zoro.product import DATA_FOLDER
from zoro.tools.base import ApprovalDisplay, ToolError, display_lines, whole
from zoro.tools.workspace import backend, mutation_io, windows
from zoro.tools.workspace.contracts import MAX_FILE_BYTES
from zoro.tools.workspace.journal import DEFAULT_HISTORY, Journal, Record, history_text
from zoro.tools.workspace.mutation_contracts import (
    MAX_TREE_ENTRIES,
    EditArgs,
    MutationResult,
    OrganiseArgs,
)
from zoro.tools.workspace.write_capability import WorkspaceWriteCapability

# D127 L1b: mutation_io and case folding on Windows (unchanged); posix_io, exact names on Linux.
io = backend.io()
_FOLD = backend.case_insensitive()


class _WorkResult(Model):
    value: Any


@dataclass
class PreparedMutation:
    tool: str
    display: ApprovalDisplay
    steps: list[Record]
    operation: str | None = None
    revision: str | None = None
    chosen: bool = False  # One operation of a task (D155) instead of the newest one.


def _key(path: str) -> str:
    return path.casefold() if _FOLD else path


def _equivalent(actual: Any, expected: Any) -> bool:
    """Only simulated directory mtimes affected by earlier approved steps are unknown."""
    if isinstance(actual, dict) and isinstance(expected, dict):
        return actual.keys() == expected.keys() and all(
            (key == "mtime" and (actual[key] is None or expected[key] is None))
            or _equivalent(actual[key], expected[key])
            for key in actual
        )
    return bool(actual == expected)


class _State:
    """Simulated path state for ordered chains and undo; never mutates the disk."""

    def __init__(self, root: backend.Root, flag: threading.Event):
        self.root, self.flag = root, flag
        self.values: dict[str, mutation_io.Fingerprint | None] = {}
        self.origins: dict[str, str] = {}
        self.paths: dict[str, str] = {}

    def get(self, path: str) -> mutation_io.Fingerprint | None:
        key = _key(path)
        if key not in self.values:
            self.paths[key] = path
            ancestors = [k for k in self.values if key.startswith(k + "/")]
            if ancestors:
                ancestor = max(ancestors, key=len)
                container = self.values[ancestor]
                relative = path[len(self.paths[ancestor]) + 1 :]
                entries = container.get("entries", {}) if container else {}
                names = [name for name in entries if _key(name) == _key(relative)]
                value = copy.deepcopy(entries[names[0]]) if names else None
                if value is not None and value["directory"]:
                    value["entries"] = {
                        name[len(relative) + 1 :]: copy.deepcopy(fp)
                        for name, fp in entries.items()
                        if _key(name).startswith(_key(relative) + "/")
                    }
                self.values[key] = value
                self.origins[key] = self.origins.get(ancestor, ancestor) + "/" + relative
                return value
            try:
                self.values[key] = io.object_fingerprint(self.root, path, self.flag)
            except ToolError as exc:
                if exc.code != "workspace_not_found":
                    raise
                self.values[key] = None
            self.origins[key] = path
            value = self.values[key]
            if value is not None and value["directory"]:
                # A parent may first be inspected after one of its children moved.
                # Overlay already simulated children on its still-unmodified disk snapshot.
                for child, child_value in list(self.values.items()):
                    if not child.startswith(key + "/"):
                        continue
                    relative = self.paths[child][len(path) + 1 :]
                    value["mtime"] = None
                    for name in list(value["entries"]):
                        if _key(name) == _key(relative) or _key(name).startswith(
                            _key(relative) + "/"
                        ):
                            del value["entries"][name]
                    if child_value is not None:
                        value["entries"][relative] = {
                            k: v for k, v in child_value.items() if k != "entries"
                        }
                        for name, fp in child_value.get("entries", {}).items():
                            value["entries"][relative + "/" + name] = copy.deepcopy(fp)
        return self.values[key]

    def moved(self, source: str, destination: str) -> None:
        source_key, destination_key = _key(source), _key(destination)
        value = copy.deepcopy(self.get(source))
        assert value is not None
        # Update cached ancestor snapshots, including their nested directory metadata.
        for key, container in self.values.items():
            if container is None or not container.get("directory") or "entries" not in container:
                continue
            for path, adding in ((source, False), (destination, True)):
                if not _key(path).startswith(key + "/"):
                    continue
                relative = path[len(key) + 1 :]
                container["mtime"] = None
                for name, fp in list(container["entries"].items()):
                    if _key(relative).startswith(_key(name) + "/") and fp["directory"]:
                        fp["mtime"] = None
                    if not adding and (
                        _key(name) == _key(relative) or _key(name).startswith(_key(relative) + "/")
                    ):
                        del container["entries"][name]
                if adding:
                    container["entries"][relative] = {
                        k: v for k, v in value.items() if k != "entries"
                    }
                    for name, fp in value.get("entries", {}).items():
                        container["entries"][relative + "/" + name] = copy.deepcopy(fp)
        descendants = [
            (key, fp, self.origins[key])
            for key, fp in self.values.items()
            if key.startswith(source_key + "/")
        ]
        self.values[destination_key] = value
        self.origins[destination_key] = self.origins[source_key]
        self.paths[destination_key] = destination
        self.values[_key(source)] = None
        for key, fp, origin in descendants:
            self.values[destination_key + key[len(source_key) :]] = fp
            self.origins[destination_key + key[len(source_key) :]] = origin
            self.paths[destination_key + key[len(source_key) :]] = (
                destination + self.paths[key][len(source) :]
            )
            self.values[key] = None

    def created(self, path: str) -> None:
        value: mutation_io.Fingerprint = {
            "size": 0,
            "mtime": None,
            "id": None,
            "directory": True,
            "entries": {},
            "created": path,
        }
        self.values[_key(path)] = value
        for key, container in self.values.items():
            if container and "entries" in container and _key(path).startswith(key + "/"):
                relative = path[len(self.paths[key]) + 1 :]
                container["entries"][relative] = {k: v for k, v in value.items() if k != "entries"}
                container["mtime"] = None

    def parent_identity(self, path: str) -> list[int] | None:
        key = _key(path)
        if key in self.values or any(key.startswith(k + "/") for k in self.values):
            value = self.get(path)
        else:
            value = io.directory_metadata(self.root, path, self.flag)
        return value["id"] if value is not None else None


def _marked(sign: str, text: str) -> str:
    if text.endswith(("\n", "\r")) or any(not ch.isprintable() and ch != "\n" for ch in text):
        return sign + json.dumps(text, ensure_ascii=True)
    return "\n".join(sign + line for line in text.splitlines() or [""])


class WorkspaceMutations:
    def __init__(
        self,
        writer: WorkspaceWriteCapability,
        data_dir: Path | None = None,
        *,
        undo_history: int = DEFAULT_HISTORY,
    ):
        self.writer = writer
        self.loop_thread = threading.get_ident()
        if data_dir is None:
            local = local_data()
            if not local:
                raise ToolError("workspace_unavailable", "Zoro data directory is unavailable")
            data_dir = Path(local) / DATA_FOLDER / "workspace-undo"
        self.journal: Journal = backend.journal_class()(
            data_dir, writer._read._owner.root, undo_history
        )

    @property
    def root(self) -> backend.Root:
        return self.writer._read._owner.root

    async def prepare(self, tool: str, args: Model) -> PreparedMutation:
        def work(flag: threading.Event) -> _WorkResult:
            if tool == "edit":
                assert isinstance(args, EditArgs)
                prepared = self._edit(args, flag)
            elif tool == "organise":
                assert isinstance(args, OrganiseArgs)
                prepared = self._organise(args, flag)
            else:
                prepared = self._undo(flag)
            return _WorkResult(value=prepared)

        result = await self.writer._read._work(work)
        assert isinstance(result.value, PreparedMutation)
        return result.value

    def _edit(self, args: EditArgs, flag: threading.Event) -> PreparedMutation:
        before, _ = io.read_file(self.root, args.path, flag)
        bom = before.startswith(codecs.BOM_UTF8)
        try:
            text = before[3 if bom else 0 :].decode("utf-8", "strict")
        except UnicodeError as exc:
            raise ToolError("workspace_encoding", "Edits require UTF-8 text") from exc
        if any(ord(char) < 32 and char not in "\t\n\r" for char in text):
            raise ToolError("workspace_encoding", "Binary/control content cannot be edited")
        newline = "\r\n" if "\r\n" in text else "\r" if "\r" in text else "\n"
        # Refuse mixed newlines rather than silently change an existing style.
        plain = text.replace("\r\n", "")
        if (newline == "\r\n" and ("\r" in plain or "\n" in plain)) or (
            newline == "\r" and "\n" in plain
        ):
            raise ToolError("workspace_encoding", "Mixed line endings require owner editing")
        spans: list[tuple[int, int, str]] = []
        for replacement in args.replacements:
            old, new = replacement.old, replacement.new
            start = text.find(old)
            if start < 0 or text.find(old, start + 1) >= 0:
                raise ToolError("workspace_replacement", "Each old text must match exactly once")
            end = start + len(old)
            if (start and text[start - 1 : start + 1] == "\r\n") or text[
                end - 1 : end + 1
            ] == "\r\n":
                raise ToolError("workspace_replacement", "Replacement would split CRLF")
            if any(ord(char) < 32 and char not in "\t\n\r" for char in new):
                raise ToolError("workspace_encoding", "Replacement inserts binary/control content")
            if any(start < end and start + len(old) > previous for previous, end, _ in spans):
                raise ToolError("workspace_replacement", "Replacements overlap")
            new = new.replace("\r\n", "\n").replace("\r", "\n").replace("\n", newline)
            spans.append((start, start + len(old), new))
        after = text
        for start, end, new in sorted(spans, reverse=True):
            after = after[:start] + new + after[end:]
        payload = (codecs.BOM_UTF8 if bom else b"") + after.encode("utf-8")
        if payload.startswith(codecs.BOM_UTF8) != bom:
            raise ToolError("workspace_encoding", "Replacement would change the file BOM")
        if len(payload) > MAX_FILE_BYTES:
            raise ToolError("workspace_limit", "Edited result exceeds 1 MiB")
        diff = list(
            difflib.unified_diff(
                display_lines(text),
                display_lines(after),
                fromfile=args.path,
                tofile=args.path,
                lineterm="",
            )
        )
        rows = diff[2:]  # After the two header rows; by place, as a changed line can look the same.
        plus = sum(row.startswith("+") for row in rows)
        minus = sum(row.startswith("-") for row in rows)
        try:
            details = whole("\n".join(diff))
        except ToolError:  # Very long lines: the replaced and the new text say it all.
            details = whole(
                "\n".join(
                    f"@@ at character {start} @@\n"
                    + "\n".join((_marked("-", text[start:end]), _marked("+", new)))
                    for start, end, new in sorted(spans)
                )
            )
        display = ApprovalDisplay(
            fields=(("Path", args.path), ("Changes", f"+{plus} / -{minus}")),
            consequence="Replaces this exact file version; undo retains the original bytes.",
            details=details,
        )
        step = {
            "kind": "edit",
            "before_path": args.path,
            "after_path": args.path,
            "before": io.content_fingerprint(before),
            "after": io.content_fingerprint(payload),
            "preimage": base64.b64encode(before).decode("ascii"),
            "payload": payload,
        }
        return PreparedMutation("edit", display, [step])

    def _organise(self, args: OrganiseArgs, flag: threading.Event) -> PreparedMutation:
        state = _State(self.root, flag)
        steps: list[Record] = []
        targets: set[str] = set()
        for move in args.moves:
            source, destination = move.source, move.destination
            windows.check_cancel(flag)
            if _key(destination) in targets:
                raise ToolError("workspace_plan", "Two moves target the same path")
            targets.add(_key(destination))
            identity = state.get(source)
            if identity is None:
                raise ToolError("workspace_not_found", "Plan source does not exist at this step")
            if state.get(destination) is not None:
                raise ToolError("workspace_already_exists", "Plan destination already exists")
            if identity["id"] is not None and identity["id"][0] != self.root.identity[0]:
                raise ToolError("workspace_path_blocked", "Cross-volume moves are refused")
            if (
                sum(len(v.get("entries", {})) for v in state.values.values() if v)
                > MAX_TREE_ENTRIES
            ):
                raise ToolError("workspace_limit", "Whole plan exceeds 10,000 tree entries")
            if identity["directory"]:
                if _key(destination).startswith(_key(source) + "/"):
                    raise ToolError("workspace_plan", "Cannot move a directory into itself")
            missing = []
            prefix = ""
            for part in destination.split("/")[:-1]:
                prefix = prefix + "/" + part if prefix else part
                existing = state.get(prefix)
                if existing is not None and not existing["directory"]:
                    raise ToolError("workspace_plan", "Destination parent is a planned file")
                if existing is None:
                    missing.append(prefix)
            for folder in missing:
                if state.get(folder) is None:
                    state.created(folder)
                    steps.append(
                        {
                            "kind": "mkdir",
                            "before_path": None,
                            "after_path": folder,
                            "before": None,
                            "after": None,
                        }
                    )
            # Existing parent files and aliases were refused by check_parents.
            steps.append(
                {
                    "kind": "move",
                    "before_path": source,
                    "after_path": destination,
                    "before": copy.deepcopy(identity),
                    "after": copy.deepcopy(identity),
                }
            )
            state.moved(source, destination)
        display = ApprovalDisplay(
            fields=(
                (
                    "Plan",
                    f"{len(args.moves)} moves; "
                    f"{sum(s['kind'] == 'mkdir' for s in steps)} new folders",
                ),
            ),
            consequence="Moves the full plan without overwrite; partial work can be undone.",
            details=tuple(f"{m.source} -> {m.destination}" for m in args.moves),
        )
        return PreparedMutation("organise", display, steps)

    def _applied(self, records: list[Record], flag: threading.Event) -> list[Record]:
        undone = {r["index"] for r in records if r["event"] == "undo_done"}
        reversing = {r["index"]: r for r in records if r["event"] == "undo_intent"}
        done = {r["index"]: r for r in records if r["event"] == "done"}
        applied = []
        for record in records:
            if record["event"] != "intent" or record["index"] in undone:
                continue
            index, step = record["index"], dict(record["step"])
            step["index"] = index
            # Undo may have completed its native write immediately before a crash.
            reversed_step = dict(step)
            if index in reversing:
                reversed_step["before"] = reversing[index]["after"]
            if index in reversing and self._matches(reversed_step, "before", flag):
                if step["kind"] == "edit" or not io.exists(self.root, step["after_path"], flag):
                    parents = step.get("parents", {})
                    if all(
                        io.directory_metadata(self.root, p, flag)["mtime"] == fp["mtime"]
                        for p, fp in parents.items()
                    ):
                        continue
                    step["recover_only"] = True
                    step["before"] = reversing[index]["after"]
                    applied.append(step)
                    continue
            if index in done:
                if step["kind"] == "mkdir":
                    step["after"] = done[index]["after"]
                applied.append(step)
            elif self._matches(step, "after", flag):
                applied.append(step)
            elif self._matches(step, "before", flag):
                continue
            else:
                raise ToolError(
                    "workspace_file_changed", f"Undo step {index} differs; nothing changed"
                )
        return applied

    def _matches(self, step: Record, side: str, flag: threading.Event) -> bool:
        path, expected = step[side + "_path"], step[side]
        if path is None:
            return not io.exists(self.root, step["after_path"], flag)
        if expected is None:
            # An unacknowledged mkdir cannot be attributed exactly after a crash.
            return False
        try:
            actual = (
                io.content_fingerprint(io.read_file(self.root, path, flag)[0])
                if step["kind"] == "edit"
                else io.object_fingerprint(self.root, path, flag)
            )
        except ToolError as exc:
            if exc.code == "workspace_not_found":
                return False
            raise
        return _equivalent(actual, expected)

    def _validate_undo(
        self, steps: list[Record], flag: threading.Event
    ) -> dict[int, mutation_io.Fingerprint]:
        state = _State(self.root, flag)
        expected_states: dict[int, mutation_io.Fingerprint] = {}
        for step in reversed(steps):
            index, kind = step["index"], step["kind"]
            if step.get("recover_only"):
                valid = self._matches(step, "before", flag)
            elif kind == "edit":
                valid = self._matches(step, "after", flag)
            elif kind == "move":
                current = state.get(step["after_path"])
                valid = (
                    _equivalent(current, step["after"]) and state.get(step["before_path"]) is None
                )
                if valid:
                    assert current is not None
                    expected_states[index] = copy.deepcopy(current)
                    state.moved(step["after_path"], step["before_path"])
            else:
                current = state.get(step["after_path"])
                valid = current is not None and current.get("id") == step["after"]["id"]
                # Nonempty owner folders are retained, never deleted.
            if not valid:
                raise ToolError(
                    "workspace_file_changed", f"Undo step {index} differs; nothing changed"
                )
            if kind in {"move", "mkdir"}:
                for folder, expected in step.get("parents", {}).items():
                    if state.parent_identity(folder) != expected["id"]:
                        raise ToolError(
                            "workspace_file_changed",
                            f"Undo step {index} parent differs; nothing changed",
                        )
        return expected_states

    async def undo_one(self, operation: str) -> MutationResult:
        """Take back one operation (D155). Same checks as any undo: a file that changed since
        then stops it before anything is written."""

        def work(flag: threading.Event) -> _WorkResult:
            return _WorkResult(value=self._undo(flag, operation))

        prepared = (await self.writer._read._work(work)).value
        assert isinstance(prepared, PreparedMutation)
        return await self.apply(prepared)

    def _undo(self, flag: threading.Event, chosen: str | None = None) -> PreparedMutation:
        with self.journal.locked():
            operation, records = (
                self.journal.latest() if chosen is None else self.journal.one(chosen)
            )
            steps = self._applied(records, flag)
            self._validate_undo(steps, flag)
            import hashlib

            revision = hashlib.sha256(repr(records).encode()).hexdigest()
            display = ApprovalDisplay(
                fields=(("Operation", operation), ("Steps", str(len(steps)))),
                consequence="Reverses exactly; changed files refuse; retains nonempty folders. "
                f"{history_text(self.journal.history)}.",
                details=tuple(
                    f"{s['kind']}: {s['after_path']} -> "
                    f"{s['before_path'] or '[remove only if empty]'}"
                    for s in reversed(steps)
                )[:500],
            )
            if len(steps) > 500:
                display = ApprovalDisplay(
                    fields=display.fields,
                    consequence=display.consequence,
                    details=display.details[:499]
                    + ("[undo step preview truncated; full step count above]",),
                )
            return PreparedMutation(
                "undo", display, steps, operation, revision, chosen=chosen is not None
            )

    async def history(self) -> list[Record]:
        """U.1 work view: the retained operations from the index, newest first (D71)."""

        def work(flag: threading.Event) -> _WorkResult:
            with self.journal.locked():
                return _WorkResult(value=self.journal.rows())

        result = await self.writer._read._work(work)
        assert isinstance(result.value, list)
        return result.value

    async def apply(self, prepared: PreparedMutation) -> MutationResult:
        cleanup: list[ToolError] = []

        def work(flag: threading.Event) -> MutationResult:
            try:
                with self.journal.locked():
                    return (
                        self._reverse(prepared, flag)
                        if prepared.tool == "undo"
                        else self._forward(prepared, flag)
                    )
            except ToolError as exc:
                if exc.code in {"workspace_cleanup_failed", "workspace_path_blocked"}:
                    self.writer._read._owner.closed = True
                if exc.code == "workspace_cleanup_failed":
                    cleanup.append(exc)
                raise

        try:
            return await self.writer._read._work(work)
        except asyncio.CancelledError:
            if cleanup:
                raise cleanup[0] from None
            raise

    def _forward(self, prepared: PreparedMutation, flag: threading.Event) -> MutationResult:
        # Stale edits refuse before starting any journaled filesystem step.
        if prepared.tool == "edit" and not self._matches(prepared.steps[0], "before", flag):
            raise ToolError("workspace_file_changed", "File changed since prepare; prepare again")
        self.journal.reserve(prepared.steps)
        operation = self.journal.begin(prepared.tool)
        applied = 0
        created: dict[str, mutation_io.Fingerprint] = {}

        def bind(value: Any) -> Any:
            if not isinstance(value, dict):
                return value
            result = {key: bind(item) for key, item in value.items() if key != "created"}
            if "created" in value:
                result["id"] = created[value["created"]]["id"]
            return result

        for index, step in enumerate(prepared.steps):
            windows.check_cancel(flag)
            durable = {k: v for k, v in step.items() if k != "payload"}
            try:
                # Revalidate this step before intent; the native move still enforces no-clobber.
                if step["kind"] == "move":
                    bound = dict(step)
                    bound["before"] = bind(step["before"])
                    if not self._matches(bound, "before", flag):
                        raise ToolError("workspace_file_changed", f"Step {index} source changed")
                    if io.exists(self.root, step["after_path"], flag):
                        raise ToolError(
                            "workspace_already_exists", "Name clash; stop and ask for a new plan"
                        )
                    # Materialise simulated directory metadata after earlier steps.
                    actual = io.object_fingerprint(self.root, step["before_path"], flag)
                    durable["before"] = durable["after"] = actual
                    durable["parents"] = io.parent_times(
                        self.root, step["before_path"], step["after_path"], flag
                    )
                elif step["kind"] == "mkdir":
                    folder = step["after_path"].rpartition("/")[0] or "."
                    durable["parents"] = {folder: io.directory_metadata(self.root, folder, flag)}
                self.journal.append(operation, {"event": "intent", "index": index, "step": durable})
                if step["kind"] == "edit":
                    io.replace_file(
                        self.root, step["after_path"], step["payload"], step["before"], flag
                    )
                    after = durable["after"]
                elif step["kind"] == "move":
                    io.move(self.root, step["before_path"], step["after_path"], flag)
                    after = durable["after"]
                else:
                    after = io.mkdir(self.root, step["after_path"], flag)
                    created[step["after_path"]] = after
                applied += 1
                self.journal.append(operation, {"event": "done", "index": index, "after": after})
            except (ToolError, OSError) as exc:
                if isinstance(exc, ToolError) and exc.code in {
                    "workspace_cleanup_failed",
                    "workspace_path_blocked",
                }:
                    self.writer._read._owner.closed = True
                message = (
                    str(exc) if isinstance(exc, ToolError) else "Filesystem step failed (OSError)"
                )
                return MutationResult(
                    operation_id=operation,
                    status="partial",
                    applied_steps=applied,
                    undo_available=True,
                    message=f"Stopped at step {index}: {message[:350]}; "
                    "approve workspace.undo to reverse applied steps",
                )
        self.journal.append(operation, {"event": "complete"})
        return MutationResult(
            operation_id=operation,
            status="applied",
            applied_steps=applied,
            undo_available=True,
            message="Done: every step of the approved plan was applied and confirmed on disk. "
            "This result is the evidence; there is no need to list the files again.",
        )

    def _reverse(self, prepared: PreparedMutation, flag: threading.Event) -> MutationResult:
        import hashlib

        operation, records = (
            self.journal.one(prepared.operation)
            if prepared.chosen and prepared.operation is not None
            else self.journal.latest()
        )
        if (
            operation != prepared.operation
            or hashlib.sha256(repr(records).encode()).hexdigest() != prepared.revision
        ):
            raise ToolError("workspace_file_changed", "Undo journal changed since prepare")
        expected_states = self._validate_undo(prepared.steps, flag)
        applied = 0
        for step in reversed(prepared.steps):
            index = step["index"]
            undo_before, undo_after = step["after"], step["before"]
            if step["kind"] == "move":
                path = step["before_path"] if step.get("recover_only") else step["after_path"]
                actual = io.object_fingerprint(self.root, path, flag)
                expected = step["before"] if step.get("recover_only") else expected_states[index]
                if not _equivalent(actual, expected):
                    raise ToolError("workspace_file_changed", f"Undo step {index} differs; stopped")
                undo_before = undo_after = actual
            self.journal.append(
                operation,
                {
                    "event": "undo_intent",
                    "index": index,
                    "before_path": step["before_path"]
                    if step.get("recover_only")
                    else step["after_path"],
                    "after_path": step["before_path"],
                    "before": undo_before,
                    "after": undo_after,
                    "parents": step.get("parents", {}),
                    "metadata_only": bool(step.get("recover_only")),
                },
            )
            windows.check_cancel(flag)
            if step["kind"] == "edit":
                io.replace_file(
                    self.root,
                    step["before_path"],
                    base64.b64decode(step["preimage"]),
                    step["after"],
                    flag,
                )
            elif step["kind"] == "move":
                if not step.get("recover_only"):
                    io.move(self.root, step["after_path"], step["before_path"], flag)
                io.restore_parent_times(self.root, step.get("parents", {}), flag)
            else:
                removed = bool(step.get("recover_only")) or io.remove_empty(
                    self.root, step["after_path"], step["after"]["id"], flag
                )
                if removed:
                    io.restore_parent_times(self.root, step.get("parents", {}), flag)
            applied += 1
            self.journal.append(operation, {"event": "undo_done", "index": index})
        self.journal.append(operation, {"event": "undone"})
        return MutationResult(
            operation_id=operation,
            status="undone",
            applied_steps=applied,
            undo_available=False,
            message="Operation undone; retained nonempty owner folders",
        )
