"""7.2 The action journal (D100): what a restart may know about a write, and what it must ask.

A run that proposes a write gets a small append-only file of JSON lines (the 2.2 patterns: write
ahead, flush and fsync every record, bounded, no silent recovery from damage). The order is the
contract:

    prepared  -> the call was built (best effort, queued; losing it only loses a convenience)
    intent    -> written and fsynced BEFORE the effect; if it cannot be saved, no write runs
    done      -> after the effect (if this is lost the step is "uncertain", never "done")

So after any kill the file says exactly one of: never started (`pending`), maybe started
(`uncertain`: intent without done), or finished (`done`). A torn last line is ignored because the
step that line belongs to had not started (an intent is written whole before its effect) or had
finished without being recorded (then it is uncertain). Damage anywhere else is reported, never
repaired. Nothing here executes anything or grants anything: a pending step is only a recorded
call that a resume run may propose again, through the normal approval path (7.2, resume.py).

What is kept: for a redoable tool its exact arguments (bounded, checked for secrets); for a
click or a choice the target's role and name and the page it was on, never an element ID; for
everything else only a description. Typed text and anything that looks like a password, a code, a
card number or a key is never written (rule 21).

Disk work runs on one worker thread; the event loop only awaits.
"""

import asyncio
import contextlib
import json
import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from zoro.agent.state import AgentState
from zoro.autonomy.files import Busy, Closed, Worker
from zoro.memory import privacy
from zoro.policy.approvals import resolve_target
from zoro.policy.risk import ActionRisk
from zoro.telemetry import event
from zoro.tools.base import PreparedCall, ToolCall, ToolError
from zoro.tools.registry import ToolRegistry

RUN_ID = re.compile(r"[0-9a-f]{32}")
MAX_FILES = 64
MAX_BYTES = 256 * 1024
MAX_RECORDS = 400
MAX_ARGS_BYTES = 64 * 1024
GOAL_CHARS = 500
WHOLE_GOAL = 20_000  # What a continued task works on; the short one is only shown.
_EVENTS = frozenset(
    {
        "begin",
        "prepared",
        "intent",
        "done",
        "failed",
        "cancelled",
        "resolved",
        "dropped",
        "resume",
        "end",
    }
)
_REDOABLE = frozenset({"workspace.create", "workspace.edit", "workspace.organise"})
_BY_TARGET = frozenset({"browser.click", "browser.select"})
Hook = Callable[[str], str | None]


class JournalError(Exception):
    """Base for every refusal here. Messages are fixed text, never file contents."""


class JournalCorrupt(JournalError):
    """A file that cannot be read as a journal. It is left exactly as it is."""


class JournalRefused(JournalError):
    """A request that makes no sense (a bad ID, a step that is not in that state)."""


class JournalUnavailable(JournalError):
    """The journal could not be written, so a write must not run."""


class CrashRequested(BaseException):
    """Raised by a test hook after a torn write; never caught by `except Exception`."""


@dataclass(frozen=True)
class ActionView:
    id: str
    tool: str
    risk: str
    summary: str
    state: str  # pending | uncertain | done | dropped
    resumable: bool
    why: str | None
    target: dict[str, str] | None
    page: str | None
    args: dict[str, Any] | None
    attempts: int
    last_call: str


@dataclass(frozen=True)
class RunView:
    run_id: str
    goal: str
    project_id: str | None
    origin: str
    started: str
    ended: bool
    resumed: bool
    actions: tuple[ActionView, ...] = ()
    damaged: str | None = None
    torn: bool = False
    whole: str = ""  # The goal as it was given, without secrets; empty when it was too long.

    @property
    def attention(self) -> bool:
        return any(a.state in ("pending", "uncertain") for a in self.actions)

    @property
    def keep(self) -> bool:
        """Whether an ended task's file must stay (D104): a step that may have happened is kept
        until the person answers, however the task ended; a failed or cancelled task is not
        proof that nothing happened. A resumed task also stays while steps are pending."""
        if any(a.state == "uncertain" for a in self.actions):
            return True
        return self.resumed and self.attention

    @property
    def status(self) -> str:
        if self.damaged is not None:
            return "damaged"
        if any(a.state == "uncertain" for a in self.actions):
            return "needs_decision"
        pending = [a for a in self.actions if a.state == "pending"]
        if any(a.resumable for a in pending):
            return "ready"
        return "cannot_redo" if pending else "nothing_left"


# ------------------------------------------------------------------ reading and folding


def _clean_id(value: object, what: str) -> str:
    if not isinstance(value, str) or not 1 <= len(value) <= 64 or not value.isprintable():
        raise JournalCorrupt(f"A journal record has a bad {what}")
    return value


def read_records(path: Path) -> tuple[list[dict[str, Any]], bool]:
    """The records of one file, and whether a torn last line was ignored."""
    if path.stat().st_size > MAX_BYTES:
        raise JournalCorrupt("The file is larger than a journal ever is")
    raw = path.read_bytes()
    lines = raw.split(b"\n")
    torn = lines[-1] != b""
    lines = lines[:-1]  # Either the empty text after the last newline, or a torn partial line.
    records: list[dict[str, Any]] = []
    for number, line in enumerate(lines, start=1):
        try:
            record = json.loads(line)
        except (ValueError, RecursionError) as exc:
            raise JournalCorrupt(f"Record {number} is not readable") from exc
        if not isinstance(record, dict):
            raise JournalCorrupt(f"Record {number} is not a record")
        from zoro.storage import check

        check(record, native="v")
        records.append(record)
    if len(records) > MAX_RECORDS:
        raise JournalCorrupt("The file holds more records than a journal ever does")
    return records, torn


def fold(records: list[dict[str, Any]], torn: bool = False) -> RunView:
    """The one meaning of a record stream; anything that does not fit is damage."""
    from zoro.storage import check

    for row in records:
        check(row, native="v")
    if not records or records[0].get("e") != "begin":
        raise JournalCorrupt("The journal does not start with its first record")
    head = records[0]
    run = head.get("run")
    if not isinstance(run, str) or not RUN_ID.fullmatch(run):
        raise JournalCorrupt("The journal names no valid task")
    steps: dict[str, dict[str, Any]] = {}
    ended = resumed = False
    for record in records[1:]:
        kind = record.get("e")
        if kind not in _EVENTS or kind == "begin":
            raise JournalCorrupt("A record is of a kind the journal does not have")
        if kind == "resume":
            resumed, ended = True, False
            continue
        if kind == "end":
            ended = True
            continue
        action = _clean_id(record.get("a"), "step")
        if kind == "prepared":
            call = _clean_id(record.get("c"), "call")
            step = steps.get(action)
            if step is None:
                steps[action] = {
                    "record": record,
                    "state": "pending",
                    "intent": False,
                    "attempts": 1,
                    "call": call,
                }
            else:
                step["attempts"] += 1
                step["call"] = call
            continue
        step = steps.get(action)
        if step is None:
            raise JournalCorrupt("A record is about a step that was never recorded")
        state = step["state"]
        if kind == "intent":
            if state == "done":
                raise JournalCorrupt("A step is recorded as run twice")
            step["state"], step["intent"] = "uncertain", True
        elif kind in ("done", "failed", "cancelled"):
            if not step["intent"]:
                raise JournalCorrupt("A step ended without ever starting")
            if state not in ("uncertain", "done"):
                raise JournalCorrupt("A step ended out of order")
            if kind == "done":
                step["state"] = "done"
            elif state != "done":
                step["state"] = "uncertain"
        elif kind == "resolved":
            choice = record.get("choice")
            if choice not in ("done", "not_done") or state != "uncertain":
                raise JournalCorrupt("A step was resolved out of order")
            step["state"], step["intent"] = (
                ("done", True) if choice == "done" else ("pending", False)
            )
        elif kind == "dropped":
            step["state"] = "dropped"
    views = tuple(_action_view(action, step) for action, step in steps.items())
    goal = head.get("goal")
    return RunView(
        run_id=run,
        goal=goal if isinstance(goal, str) else "",
        project_id=head.get("project") if isinstance(head.get("project"), str) else None,
        origin=str(head.get("origin", "task"))[:20],
        started=str(head.get("t", ""))[:40],
        ended=ended,
        resumed=resumed,
        actions=views,
        torn=torn,
        whole=whole if isinstance(whole := head.get("whole"), str) else "",
    )


def _action_view(action: str, step: dict[str, Any]) -> ActionView:
    record = step["record"]
    target = record.get("target")
    args = record.get("args")
    return ActionView(
        id=action,
        tool=str(record.get("tool", ""))[:100],
        risk=str(record.get("risk", ""))[:40],
        summary=str(record.get("summary", ""))[:600],
        state=step["state"],
        resumable=bool(record.get("resumable")) and isinstance(args, dict),
        why=str(record["why"])[:200] if isinstance(record.get("why"), str) else None,
        target=(
            {"role": str(target.get("role", ""))[:40], "name": str(target.get("name", ""))[:120]}
            if isinstance(target, dict)
            else None
        ),
        page=str(record["page"])[:300] if isinstance(record.get("page"), str) else None,
        args=args if isinstance(args, dict) else None,
        attempts=step["attempts"],
        last_call=step["call"],
    )


# ------------------------------------------------------------------ what is stored of a call


def storable(
    tool: str, arguments: dict[str, Any], target: dict[str, str] | None
) -> tuple[dict[str, Any] | None, bool, str | None]:
    """(arguments to keep, redoable, why not). Never raises."""
    if tool in _REDOABLE:
        stored: dict[str, Any] = dict(arguments)
    elif tool in _BY_TARGET:
        if target is None:
            return None, False, "I can't tell which element it was"
        stored = {"label": arguments["label"]} if tool == "browser.select" else {}
        if tool == "browser.select" and not isinstance(arguments.get("label"), str):
            return None, False, "The choice is not readable"
    else:
        return None, False, "I can't redo this kind of step after a restart"
    try:
        text = json.dumps(stored, ensure_ascii=True, separators=(",", ":"))
    except (TypeError, ValueError):
        return None, False, "The step is not readable"
    if len(text) > MAX_ARGS_BYTES:
        return None, False, "The step is too large to keep"
    if privacy.forbidden_reason(text):
        return None, False, "It holds something I don't keep (a password, code, card or key)"
    return stored, True, None


def page_of(state: AgentState) -> str | None:
    """Origin and path of the newest page the browser reported (no query, no credentials)."""
    for observation in reversed(state.observations):
        if observation.tool.startswith("browser."):
            url = (observation.data or {}).get("url")
            if isinstance(url, str):
                return privacy.safe_url(url) or None
    return None


def _stamp() -> str:
    return datetime.now(UTC).isoformat()[:40]


# ------------------------------------------------------------------ the store


class ActionJournal:
    """The folder of run files and the one thread that writes them."""

    def __init__(self, directory: Path, *, hook: Hook | None = None):
        self.directory = directory
        self.hook = hook
        self._worker = Worker("zoro-journal")

    @property
    def closed(self) -> bool:
        return self._worker.closed

    @property
    def worker_alive(self) -> bool:
        return self._worker.alive

    def at(self, point: str) -> str | None:
        return self.hook(point) if self.hook is not None else None

    async def call[T](self, job: Callable[[], T]) -> T:
        try:
            return await self._worker.call(job)
        except Closed:
            raise JournalRefused("The journal is closed") from None
        except Busy:
            raise JournalUnavailable("The journal is busy") from None

    def enqueue(self, job: Callable[[], Any], on_error: Callable[[BaseException], None]) -> None:
        """Fire and forget, in order with every `call`. A job that fails reports to on_error."""
        self._worker.enqueue(job, on_error)

    def abandon(self) -> None:
        """Stop at once and drop every queued job, as a killed process would. For crash tests
        only: the host never calls this."""
        self._worker.abandon()

    async def close(self) -> None:
        """Drain what was accepted, then stop the thread. Never writes an end record."""
        await self._worker.close()

    # files

    def path(self, run_id: str) -> Path:
        if not isinstance(run_id, str) or not RUN_ID.fullmatch(run_id):
            raise JournalRefused("That is not a task ID")
        return self.directory / f"{run_id}.jsonl"

    def _files(self) -> list[Path]:
        if not self.directory.is_dir():
            return []
        found: list[Path] = []
        with os.scandir(self.directory) as entries:
            for entry in entries:
                stem, dot, suffix = entry.name.rpartition(".")
                if dot and suffix == "jsonl" and RUN_ID.fullmatch(stem):
                    if entry.is_file(follow_symlinks=False):
                        found.append(Path(entry.path))
        return sorted(found, key=lambda p: p.name)

    def _read(self, path: Path) -> RunView:
        from zoro.storage import FormatRefused

        try:
            records, torn = read_records(path)
        except FormatRefused as exc:
            raise JournalCorrupt(str(exc)) from exc
        view = fold(records, torn)
        if view.run_id != path.stem:
            raise JournalCorrupt("The file name and its task disagree")
        return view

    # api

    async def open_run(
        self, state: AgentState, *, origin: str = "task", project_id: str | None = None
    ) -> "RunJournal":
        goal = privacy.clip(privacy.redact(privacy.one_line(state.goal))[0], GOAL_CHARS)
        run = RunJournal(self, state.task_id, state.task_id, goal, project_id, origin)
        whole = privacy.redact(state.goal)[0]
        run.whole = whole if len(whole) <= WHOLE_GOAL else ""
        return run

    async def resume_run(self, run_id: str, state: AgentState) -> "RunJournal":
        """Append to an unfinished task's own file; the new run proposes its steps again."""
        path = self.path(run_id)

        def mark() -> RunView:
            view = self._read(path)
            line = {"e": "resume", "t": _stamp(), "run": state.task_id}
            RunJournal._write(self, path, [line], first=False)
            return view

        view = await self.call(mark)
        return RunJournal(self, run_id, state.task_id, view.goal, view.project_id, "resume", True)

    async def load(self, run_id: str) -> RunView:
        path = self.path(run_id)

        def read() -> RunView:
            try:
                return self._read(path)
            except FileNotFoundError:
                raise JournalRefused("There is no such unfinished task") from None
            except OSError as exc:
                raise JournalCorrupt("The file could not be read") from exc

        return await self.call(read)

    async def list_unfinished(self) -> list[RunView]:
        """Tasks that need a person: no end record, a step that may have happened, or a resumed
        task with steps still open. Damaged files are listed as damaged (and never touched)."""

        def scan() -> list[RunView]:
            rows: list[RunView] = []
            for path in self._files():
                try:
                    view = self._read(path)
                except (JournalCorrupt, OSError) as exc:
                    reason = str(exc) if isinstance(exc, JournalCorrupt) else "It could not be read"
                    rows.append(
                        RunView(path.stem, "", None, "task", "", False, False, damaged=reason)
                    )
                    continue
                if view.ended and not view.keep:
                    with contextlib.suppress(OSError):
                        path.unlink()  # A finished task's file has no use; try again next time.
                    continue
                rows.append(view)
            return sorted(rows, key=lambda v: (v.started, v.run_id))

        return await self.call(scan)

    async def resolve(self, run_id: str, action: str, choice: str) -> None:
        """The person says what happened to an uncertain step: `done` or `not_done`."""
        if choice not in ("done", "not_done"):
            raise JournalRefused("The answer must be done or not done")
        path = self.path(run_id)

        def write() -> None:
            view = self._read(path)
            step = next((a for a in view.actions if a.id == action), None)
            if step is None:
                raise JournalCorrupt("There is no such step")
            if step.state != "uncertain":
                raise JournalRefused("That step is not waiting for an answer")
            RunJournal._write(
                self, path, [{"e": "resolved", "t": _stamp(), "a": action, "choice": choice}]
            )

        await self.call(write)

    async def drop(self, run_id: str, action: str) -> None:
        """The person (or a declined card) gives up on a step; it will not be proposed again."""
        path = self.path(run_id)

        def write() -> None:
            view = self._read(path)
            if not any(a.id == action for a in view.actions):
                raise JournalCorrupt("There is no such step")
            RunJournal._write(self, path, [{"e": "dropped", "t": _stamp(), "a": action}])

        await self.call(write)

    async def discard(self, run_id: str) -> None:
        path = self.path(run_id)

        def remove() -> None:
            try:
                path.unlink()
            except FileNotFoundError:
                raise JournalRefused("There is no such unfinished task") from None

        await self.call(remove)

    async def wipe(self) -> int:
        """Delete every journal file (the person's wipe, rule 20). Returns how many."""

        def remove() -> int:
            count = 0
            for path in self._files():
                path.unlink()
                count += 1
            return count

        return await self.call(remove)


# ------------------------------------------------------------------ one run


class RunJournal:
    def __init__(
        self,
        store: ActionJournal,
        file_id: str,
        task_id: str,
        goal: str,
        project_id: str | None,
        origin: str,
        begun: bool = False,
    ):
        self.store = store
        self.file_id = file_id
        self.task_id = task_id
        self._goal, self._project, self._origin = goal, project_id, origin
        self._begun = begun
        self.whole = ""
        self._broken: BaseException | None = None
        self._expected: str | None = None
        self.links: dict[str, str] = {}  # call ID -> the recorded step it re-prepares

    # hooks for the crash tests

    def at(self, point: str) -> None:
        self.store.at(point)

    # which step a call is for

    def expect(self, action: str) -> None:
        """A resume run says the next write it proposes re-prepares this recorded step."""
        self._expected = action

    def take_action(self, call_id: str) -> str:
        action, self._expected = self._expected or call_id, None
        if len(self.links) < MAX_RECORDS:
            self.links[call_id] = action
        return action

    # writing (worker thread)

    @staticmethod
    def _write(
        store: ActionJournal, path: Path, records: list[dict[str, Any]], *, first: bool = False
    ) -> None:
        from zoro.storage import before_write, record

        before_write(path, lines=True, limit=MAX_BYTES)
        store.directory.mkdir(parents=True, exist_ok=True)
        if first and not path.exists():
            existing = [p for p in store._files() if p != path]
            if len(existing) >= MAX_FILES:
                raise JournalUnavailable("Too many unfinished tasks are kept")
        elif path.exists():
            RunJournal._repair_tail(path)
        data = b"".join(
            (json.dumps(record(r), ensure_ascii=True, separators=(",", ":")) + "\n").encode()
            for r in records
        )
        size = path.stat().st_size if path.exists() else 0
        if size + len(data) > MAX_BYTES:
            raise JournalUnavailable("This task's journal is full")
        kind = records[-1]["e"]
        torn = store.at(f"write:{kind}") == "torn"
        with path.open("ab") as stream:
            if torn:
                stream.write(data[: max(1, len(data) // 2)])
                stream.flush()
                os.fsync(stream.fileno())
                raise CrashRequested("torn write")
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())

    @staticmethod
    def _repair_tail(path: Path) -> None:
        """Cut a torn last line (no newline) so new records start on a clean line. The cut part
        belongs to a record whose effect had not started, or is already unknowable."""
        with path.open("rb+") as stream:
            raw = stream.read()
            if raw and not raw.endswith(b"\n"):
                keep = raw.rfind(b"\n") + 1
                stream.truncate(keep)
                stream.flush()
                os.fsync(stream.fileno())

    def _append(self, records: list[dict[str, Any]]) -> None:
        if self._broken is not None:
            raise JournalUnavailable("The journal already failed for this task")
        path = self.store.path(self.file_id)
        first = not self._begun
        if first:
            head = {
                "e": "begin",
                "t": _stamp(),
                "run": self.file_id,
                "goal": self._goal,
                "whole": self.whole,
                "project": self._project,
                "origin": self._origin,
                "v": 1,
            }
            records = [head, *records]
        try:
            RunJournal._write(self.store, path, records, first=first)
        except JournalUnavailable as exc:
            self._broken = exc
            raise
        except OSError as exc:
            self._broken = exc
            raise JournalUnavailable("The journal could not be written") from exc
        self._begun = True

    def _failed(self, exc: BaseException) -> None:
        if self._broken is None:
            self._broken = exc
        event("journal_problem", task_id=self.task_id, reason=type(exc).__name__)

    # called on the loop

    def note_prepared(
        self,
        action: str,
        call: ToolCall,
        risk: ActionRisk,
        target: dict[str, str] | None,
        page: str | None,
    ) -> None:
        """Best effort and ordered before every later record: nothing here is awaited."""
        arguments = dict(call.arguments)
        call_id = call.id

        def job() -> None:
            args, resumable, why = storable(call.name, arguments, target)
            summary = privacy.safe_arguments(
                call.name, arguments, target["name"] if target else None
            )
            self._append(
                [
                    {
                        "e": "prepared",
                        "t": _stamp(),
                        "a": action,
                        "c": call_id,
                        "tool": call.name,
                        "risk": str(risk.value),
                        "args": args,
                        "resumable": resumable,
                        "why": why,
                        "target": target,
                        "page": page,
                        "summary": summary,
                    }
                ]
            )

        self.store.at("before_prepared")
        self.store.enqueue(job, self._failed)

    async def intent(self, action: str, call_id: str) -> None:
        """Durable before the effect. Raises JournalUnavailable if it could not be saved."""
        self.at("before_intent")
        await self.store.call(
            lambda: self._append([{"e": "intent", "t": _stamp(), "a": action, "c": call_id}])
        )
        self.at("after_intent")

    async def outcome(self, kind: str, action: str, call_id: str, code: str | None = None) -> None:
        record: dict[str, Any] = {"e": kind, "t": _stamp(), "a": action, "c": call_id}
        if code is not None:
            record["code"] = code[:60]
        await self.store.call(lambda: self._append([record]))
        if kind == "done":
            self.at("after_done")

    async def dropped(self, action: str) -> None:
        await self.store.call(lambda: self._append([{"e": "dropped", "t": _stamp(), "a": action}]))

    async def end(self, status: object) -> None:
        """The run is over. Its file goes unless a step may have happened (uncertain) or a
        resumed task still has steps left (`RunView.keep`)."""
        self.at("before_end")

        def finish() -> None:
            path = self.store.path(self.file_id)
            if not self._begun or not path.exists():
                return
            self._append([{"e": "end", "t": _stamp(), "status": str(status)[:20]}])
            view = self.store._read(path)
            if not view.keep:
                path.unlink()

        await self.store.call(finish)
        self.at("after_end")


# ------------------------------------------------------------------ the registry view


class JournaledRegistry(ToolRegistry):
    """Writes the journal around every non-read call. Reads pass through untouched, so a run that
    only reads leaves no file."""

    def __init__(self, inner: ToolRegistry, run: RunJournal, state: AgentState):
        super().__init__()
        self._inner, self._run, self._state = inner, run, state

    def register(self, tool: Any) -> None:
        raise ValueError("A journaled registry is a view of another registry")

    def specs(self) -> list[Any]:
        return self._inner.specs()

    def prepare(self, call: ToolCall) -> PreparedCall:
        prepared = self._inner.prepare(call)
        if prepared.spec.risk == ActionRisk.READ:
            return prepared
        run, state = self._run, self._state
        action = run.take_action(call.id)
        found = resolve_target(call, state.observations)
        target = {"role": found.role, "name": found.name} if found is not None else None
        run.note_prepared(action, call, prepared.spec.risk, target, page_of(state))

        async def execute() -> Any:
            try:
                await run.intent(action, call.id)
            except JournalError as exc:
                raise ToolError(
                    "journal_unavailable",
                    "The action journal could not be saved, so this step did not run",
                ) from exc
            try:
                result = await prepared.execute()
            except asyncio.CancelledError:
                with contextlib.suppress(Exception):
                    await asyncio.shield(run.outcome("cancelled", action, call.id))
                raise
            except Exception as exc:
                code = exc.code if isinstance(exc, ToolError) else "tool_execution_error"
                with contextlib.suppress(Exception):
                    await run.outcome("failed", action, call.id, code)
                raise
            run.at("after_effect")
            try:
                await run.outcome("done", action, call.id)
            except JournalError:
                # The effect happened. The step stays "uncertain" in the file, which is safe; the
                # run is not told the step failed.
                event("journal_problem", task_id=state.task_id, reason="done_not_saved")
            return result

        return PreparedCall(prepared.spec, execute, prepared.approval_display)
