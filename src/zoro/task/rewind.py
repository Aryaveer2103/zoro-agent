"""Rewind (D155): take back every file change of one task, newest first, and name the rest.

Pressing the button is the person's decision; the model has no way to call this. A file that
changed since the task stays as it is and is named. Nothing is deleted for good: what a task had
created is moved into Zoro's own folder for that task."""

import hashlib
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from zoro.agent.state import AgentState, ToolRecord
from zoro.policy.approvals import resolve_target
from zoro.storage import read_document, write_document
from zoro.task.shadow import AVAILABLE, Shadow, ShadowError, Tree, take_back
from zoro.tools.base import ToolError

CREATED = frozenset({"workspace.create", "documents.create"})
OPERATIONS = frozenset({"workspace.edit", "workspace.organise"})
REHEARSED = "rehearsal.apply"
SHELL = frozenset({"execution.shell", "execution.python"})
ON_THE_COPY = ("workspace.", "documents.", "execution.")  # In a rehearsal these are practice.
# Writes that leave nothing behind outside Zoro's own folder.
_HARMLESS = frozenset({"browser.screenshot", "workspace.undo"})
_TASK_ID = re.compile(r"[0-9a-f]{32}")


@dataclass
class Rewound:
    done: list[str] = field(default_factory=list)
    left: list[str] = field(default_factory=list)
    never: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Step:
    call_id: str
    tool: str
    words: str
    data: dict[str, Any]


def task_store(folder: Path, task_id: str) -> Path:
    if not _TASK_ID.fullmatch(task_id):
        raise ShadowError("Unknown task")
    return folder / "rewind" / task_id


def plan(
    state: AgentState, reads: Callable[[str], bool], shell_kept: bool = False
) -> tuple[list[Step], list[str]]:
    """(what Rewind can try, newest first; what it can never take back, in words)."""
    seen = {o.call_id: o.data for o in state.observations if o.data is not None}
    can: list[Step] = []
    never: list[str] = []
    for index, record in enumerate(state.tool_calls):
        name = record.call.name
        if reads(name) or name in _HARMLESS or record.status in ("denied", "blocked", "requested"):
            continue
        if record.status in ("awaiting_approval", "approval_failed"):
            continue
        data, words = seen.get(record.call.id), describe(state, index)
        if record.status != "succeeded":
            never.append(f"{words}: this step did not end cleanly, so please look yourself")
        elif data is not None and (_can(name, data) or (shell_kept and name in SHELL)):
            can.append(Step(record.call.id, name, words, data))
        else:
            never.append(words)
    return can[::-1], never


def _can(name: str, data: dict[str, Any]) -> bool:
    if name in CREATED:
        return AVAILABLE
    if name in OPERATIONS:
        return isinstance(data.get("operation_id"), str)
    return name == REHEARSED


def describe(state: AgentState, index: int) -> str:
    """One finished or attempted change in plain words, on one short line: a path or a name that a
    model or another program gave can hold anything, also commands for a terminal."""
    words = _described(state, index)
    return "".join(c if c.isprintable() else "\ufffd" for c in words[:300])


def _described(state: AgentState, index: int) -> str:
    """Page text appears only in quotes."""
    record: ToolRecord = state.tool_calls[index]
    name, given = record.call.name, record.call.arguments
    path = given.get("path")
    if name in CREATED:
        return f"Created {path}"
    if name == "workspace.edit":
        return f"Edited {path}"
    if name == "workspace.organise":
        moves = given.get("moves")
        count = len(moves) if isinstance(moves, list) else 0
        return f"Moved or renamed {count} item{'' if count == 1 else 's'}"
    if name == REHEARSED:
        return f"Applied the rehearsed changes to {given.get('files', 'your')} files"
    if name in SHELL:
        return "Ran a program in the isolated folder"
    if name == "browser.upload":
        return f"Sent the file {path} to a website"
    if name.startswith("browser."):
        target = resolve_target(record.call, state.observations)
        verb = {"browser.type": "Typed into", "browser.select": "Chose an option in"}.get(
            name, "Downloaded a file with" if name == "browser.download" else "Clicked"
        )
        if target is None:
            return f"{verb} something on a web page"
        return f"{verb} “{target.name[:60]}” on {target.origin or 'an unknown site'}"
    if name == "desktop.steps":
        data = next((o.data for o in state.observations if o.call_id == record.call.id), None)
        ran = f": {data.get('ran')} of {data.get('of')} steps" if data else ""
        return f"Used a desktop app{ran}"
    if name.startswith("desktop."):
        return f"Used a desktop app ({name.removeprefix('desktop.')})"
    if name == "clipboard.write":
        return "Replaced your clipboard"
    return f"Used {name}"


async def rewind(
    state: AgentState, folder: Path, mutations: Any, root: Path | None, reads: Callable[[str], bool]
) -> Rewound:
    """`mutations`: the open undo service of the same folder; `root`: that folder."""
    store = task_store(folder, state.task_id)
    marker = store / "rewound.json"
    already = set(read_document(marker)["done"]) if marker.exists() else set()
    steps, never = plan(state, reads, shell_kept(store))
    result = Rewound(never=never)
    for step in steps:
        if step.call_id in already:
            result.done.append(step.words)
            continue
        try:
            if step.tool in OPERATIONS:
                if mutations is None:
                    raise ShadowError("choose the same folder again first")
                await mutations.undo_one(step.data["operation_id"])
            elif step.tool in CREATED:
                if root is None:
                    raise ShadowError("choose the same folder again first")
                _retire(root, store, step)
            elif step.tool in SHELL:
                _restore_shell(store)
            else:
                _, left = take_back(store / "steps")
                if left:
                    result.left += left
                    continue
        except ToolError as exc:
            if exc.code != "workspace_already_undone":
                result.left.append(f"{step.words}: {exc}")
                continue
        except (ShadowError, OSError) as exc:
            why = str(exc) if isinstance(exc, ShadowError) else "the files could not be reached"
            result.left.append(f"{step.words}: {why}")
            continue
        already.add(step.call_id)
        store.mkdir(mode=0o700, parents=True, exist_ok=True)
        write_document(marker, {"done": sorted(already)})
        result.done.append(step.words)
    return result


def keep_shell(store: Path, exchange: Path) -> None:
    """Before the first program that runs without asking: a copy of its whole folder."""
    if shell_kept(store):
        return
    store.mkdir(mode=0o700, parents=True, exist_ok=True)
    Shadow.make(exchange, store / "shell")
    write_document(store / "shell.json", {"exchange": str(exchange)})


def shell_kept(store: Path) -> bool:
    return (store / "shell.json").exists()


def _restore_shell(store: Path) -> None:
    """The isolated folder as it was before the task; what was there is kept, not deleted."""
    exchange = Path(read_document(store / "shell.json")["exchange"])
    with Tree(exchange) as tree:
        now = tree.list()
    back = Shadow(exchange, store / "shell", now)
    changes = back.changes()
    if changes:
        back.apply(changes, store / "shell-undo")


def _retire(root: Path, store: Path, step: Step) -> None:
    """Move a file the task created into Zoro's folder, if it is still exactly that file."""
    path = step.data["path"]
    with Tree(root) as tree:
        now = tree.look(path)
        if now is None:
            return
        if now.sha256 != step.data["content_sha256"]:
            raise ShadowError("changed since then")
        (store / "created").mkdir(mode=0o700, parents=True, exist_ok=True)
        with Tree(store / "created") as kept:
            name = hashlib.sha256(step.call_id.encode()).hexdigest()[:16]
            if kept.look(name) is None and tree.copy_out(path, kept, name) != now:
                raise ShadowError("changed since then")
        tree.drop(path)
