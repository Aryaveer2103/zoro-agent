"""Jobs beside the window's own task (D185): at most three at once, that task included.

Each job has its own session: its own browser, folder, token limit, record and receipt. What there
is only once stays with the window's task: the desktop, the clipboard, the person's own browser
profile, the program sandbox and connected tool servers. Every change of a job asks, on the same
card as always, and the card names the job."""

import asyncio
import os
import re
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager, suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from zoro.agent.state import AgentState, Status
from zoro.contracts import exception_chain
from zoro.policy.approvals import ApprovalDecision, PendingApproval
from zoro.session import Session, run_goal
from zoro.shell.events import clean
from zoro.task.run import TaskRun, load_habits

if TYPE_CHECKING:
    from zoro.shell.core import ShellCore

MOST = 3
_KEPT = 6  # Finished jobs that the window still lists.
_OPEN = (Status.CREATED, Status.RUNNING, Status.WAITING_APPROVAL)
Opener = Callable[[Path | None, bool], AbstractAsyncContextManager[Session]]


def overlap(one: Path, two: Path) -> bool:
    """The same folder, or one inside the other, under any name."""

    def inside(inner: Path, outer: Path) -> bool:
        return any(os.path.samefile(p, outer) for p in (inner, *inner.parents))

    one, two = one.resolve(), two.resolve()
    if inside(one, two) or inside(two, one):
        return True
    first, second = _on_disk(one), _on_disk(two)
    if first[0] != second[0]:
        return False
    return first[1].is_relative_to(second[1]) or second[1].is_relative_to(first[1])


def _on_disk(folder: Path) -> tuple[str, Path]:
    """The file system and the place in it: a mounted part of another folder is that part."""
    try:
        table = Path("/proc/self/mountinfo").read_text(encoding="utf-8", errors="surrogateescape")
    except OSError:
        return str(folder.stat().st_dev), folder
    best = ("", Path("/"), Path("/"))
    for line in table.splitlines():
        parts = line.split(" ")
        device, root, place = parts[2], _plain(parts[3]), _plain(parts[4])
        if folder.is_relative_to(place) and len(place.parts) >= len(best[2].parts):
            best = (device, root, place)
    return best[0], best[1] / folder.relative_to(best[2])


def _plain(text: str) -> Path:
    return Path(re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), text))


@dataclass(eq=False)
class Job:
    state: AgentState
    folder: Path | None
    change: bool  # Files in its folder may be changed.
    scope: str | None  # The project it belongs to, fixed at the start.
    line: str = "Starting"
    waiting: bool = False  # For the person's answer.
    stopping: bool = False
    info: TaskRun | None = None
    receipt: dict[str, Any] | None = None
    task: asyncio.Task[None] | None = field(default=None, repr=False)

    @property
    def id(self) -> str:
        return self.state.task_id

    @property
    def name(self) -> str:
        return clean(self.state.goal)[:80]

    def note(self, text: str) -> None:
        self.line = text[:300]

    def view(self) -> dict[str, Any]:
        state = self.state
        running = self.task is not None
        status = "waiting" if self.waiting else "running" if running else str(state.status)
        return {
            "id": self.id,
            "goal": self.name,
            "status": status,
            "line": self.line,
            "folder": self.folder.name if self.folder is not None else None,
            "fuel": self.info.fuel.view(state) if self.info is not None else None,
            "answer": "" if running else (state.final_result or "")[:4000],
            "checked": state.completion is not None
            and state.completion.verification == "evidence_bound",
            "receipt": self.receipt,
        }


class JobsPanel:
    def __init__(self, core: "ShellCore"):
        self._core = core
        self.opener: Opener | None = None
        self._jobs: list[Job] = []
        self._next: tuple[Path, bool] | None = None  # The folder for the next job.
        self.coming: Path | None = None  # The window's folder while it is being opened.

    def running(self) -> list[Job]:
        return [j for j in self._jobs if j.task is not None]

    # Commands from the window.

    def start(self, goal: str) -> None:
        core = self._core
        why = core.jobs_blocked()
        if why is None and self.opener is None:
            why = "Zoro cannot run a second job here"
        if why is None and len(self.running()) + core.running >= MOST:
            why = "Three jobs are running; wait for one or stop one"
        if why is not None:
            return core.refuse(why)
        try:
            state = AgentState(goal=goal)
        except ValueError:
            return core.refuse("A command must be 1 to 8,000 UTF-8 bytes of text")
        folder, change = self._next or (None, False)
        self._next = None
        if folder is not None and self._window_holds(folder):  # Taken since it was picked.
            return core.refuse("Another job works in that folder; choose another one")
        core.memory.dismiss("a job started")
        job = Job(state, folder, change, core.memory.scope)
        done = [j for j in self._jobs if j.task is None]
        for old in done[: max(0, len(done) - _KEPT + 1)]:
            self._jobs.remove(old)
        self._jobs.append(job)
        core.log("submitted", f"Job beside: {job.name}")
        job.task = asyncio.get_running_loop().create_task(self._run(job))
        core.refresh()

    def stop(self, job_id: str) -> None:
        for job in self.running():
            if job.id == job_id and not job.stopping:
                job.stopping = True  # Once: a second one would cut off its clean-up.
                job.note("Stopping; nothing more will run")
                # After its first step, as for the window's own task: else its clean-up never runs.
                assert job.task is not None
                asyncio.get_running_loop().call_soon(job.task.cancel)
        self._core.refresh()

    def stop_all(self) -> None:
        for job in self.running():
            self.stop(job.id)

    def dismiss(self, job_id: str) -> None:
        self._jobs = [j for j in self._jobs if j.id != job_id or j.task is not None]
        self._core.refresh()

    def taken_back(self, job_id: str) -> None:
        for job in self._jobs:
            if job.id == job_id and job.receipt is not None:
                job.receipt["can_rewind"] = []
                job.note("Its changes were taken back")

    def use_folder(self, folder: Path | None, change: bool) -> None:
        """The person picked this folder in the system dialog, for the next job only."""
        self._next = None
        if folder is not None:
            if self.holds(folder) or self._window_holds(folder):
                return self._core.refuse("Another job works in that folder; choose another one")
            self._next = folder, change
        self._core.refresh()

    def holds(self, folder: Path) -> bool:
        """Whether a running job, or the next one, has this folder or a part of it."""
        taken = [j.folder for j in self.running() if j.folder is not None]
        if self._next is not None:
            taken.append(self._next[0])
        return any(_meets(folder, other) for other in taken)

    def _window_holds(self, folder: Path) -> bool:
        """The window's own folder stays its own, also between two of its tasks."""
        session = self._core.session
        grants = [getattr(g, "folder", None) for g in (session.writer, session.reader)]
        grants.append(self.coming)
        return any(_meets(folder, Path(g)) for g in grants if g is not None)

    async def close(self) -> None:
        self.stop_all()
        tasks = [j.task for j in self.running() if j.task is not None]
        if tasks:
            await asyncio.wait(tasks)

    def view(self) -> dict[str, Any]:
        return {
            "list": [j.view() for j in self._jobs],
            "folder": self._next[0].name if self._next is not None else None,
            "most": MOST,
        }

    # One job.

    async def _run(self, job: Job) -> None:
        state, core = job.state, self._core
        try:
            await self._work(job)
        except asyncio.CancelledError:
            if state.status in _OPEN:
                state.status = Status.CANCELLED
        except Exception as exc:  # Fixed words only: the error's own text can hold private data.
            job.note(f"It stopped because of an error ({exception_chain(exc)})")
            if state.status in _OPEN:
                state.status = Status.FAILED
        finally:
            if job.info is not None:
                await self._finish(job, job.info)
            job.waiting, job.task = False, None
            self._say(job)
            core.job_over(job)

    async def _work(self, job: Job) -> None:
        core, state = self._core, job.state
        assert self.opener is not None

        async def ask(pending: PendingApproval) -> ApprovalDecision:
            return await core.ask_for_job(pending, job)

        async with self.opener(job.folder, job.change) as session:
            session.memory, session.tell = core.session.memory, job.note
            if hasattr(session.browser, "artifact_dir"):
                session.browser.artifact_dir = session.artifact_root / state.task_id
            await core.memory.seed(state, job.scope)
            if core.task_folder is not None:
                habits = await asyncio.to_thread(load_habits, core.task_folder)
                hub = core.model_hub
                job.info = TaskRun(session, state, core.task_folder, habits=habits, hub=hub)
                session = job.info.wrap(session)
            job.note("Working")
            core.refresh()
            service: Any = core.autonomy.service
            await run_goal(
                session,
                state,
                ask,
                project_id=job.scope,
                gate=core.gate,
                journal=service.journal if service is not None else None,
            )

    async def _finish(self, job: Job, info: TaskRun) -> None:
        """The receipt, also when the job is stopped again meanwhile."""

        async def make() -> dict[str, Any]:
            return {"task_id": job.id, **(await info.end()).view()}

        ending = asyncio.get_running_loop().create_task(make())
        while not ending.done():
            with suppress(asyncio.CancelledError, Exception):
                await asyncio.shield(ending)
        if not ending.cancelled() and ending.exception() is None:
            job.receipt = ending.result()

    @staticmethod
    def _say(job: Job) -> None:
        state = job.state
        if state.status == Status.COMPLETED:
            job.note("Done")
        elif state.status == Status.CANCELLED:
            job.note("Stopped; nothing more will run")
        elif state.failures:
            job.note(state.failures[-1].message)


def _meets(one: Path, two: Path) -> bool:
    try:
        return overlap(one, two)
    except OSError:
        return True  # It cannot be told apart: then it is taken for the same one.
