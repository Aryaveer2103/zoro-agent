"""The shell's task, approval and take over logic (D19-D22). Every method runs on the one
asyncio loop thread (D16); the bridge reaches it only through loop.call_soon_threadsafe.

Phase U (D74-D76): approval cards come from the persona template layer (an action type with no
template is denied before any card), status lines come from real runtime events, and the
companion settings are validated and saved off the loop. None of this changes the approval
rules: the decision still binds to the exact pending call ID, with arming and expiry.
"""

import asyncio
import base64
import dataclasses
import json
import math
import shutil
import sys
import threading
import time
from collections import deque
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from pydantic import ValidationError

from zoro import approval_view, powers
from zoro.agent.offer import MORE
from zoro.agent.runtime import RuntimeConfig
from zoro.agent.state import MEMORY_RECALL_ID, MEMORY_RECALL_TOOL, AgentState, Status
from zoro.autonomy.away import AwayApproval, AwayRegistry
from zoro.autonomy.gate import GateMode, GateOutcome, WriteGate, site_of
from zoro.autonomy.scheduler import Fire
from zoro.autonomy.service import AutonomyService
from zoro.autonomy.spent import Spent
from zoro.autonomy.unattended import LIMIT, MOST_PER_RUN, Pages, page_mark
from zoro.background import window as waiting_window
from zoro.contracts import exception_chain
from zoro.desktop.backend import DesktopError
from zoro.desktop.hand import Hand
from zoro.engines.base import EngineError, engine_of
from zoro.intelligence.generative.base import ProviderError
from zoro.intelligence.generative.credentials import CredentialError
from zoro.intelligence.generative.writing import WRITING
from zoro.memory.errors import MemoryRefused
from zoro.memory.replay import SkillReplayProvider, replay_config, replay_goal
from zoro.memory.skills import Replay
from zoro.notify import Notice
from zoro.persona import settings as persona_settings
from zoro.persona import status as status_lines
from zoro.persona import templates
from zoro.persona.settings import Companion
from zoro.policy.approvals import (
    ApprovalDecision,
    PendingApproval,
    Refuser,
    _display,
    resolve_target,
)
from zoro.product import NAME
from zoro.quick import Quick, follow, understand
from zoro.quick import local as quick_local
from zoro.quick import run as quick_run
from zoro.quick.local import QuickError
from zoro.routing.fast_path import fast_config
from zoro.session import Session, run_goal, write_state
from zoro.shell.autonomy_panel import AutonomyPanel
from zoro.shell.early import EarlyStart
from zoro.shell.events import EventLog, clean, strip_direction
from zoro.shell.jobs import MOST, Job, JobsPanel
from zoro.shell.knights_panel import KnightsPanel
from zoro.shell.look_panel import LookPanel
from zoro.shell.memory_panel import MemoryPanel
from zoro.shell.pet_panel import PetPanel
from zoro.shell.start import routine_model
from zoro.task.fuel import Fuel, FueledProvider
from zoro.task.permission import WORDS, Mode, TaskPermission
from zoro.task.relay import Handover
from zoro.task.run import TaskRun, load_habits, rewind_task
from zoro.task.shadow import ShadowError
from zoro.tools.base import ToolError

_WAITED = {
    "timer": Notice.TIMER,
    "done": Notice.DOWNLOADED,
    "stopped": Notice.DOWNLOAD_STOPPED,
}
ARMING_S = 0.6  # Approve/deny input this soon after the card appears is ignored.
EXPIRY_S = 600.0  # An unanswered approval is denied after 10 minutes.
NOTIFY_AFTER_S = 15.0  # A shorter task ends while the person is still looking.
RESULT_LIMIT = 4000
UNCHECKED = "From general knowledge, not checked"
WRITING_EVERY_S = 0.1  # D161: the growing answer is shown at most ten times a second.
STEP_LIMIT = 40  # Live step thread under the running task.
RECENT_LIMIT = 8  # Finished tasks on the home profile ("done").
TAKE_OVER_TEXT = (
    "You have control. Do the step yourself in the browser window, then press Resume. "
    "Zoro never reads or types passwords or one-time codes."
)
_FILE_TOOLS = {
    "workspace.create": "Created",
    "workspace.edit": "Edited",
    "workspace.organise": "Organised",
    "workspace.undo": "Undid",
}


class VoiceHooks(Protocol):
    """What the core tells the voice controller. Nothing flows back except the view."""

    def view(self) -> dict[str, Any]: ...
    def set_muted(self, on: bool) -> None: ...
    def set_wake(self, on: bool) -> None: ...
    def observe(self, *, running: bool, card: bool) -> None: ...
    def quiet(self) -> None: ...
    def on_card(self) -> None: ...
    def on_take_over(self) -> None: ...
    def on_result(self, status: str, text: str) -> None: ...
    def on_writing(self, text: str) -> None: ...
    def on_withdrawn(self) -> None: ...
    def talk(self) -> None: ...
    def discard(self) -> None: ...


class RemoteHooks(Protocol):
    """The phone (D149): told about the tasks it started. It has no way to answer a card."""

    async def run(self) -> None: ...
    def on_card(self) -> None: ...
    def on_result(self, status: str, text: str) -> None: ...


class UiDriver(Protocol):
    """Window control. Every method returns at once; it never waits for the GUI."""

    def show(self) -> None: ...
    def hide(self) -> None: ...
    def layout(self, small: bool) -> None: ...
    def wake(self) -> None: ...
    def begin_shutdown(self) -> None: ...


@dataclass
class _Pending:
    view: approval_view.ApprovalView
    future: asyncio.Future[bool]
    shown_at: float
    card: templates.Card | None = None
    gate: GateOutcome | None = None  # The advisory view of the write check, once it has landed.
    gate_mode: GateMode = GateMode.OFF
    refused_by: Refuser = "person"  # Who said no, when the answer is no (D104).
    knight: dict[str, Any] | None = None  # Phase K: which knight asks (facts, never authority).
    job: Job | None = None  # D185: a job beside the window's own task asks.


class ShellCore:
    def __init__(
        self,
        log: EventLog,
        ui: UiDriver,
        *,
        arming_s: float = ARMING_S,
        expiry_s: float = EXPIRY_S,
        clock: Callable[[], float] = time.monotonic,
        voice: VoiceHooks | None = None,
        companion: Companion | None = None,
        settings_path: Path | None = None,
    ):
        self._log = log
        self._ui = ui
        self._voice = voice
        self._early = EarlyStart(
            lambda: self._session,
            lambda: self._task is None and self._pending is None,
            log.add,
            self._spawn,
        )
        self._arming_s = arming_s
        self._expiry_s = expiry_s
        self._clock = clock
        self._loop_thread: int | None = None
        self._session: Session | None = None
        self._lesson: Any = None
        self._changing_lesson = False
        self._quit: asyncio.Event | None = None
        self._quitting = False
        self._task: asyncio.Task[None] | None = None
        self._state: AgentState | None = None
        self._pending: _Pending | None = None
        self._inbox = asyncio.Lock()  # D185: one card at a time, first come, first shown.
        self._in_line: list[Job | None] = []  # Who waits for the card; None is the own task.
        self._take_over = "none"  # none, requested or active
        self._resume: asyncio.Event | None = None
        self._result: dict[str, Any] | None = None
        self._model_hub: Any = None
        self._switching: asyncio.Task[None] | None = None
        self._signing_in = False
        self._discovering: asyncio.Task[None] | None = None
        self.companion = companion or Companion()
        self._settings_path = settings_path
        self._started = self.companion  # Settings that apply at the next start.
        self.pet = PetPanel(self)
        self.looks = LookPanel(self, settings_path.parent if settings_path else None)
        self._workers: set[asyncio.Task[Any]] = set()
        self._steps: deque[dict[str, str]] = deque(maxlen=STEP_LIMIT)
        self._recent: deque[dict[str, Any]] = deque(maxlen=RECENT_LIMIT)
        self._phase = "idle"
        self._writing, self._writing_shown = "", 0.0  # D161: the answer as it is written.
        self._skill_run: tuple[str, int] | None = None  # Set while a skill replay runs.
        # The project a task was admitted under: fixed for its whole life (D95).
        self._task_scope: str | None = None
        self._last_scope: str | None = None  # The project the last run belonged to.
        self._last_run: tuple[str, tuple[str, int] | None] | None = (
            None  # What a correction is about.
        )
        self._history: list[dict[str, Any]] = []
        self._keys: dict[str, bool] = {}
        self._hotkey_check: dict[str, Any] | None = None
        self._toast: dict[str, Any] | None = None
        self._toasts = 0
        self._grant: str | None = None
        self._grant_change = False
        self.given_folder: tuple[str, bool] | None = None
        self.folder_picker: Callable[[Callable[[str | None], None]], bool] | None = None
        self.apps_path: Path | None = None
        self.hotkeys: dict[str, str] = {}  # Labels of the registered hotkeys, for the window.
        self.apps_text = ""
        self._apps_changed = False
        self.memory = MemoryPanel(self, log)  # Phase 6 (D92): the viewer and its decision cards.
        self._gate: WriteGate | None = None  # Phase 7 (D99): the write check, when one is wired.
        self.autonomy: AutonomyPanel = AutonomyPanel(
            self, log
        )  # Phase 7 (D98): journal, schedules, watching.
        self.routine_model: Callable[[Any, str], Any] = routine_model
        self.autonomy_factory: Callable[[], Awaitable[AutonomyService | None]] | None = None
        self.jobs = JobsPanel(self)  # D185: up to two jobs beside the window's own task.
        self.knights = KnightsPanel(self, log)  # Phase K (D113-D114): off; one task per yes.
        # Phase 9 (D119): a RoutingPanel only when the owner started the shell with an enabled
        # routing file. None (the default) leaves every path below exactly as before.
        self.routing: Any = None
        self._knight_goal: str | None = None
        self._quiet = False  # The running task is an unattended one: nothing is spoken.
        self.powers: powers.Powers | None = None
        self._started_powers: powers.Powers | None = None
        self._restart_powers = False
        self.task_folder: Path | None = None  # Zoro's data folder: receipts, limits, Rewind.
        self._run_info: TaskRun | None = None
        self.quick_on = True  # D176: 100 phrases, 0 wrong actions.
        self._last_quick: Quick | None = None
        self._timers = quick_local.Timers(self._rang, lambda: self.autonomy.background_folder)
        self._waiting: asyncio.Task[None] | None = None  # For a download (D182).
        self._note: str | None = None  # What a rehearsal did to the real folder (D154).
        self.remote: RemoteHooks | None = None
        self.notify: Callable[[Notice], Awaitable[bool]] | None = None
        self._began = 0.0
        self._from_phone = False  # The running task was started from the phone.
        self._rewinding = False
        # Observation's one-key pause (D102): the app registers it on the hotkey thread only
        # while watching is on. None means this host has no global key (the window button).
        self.pause_key = "Ctrl+Alt+P"
        self.pause_key_setter: Callable[[str | None], Awaitable[bool]] | None = None

    async def serve(self, opener: Callable[[], AbstractAsyncContextManager[Session]]) -> None:
        """Hold the session open until quit; then cancel any task and release everything."""
        self._loop_thread = threading.get_ident()
        self._quit = asyncio.Event()
        if self._quitting:  # Quit arrived while the loop was starting.
            self._quit.set()
        try:
            async with opener() as session:
                self._session = session
                session.tell = self.tell
                given = self.given_folder  # From the command line.
                if given is not None:
                    self._grant, self._grant_change = given
                self.memory.attach(
                    getattr(session, "memory", None), getattr(session, "memory_problem", None)
                )
                service = await self.autonomy_factory() if self.autonomy_factory else None
                self.autonomy.attach(service)
                if self.autonomy_factory is not None:
                    self.set_gate(service.gate if service is not None else None)
                await self.autonomy.reconcile()  # Before anything reads or runs (D104).
                await self.autonomy.refresh()  # Its lists are in the first ready view.
                await self._timers.restore()
                await self.memory.load()
                await self.autonomy.load()
                if self._model_hub is not None and hasattr(self._model_hub, "discover"):
                    self._discovering = asyncio.create_task(self._discover_models())
                self._log.add("ready", "Type a command and press Enter")
                self.pet.settle()
                if self.remote is not None:
                    self._spawn(self.remote.run())
                self._spawn(self._refresh_history())
                self._spawn(self._refresh_keys())
                self._publish()
                try:
                    await self._quit.wait()
                finally:
                    self.quit()
                    await self.jobs.close()  # They use this session's model and memory.
                    await self._stop_task()  # Before the browser and client close.
                    await self.knights.close()
                    await self.autonomy.close()
                    if self.autonomy_factory is not None:
                        self.set_gate(None)
        finally:
            self.quit()
            self._session = None
            self._publish()

    # Commands from the window (via the bridge).

    def submit(
        self,
        command: str,
        mode: str = "ask",
        rehearse: bool = False,
        hand: Hand | None = None,
    ) -> None:
        if self._session is None or self._quit is None or self._quit.is_set():
            return self._refuse("Zoro is not ready")
        if self._switching is not None:
            return self._refuse("Model switch in progress; wait before starting a task")
        if self._task is not None:
            return self._refuse("A task is running; wait for it or cancel it first")
        if self._lesson or self._changing_lesson:
            return self._refuse("Finish teaching before starting a task")
        if self.memory.switching:
            return self._refuse("Switching project; try again in a moment")
        if self._rewinding:
            return self._refuse("Changes are being taken back; try again in a moment")
        if len(self.jobs.running()) >= MOST:
            return self._refuse("Three jobs are running; wait for one or stop one")
        target = self.memory.status_target(command)
        if target is not None:  # "status of <a project that exists>": answered locally (D95).
            return self._start_status(command, target)
        plain = not rehearse and hand is None
        exact = self._quick(command) if self.quick_on and plain else None
        self._last_quick = None  # "Again" is about the last action only.
        if exact is not None:
            self._last_quick = exact[0]
            if exact[1] is None:
                return self._start_quick(command, exact[0])
        saved = self.memory.shortcut(command) if exact is None and plain else None
        if exact is not None or saved is not None:
            pass
        elif self._model_hub is not None and self._model_hub.view().get("selected") is None:
            return self._refuse("Choose a model first: open the model menu under the message box")
        try:
            if not command.strip():
                raise ValueError("empty")
            state = AgentState(goal=command)
        except (ValidationError, ValueError):
            return self._refuse("A command must be 1 to 8,000 UTF-8 bytes of text")
        self._take_window_back()  # A task without a click never inherits one.
        if hand is not None:  # D231: only from the widget's click, never from a model or a page.
            assert self._session.desktop is not None
            away = mode == Mode.AWAY and hand.alone
            try:
                self._session.desktop.hand_over(hand, away=away)
            except DesktopError as exc:
                return self._refuse(str(exc))
            state.window, state.away = hand.window_id, away
        elif mode == Mode.AWAY:
            return self._refuse("Point at a window with Zoro's widget first")
        browser = self._session.browser
        if hasattr(browser, "artifact_dir"):  # Screenshots go next to this task's state.json.
            browser.artifact_dir = self._session.artifact_root / state.task_id
        self.memory.dismiss("a task started")
        self.memory.clear_offer()
        self._last_run = None
        scope = self._task_scope = self.memory.scope  # Fixed now, for recall, run and history.
        self._state, self._result = state, None
        self._steps.clear()
        self._phase = "thinking"
        self._step("think", status_lines.fixed("thinking", self.companion))
        self._log.add("submitted", command)
        if exact is not None:  # The same `_run`, policy and cards; only the proposer differs.
            session = dataclasses.replace(
                self._session, model=exact[1], config=fast_config(self._session.config)
            )
            work = self._run(state, session, scope=scope, mode=Mode(mode), seed=False)
            self._task = asyncio.get_running_loop().create_task(work)
            return self._publish()
        if saved is not None:  # D179: the same `_run`; the saved steps go before the model.
            self._skill_run = (saved[0].skill_id, saved[0].version)
            work = self._run(
                state,
                skill=self._skill_run,
                scope=scope,
                prepare=lambda: self._with_shortcut(saved, scope),
                mode=Mode(mode),
            )
            self._task = asyncio.get_running_loop().create_task(work)
            return self._publish()
        attempt = self.routing.begin(command, scope) if self.routing is not None else None
        if attempt is not None:  # D119: the same `_run`; only the session's model differs.
            routing, session = self.routing, self._session
            work = self._run(
                state,
                scope=scope,
                prepare=lambda: routing.session_for(attempt, session, state),
                mode=Mode(mode),
                rehearse=rehearse,
            )
        else:
            work = self._run(state, scope=scope, mode=Mode(mode), rehearse=rehearse)
        self._task = asyncio.get_running_loop().create_task(work)
        self._publish()

    # The phone (D149). A task from it is an ordinary task: same policy, same cards here.

    def remote_start(self, goal: str) -> str | None:
        if not self.idle():
            busy = self._task is not None
            return "I am busy with another task." if busy else "I am not ready on the computer."
        self.submit(goal)
        if self._task is None:
            return "I could not start that. Please look at the computer."
        self._from_phone = True
        return None

    def remote_stop(self) -> bool:
        """Only a task that came from the phone."""
        if self._task is None or not self._from_phone:
            return False
        self.cancel()
        return True

    def remote_status(self) -> str:
        if self._task is None:
            return "I am free."
        if not self._from_phone:
            return "I am working on a task from the computer."
        return "I need your OK on the computer." if self._pending else "I am working on it."

    def _start_status(self, command: str, target: tuple[str, str]) -> None:
        async def work() -> tuple[str, str, str]:
            name, answer = await self.memory.status_answer(target[0])
            line = templates.notice("project_status", self.companion, project=name)
            return f"Status of {clean(name)}", line, answer

        self._start_local(command, work, "That project could not be read", "project_status")

    def _start_local(
        self,
        command: str,
        work: Callable[[], Awaitable[tuple[str, str, str]]],
        trouble: str,
        code: str,
    ) -> None:
        """Answered by Zoro's own code: no model, no tool. `work` gives text, line and answer."""
        state = AgentState(goal=clean(command)[:200] or "status")
        self.memory.dismiss("a task started")
        self.memory.clear_offer()
        self._last_run = None
        self._state, self._result = state, None
        self._steps.clear()
        self._phase = "thinking"
        self._step("think", status_lines.fixed("thinking", self.companion))
        self._log.add("submitted", command)
        self._task = asyncio.get_running_loop().create_task(self._local(state, work, trouble, code))
        self._publish()

    async def _local(
        self,
        state: AgentState,
        work: Callable[[], Awaitable[tuple[str, str, str]]],
        trouble: str,
        code: str,
    ) -> None:
        companion, spoken = self.companion, trouble
        try:
            text, line, answer = await work()
            self._result = {
                "status": "completed",
                "verification": None,
                "text": text,
                "line": line,
                "answer": answer[:RESULT_LIMIT],
                "files": [],
            }
            self._phase, step = "done", ("done", status_lines.fixed("done", companion))
            self._log.add("finished", f"{text} (no model)")
            spoken = answer
        except asyncio.CancelledError:
            self._phase, step = "idle", ("fail", status_lines.fixed("cancelled", companion))
            self._result = {
                "status": "cancelled",
                "verification": None,
                "text": "Task cancelled; nothing more will run",
                "line": templates.notice("cancelled", companion),
                "answer": "",
                "files": [],
            }
        except Exception as exc:
            self._phase, step = "error", ("fail", status_lines.fixed("failed", companion))
            self._result = {
                "status": "failed",
                "verification": None,
                "text": str(exc) if isinstance(exc, QuickError) else trouble,
                "line": templates.notice("failed", companion, code=code),
                "answer": "",
                "files": [],
            }
        finally:
            self._task = None
        self._step(*step)
        self._recent.appendleft(
            {
                "goal": clean(state.goal)[:200],
                "status": self._result["status"],
                "time": time.strftime("%H:%M"),
            }
        )
        self._publish()
        from_phone, self._from_phone = self._from_phone, False
        if from_phone and self.remote is not None:
            self.remote.on_result(self._result["status"], spoken)
        if self._voice is not None:
            self._voice.on_result(self._result["status"], spoken)

    # Exact commands (D176): no model.

    def _quick(self, command: str) -> tuple[Quick, Any] | None:
        """An exact command and, when it needs a tool, the provider that proposes the call."""
        session = self._session
        assert session is not None
        allow = getattr(session.desktop, "allow", None)
        entries = [allow.entry(name) for name in allow.names()] if allow is not None else []
        asked = follow(command, self._last_quick) or understand(
            command, {app.name: app.name for app in entries}
        )
        if asked is None:
            return None
        if asked.local:
            return asked, None
        proposer = quick_run.provider(
            asked,
            [spec.name for spec in session.registry.specs()],
            {app.name: app.process for app in entries},
        )
        return None if proposer is None else (asked, proposer)

    def _start_quick(self, command: str, asked: Quick) -> None:
        async def work() -> tuple[str, str, str]:
            answer = await quick_local.do(
                asked, self._timers, self._quick_status, self._download_wait
            )
            return "Done without a model", templates.notice("quick", self.companion), answer

        self._start_local(command, work, "That did not work", "quick")

    def _quick_status(self) -> str:
        timers = self._timers.told() if self._timers.running else ""
        return "I am free. Nothing is running." + (f"\n{timers}" if timers else "")

    async def _download_wait(self) -> str:
        """ "When the download is finished, tell me": code watches the folder, no model does."""
        if sys.platform == "win32":
            raise QuickError("I can watch a download on Linux only.")
        where, folder = self.autonomy.background_folder, waiting_window.downloads()
        if folder is None:
            raise QuickError("I did not find your download folder.")
        stays = where is not None
        if where is None:
            if self.task_folder is None:
                raise QuickError("There is no data folder to remember this in.")
            where = self.task_folder / "background"
        if (problem := await waiting_window.remember(where, folder)) is not None:
            raise QuickError(problem)
        self._watch_downloads(where)
        runs = "Also with my window closed." if stays else "I must stay open for that."
        return f"I will tell you when the download in {folder.name} is finished. {runs}"

    def _watch_downloads(self, where: Path) -> None:
        if self._waiting is None or self._waiting.done():
            self._waiting = asyncio.get_running_loop().create_task(
                waiting_window.wait(where, self._waited)
            )
            self._workers.add(self._waiting)
            self._waiting.add_done_callback(self._workers.discard)

    def _waited(self, what: str) -> None:
        text = waiting_window.WORDS[what]
        self._log.add("waiting", text)
        self._toast_add(text)
        self._publish()
        if self.notify is not None:
            self._spawn(self.notify(_WAITED[what]))
        if self._voice is not None and self._task is None:
            self._voice.on_result("completed", text)

    async def _rang(self, timer: Any) -> None:
        if not await self._timers.forget([timer]) and timer.saved is not None:
            return  # The background service was faster and has told it.
        text = f"Time is up: {timer.note}" if timer.note else "Your timer has ended."
        self._log.add("timer", text)
        self._toast_add(text)
        self._publish()
        if self.notify is not None:
            self._spawn(self.notify(Notice.TIMER))
        if self._voice is not None and self._task is None:
            self._voice.on_result("completed", text)

    def start_skill(self, ready: Replay) -> None:
        """Replay a saved skill as an ordinary task (D93). No model is involved: a provider that
        proposes the saved steps feeds the unchanged runtime, so every write still asks, every
        card binds to a fresh call ID and a changed page or target stops the run."""
        session = self._session
        if session is None or self._quit is None or self._quit.is_set():
            raise MemoryRefused("Zoro is not ready")
        if self._switching is not None:
            raise MemoryRefused("Model switch in progress; wait before starting a task")
        if self._task is not None:
            raise MemoryRefused("A task is running; wait for it or cancel it first")
        if self._lesson or self._changing_lesson:
            raise MemoryRefused("Finish teaching first")
        if self.memory.switching:
            raise MemoryRefused("Switching project; try again in a moment")
        replaying = self._first(session, ready)
        state = AgentState(goal=replay_goal(ready))
        browser = session.browser
        if hasattr(browser, "artifact_dir"):
            browser.artifact_dir = session.artifact_root / state.task_id
        self.memory.dismiss("a task started")
        self.memory.clear_offer()
        self._last_run = None
        self._state, self._result = state, None
        self._steps.clear()
        self._phase = "thinking"
        self._step("think", status_lines.fixed("thinking", self.companion))
        self._log.add("submitted", state.goal)
        self._skill_run = (ready.skill_id, ready.version)
        scope = self._task_scope = self.memory.scope
        self._task = asyncio.get_running_loop().create_task(
            self._run(state, replaying, self._skill_run, scope)
        )
        self._publish()

    def _first(self, session: Session, ready: Replay) -> Session:
        names = [spec.name for spec in session.registry.specs()]
        chosen = self.has_model()
        provider = SkillReplayProvider(ready, names, hand_over=chosen)
        config = replay_config(ready, session.config)
        return dataclasses.replace(session, first=(provider, config, self._differs))

    async def _with_shortcut(self, saved: Any, scope: str | None) -> Session:
        session = self.session
        ready = await self.memory.ready_shortcut(saved, scope)
        if ready is None:
            return session  # It was changed or switched off meanwhile: an ordinary task.
        self._step("think", f"Using your shortcut “{clean(ready.name)}”, without a model")
        self._publish()
        return self._first(session, ready)

    def has_model(self) -> bool:
        return self._model_hub is None or self._model_hub.view().get("selected") is not None

    def _goes_on(self, why: str) -> None:
        self._step("think", f"{why}. Your model goes on from here")
        self._log.add("resumed", why)
        self._publish()

    def _differs(self, why: str) -> None:
        self._step("think", f"{why}. Your model goes on from here")
        self._log.add("shortcut", f"handed over: {why}")
        self._publish()

    # Phase 7: starting planned runs (D100, D101). All of them are ordinary tasks.

    @property
    def session(self) -> Session:
        assert self._session is not None
        return self._session

    def idle(self) -> bool:
        """Nothing is running or waiting, so a planned or scheduled task may start now."""
        return (
            self._session is not None
            and self._quit is not None
            and not self._quit.is_set()
            and not self._quitting
            and self._task is None
            and not self.jobs.running()
            and self._lesson is None
            and not self._changing_lesson
            and self._pending is None
            and self._switching is None
            and not self._rewinding
            and not self.memory.switching
            and (self._model_hub is None or self._model_hub.view().get("selected") is not None)
        )

    def start_planned(
        self,
        state: AgentState,
        *,
        session: Session,
        label: str,
        scope: str | None = None,
        approval: Any = None,
        resume: Any = None,
        seed: bool = True,
        after: Any = None,
        unattended: bool = False,
        use_journal: bool = True,
        use_gate: bool = True,
    ) -> asyncio.Task[None]:
        """Start a task that is not typed: a resume, a waiting step, a scheduled run. It goes
        through the same runtime, registry, policy and (unless it is unattended) approval card."""
        if not self.idle():
            raise MemoryRefused("Do that between tasks")
        browser = session.browser
        if hasattr(browser, "artifact_dir"):
            browser.artifact_dir = session.artifact_root / state.task_id
        self.memory.dismiss("a task started")
        self.memory.clear_offer()
        self._last_run = None
        self._task_scope = scope
        self._quiet = unattended
        self._state, self._result = state, None
        self._steps.clear()
        self._phase = "thinking"
        self._step("think", status_lines.fixed("thinking", self.companion))
        self._log.add("submitted", label)
        self._task = asyncio.get_running_loop().create_task(
            self._run(
                state,
                session,
                None,
                scope,
                approval=approval,
                resume=resume,
                seed=seed,
                after=after,
                unattended=unattended,
                use_journal=use_journal,
                use_gate=use_gate,
            )
        )
        self._publish()
        return self._task

    async def run_fire(self, fire: Fire) -> str:
        """One scheduled run, while the person is away: read-only in code (away.py). Returns
        "done" or "failed" for the ledger. Never shows a card; writes become waiting steps."""
        service = self.autonomy.service
        if service is None or not self.idle():
            return "failed"
        chosen, hub = service.config.unattended.model, self._model_hub
        if not chosen or hub is None or hub.view()["selected"] == chosen:
            return await self._run_fire(service, fire, self.session)
        try:  # D182: routines may have a model of their own.
            async with self.routine_model(hub, chosen) as model:
                own = dataclasses.replace(self.session, model=model)
                return await self._run_fire(service, fire, own)
        except (ProviderError, CredentialError, ValueError):
            self._log.add("failed", f"{fire.schedule.name}: the model for routines did not open")
            return "failed"

    async def _run_fire(self, service: AutonomyService, fire: Fire, session: Session) -> str:
        schedule = fire.schedule
        if engine_of(session.model) is not None:
            # D173: a plan for a person at the keyboard is not used while nobody is there.
            self._log.add(
                "refused",
                f"{schedule.name}: it did not run. Scheduled tasks do not use a subscription "
                "program. Choose an API key or a model on this computer for them",
            )
            return "failed"
        scope = schedule.project_id
        if scope is not None:
            memory = self.memory.service
            if memory is None or await memory.get_project(scope) is None:
                self._log.add("refused", f"{schedule.name}: its project no longer exists")
                return "failed"
        spent = Spent(service.directory, service.clock)
        pages, mark = Pages(service.directory), ""
        if schedule.page is not None:  # D182: code looks first; no model unless it changed.
            try:
                mark = await page_mark(session.registry, fire)
                if not pages.changed(schedule.id, mark):
                    return "done"
            except ToolError as exc:
                self._log.add("failed", f"{schedule.name}: its page could not be read ({exc})")
                return "failed"
            if not self.idle():
                return "failed"  # The person began something meanwhile.
        allowance = spent.take(service.config.unattended.daily_tokens, MOST_PER_RUN)
        if not allowance:
            self._log.add("refused", f"{schedule.name}: {LIMIT}")
            return "failed"
        fuel = Fuel(allowance)
        state = AgentState(goal=schedule.goal)
        ask = AwayApproval(
            service.queue,
            state,
            schedule_id=schedule.id,
            schedule_name=schedule.name,
            slot=fire.slot,
        )
        away = dataclasses.replace(
            session,
            model=FueledProvider(session.model, fuel),
            registry=AwayRegistry(session.registry, fire.scope, state),
            config=RuntimeConfig(
                max_iterations=schedule.max_iterations, timeout_seconds=float(schedule.timeout_s)
            ),
        )
        task = self.start_planned(
            state,
            session=away,
            label=f"Scheduled: {schedule.name}",
            scope=scope,
            approval=ask,
            unattended=True,
            use_journal=False,
            use_gate=False,
        )
        try:
            await task  # Cancelling the scheduler cancels this task too.
        finally:
            spent.give_back(allowance - fuel.used)
        if mark and state.status == Status.COMPLETED:
            pages.keep(schedule.id, mark)
        self.autonomy.after_fire(fire, state, ask)
        return "done" if state.status == Status.COMPLETED else "failed"

    def observe_pause_key(self) -> None:
        """The pause key was pressed. Runs on the loop thread; it can only pause."""
        self.autonomy.pause_from_key()

    async def autonomy_request(self, action: str, params: dict[str, Any]) -> dict[str, Any]:
        return await self.autonomy.request(action, params)

    # Phase K: one multi-agent task, started only by the person's yes on a decision card.

    async def knights_request(self, action: str, params: dict[str, Any]) -> dict[str, Any]:
        return await self.knights.request(action, params)

    def knight_model(self) -> tuple[str, str] | None:
        """The selected model's identity (provider, model), recorded for every knight; None
        when nothing is selected, which refuses a knights task."""
        hub = self._model_hub
        selected = hub.view().get("selected") if hub is not None else None
        if not isinstance(selected, str):
            return None
        provider, sep, model = selected.partition(":")
        return (provider, model) if sep and provider and model else None

    def phase7(self) -> tuple[Any, Any]:
        """The journal and write gate a normal typed task gets (D117: the same for knights)."""
        service = self.autonomy.service
        return (service.journal if service is not None else None), self._gate

    async def _record_knights(self, coordinator: Any) -> None:
        """The knights task's usage/provenance artifact and each knight's state.json (GK
        evidence). A failure is logged and changes nothing about the task."""
        session = self._session
        if session is None:
            return
        root = session.artifact_root / "knights" / coordinator.task_id
        record = coordinator.record()
        states = [k.state for k in coordinator.knights if k.state is not None]

        def write() -> None:
            root.mkdir(parents=True, exist_ok=True)
            for state in states:
                write_state(state, root)
            from zoro.storage import write_document

            write_document(root / "task.json", record)

        try:
            await asyncio.shield(asyncio.to_thread(write))
        except Exception as exc:
            self._log.add("failed", f"Knights record not written ({exception_chain(exc)})")

    def start_knights(self, goal: str, coordinator: Any, plan: Any) -> asyncio.Task[None]:
        if not self.idle():
            raise MemoryRefused("Do that between tasks")
        self.memory.clear_offer()
        self._last_run = None
        self._state, self._result = None, None
        self._knight_goal = goal
        self._steps.clear()
        self._phase = "working"
        self._step("think", status_lines.fixed("thinking", self.companion))
        self._log.add("submitted", f"Knights: {clean(goal)[:200]}")
        self._task = asyncio.get_running_loop().create_task(self._run_knights(coordinator, plan))
        self._publish()
        return self._task

    async def _run_knights(self, coordinator: Any, plan: Any) -> None:
        presenter = asyncio.get_running_loop().create_task(self.knights.present(coordinator))
        try:
            await coordinator.run(plan)
        except asyncio.CancelledError:
            pass  # coordinator.run cancelled and awaited every knight before re-raising.
        except Exception as exc:
            self._log.add("failed", f"Knights stopped ({exception_chain(exc)})")
            if not coordinator.closed:
                await coordinator.cancel()
        finally:
            presenter.cancel()
            await asyncio.gather(presenter, return_exceptions=True)
            await self._record_knights(coordinator)
            self._task = None  # A card on the screen now belongs to another job (D185).
            self._take_over, self._resume = "none", None
            line = self.knights.finished(coordinator)
            status = str(coordinator.state)
            self._log.add("finished" if status == "done" else status, line)
            self._result = {
                "status": "completed" if status == "done" else status,
                "verification": None,
                "text": line,
                "line": line,
                "answer": "",
                "files": [],
            }
            self._phase = "done" if status == "done" else "error"
            self._step(
                "done" if status == "done" else "fail",
                status_lines.fixed("done" if status == "done" else "failed", self.companion),
            )
            self._recent.appendleft(
                {
                    "goal": clean(coordinator.goal)[:200],
                    "status": status,
                    "time": time.strftime("%H:%M"),
                }
            )
            self._knight_goal = None
            self._publish()

    async def _ask_knight(self, ticket: Any, coordinator: Any) -> tuple[bool, Refuser]:
        """One knight's ticket on the normal card: same template, facts, arming, expiry, write
        check and click-only answer, plus the knight's name and subgoal as facts."""
        knight = next(
            (k for k in coordinator.knights if k.ctx.knight_id == ticket.label.knight_id), None
        )
        decision = await self._ask(
            ticket.pending,
            knight=self.knights.card_label(ticket, coordinator),
            state=knight.state if knight is not None else None,
        )
        return decision.approved, decision.refused_by

    def set_model_hub(self, hub: Any) -> None:
        self._model_hub = hub

    def set_gate(self, gate: WriteGate | None) -> None:
        self._gate = gate

    def select_model(self, choice: str) -> None:
        if self._task is not None or self.jobs.running():
            return self._refuse("A task is running; models switch only between tasks")
        if self._switching is not None or self._quitting or self._session is None:
            return self._refuse("Model switch unavailable while starting, switching or stopping")
        if self._model_hub is None:
            return self._refuse("Model picker is unavailable")
        self._switching = asyncio.create_task(self._switch_model(choice))
        self._publish()

    async def _switch_model(self, choice: str) -> None:
        started = time.perf_counter()
        try:
            choice, _, effort = choice.partition("#")
            if effort:
                await self._model_hub.switch(choice, effort=effort)
            else:
                await self._model_hub.switch(choice)
            self._log.add(
                "model", f"Model selected ({(time.perf_counter() - started) * 1000:.1f} ms)"
            )
            if self.companion.model != choice:
                # Remembered for the next start: the person chose it here (D78).
                self.settings({"model": choice})
        except Exception:
            # Fixed messages only: a credential/backend exception may contain secret data.
            self._refuse("Model switch failed; check the choice and zoro-models list")
        finally:
            self._switching = None
            self._publish()

    async def _discover_models(self) -> None:
        try:
            await self._model_hub.discover()
        finally:
            self._publish()

    def approve(self, call_id: str) -> None:
        self._answer(call_id, True)

    def deny(self, call_id: str) -> None:
        self._answer(call_id, False)

    def cancel(self) -> None:
        if self._task is None:
            return self._refuse("No task is running")
        self._log.add("cancel", "Cancelling; nothing more will run")
        # After the task's first step: a task cancelled before it began never runs its clean-up,
        # and the window would say "running" for ever.
        asyncio.get_running_loop().call_soon(self._task.cancel)

    def stop_now(self) -> None:
        """The stop key outside the window (D159): it can only end things, never start one."""
        self.quiet()
        self.jobs.stop_all()
        if self._task is not None:
            self.cancel()

    def take_over(self) -> None:
        if self._task is None:
            return self._refuse("No task is running")
        if self._take_over != "none":
            return
        self._take_over = "requested"
        self.ask_again()
        if self._knight_goal is not None:
            # Knights have no checkpoint to pause at: their remaining cards are refused (_ask).
            self._log.add("take over", templates.notice("knights_take_over", self.companion))
        else:
            self._log.add("take over", "Requested; Zoro pauses before its next step")
        if self._pending is not None and self._pending.job is None:  # A job's card stays its own.
            self._decide(self._pending.view.call_id, False, "take over")
        self._publish()

    def resume(self) -> None:
        if self._take_over != "active" or self._resume is None:
            return self._refuse("Not in take over")
        self._resume.set()

    def mute(self, on: bool) -> None:
        if self._voice is None:
            return self._refuse("Voice is off")
        self._voice.set_muted(on)
        self._publish()

    def quiet(self) -> None:
        if self._voice is not None:
            self._voice.quiet()

    def wake_word(self, on: bool) -> None:
        if self._voice is None:
            return self._refuse("Voice is off")
        self._voice.set_wake(on)
        self._publish()

    def hide(self) -> None:
        if self._voice is not None:
            self._voice.quiet()  # Esc stops speech (D31).
        self._ui.hide()

    def layout(self, small: bool) -> None:
        self._ui.layout(small)

    def talk(self) -> None:
        """The microphone button: a click, like the talk key. Opening the device can wait."""
        if self._voice is None:
            return self._refuse("Voice is off in this session")
        self._spawn(asyncio.to_thread(self._voice.talk))

    def hush(self) -> None:
        """Stop listening without sending anything (D231)."""
        if self._voice is not None:
            self._spawn(asyncio.to_thread(self._voice.discard))

    def open_window(self) -> None:
        self._ui.show()

    def window_changed(self) -> None:
        """Shown or hidden: the desktop's theme may be another one, and the widget says less while
        the window is there."""
        self.looks.refresh()
        self._publish()

    def quit(self) -> None:
        if self._quitting:
            return
        self._quitting = True
        self._timers.cancel()
        self.memory.dismiss("quit")
        self.pet.close()
        self._ui.begin_shutdown()
        self._log.add("quit", "Shutting down")
        if self._quit is not None:
            self._quit.set()

    # Phase 6 commands (D92). They read and edit the person's stored data only; neither can
    # approve, deny, take over, resume or quit. A yes to a memory card arrives only here.

    async def memory_request(self, action: str, params: dict[str, Any]) -> dict[str, Any]:
        if (self._lesson or self._changing_lesson) and action != "skill.finish":
            return {"ok": False, "error": "Finish teaching first"}
        if action not in ("skill.teach", "skill.finish"):
            return await self.memory.request(action, params)
        from playwright.async_api import Error

        from zoro.tools.base import ToolError

        session = self._session
        if (
            params
            or self._changing_lesson
            or session is None
            or self.running
            or self.memory.service is None
            or (action == "skill.teach" and not self.idle())
            or self.memory.switching
            or self.memory.view()["decision"] is not None
            or getattr(session, "signed_in", False)
        ):
            return {"ok": False, "error": "Use a temporary browser between tasks with memory on."}
        self._changing_lesson = True
        try:
            if action == "skill.teach" and self._lesson is None:
                self.memory.clear_offer()
                self._lesson = await session.browser.begin_lesson()
                self._publish()
                return {"ok": True}
            if action == "skill.finish" and self._lesson is not None:
                demo, self._lesson = self._lesson, None
                draft = await demo.finish()
                self.memory.offer_lesson(draft)
                return {"ok": True, "data": {"name": draft.name, "steps": list(draft.summary)}}
        except (Error, MemoryRefused, ToolError, AttributeError):
            pass
        finally:
            self._changing_lesson = False
            self._publish()
        return {
            "ok": False,
            "error": "I couldn't learn that. Try one simple search page.",
        }

    def memory_decide(self, decision_id: str, yes: bool) -> None:
        self.memory.decide(decision_id, yes)

    # Phase U commands (D75). None of them can approve, deny, take over, resume or quit.

    def settings(self, changes: dict[str, Any]) -> None:
        """Validated companion settings; saved off the loop. Grants nothing (rule 28)."""
        try:
            updated = persona_settings.patch(self.companion, changes)
        except ValueError as exc:
            return self._refuse(str(exc)[:200])
        self.companion = updated
        if self._settings_path is not None:
            self._spawn(self._save_settings(updated, self._settings_path))
        if changes.get("widget") == "on":
            self.pet.revive()
        self.pet.settle()
        self._publish()

    def look(self, action: str) -> None:
        self.looks.act(action)

    async def background_part(self, at: int) -> dict[str, Any]:
        return await self.looks.part(at)

    async def _save_settings(self, companion: Companion, path: Path) -> None:
        try:
            await asyncio.to_thread(persona_settings.save, path, companion)
        except OSError:
            self._refuse("Settings could not be saved")

    def power(self, name: str, on: bool) -> None:
        """One optional power (D150). It only makes tools exist, from the next start on; what
        changes something still asks."""
        if self.powers is None or self.task_folder is None:
            return self._refuse("Powers cannot be changed in this shell")
        chosen = self.powers.model_copy(update={name: on})
        self._spawn(self._save_powers(self.task_folder, chosen))

    def set_powers(self, chosen: powers.Powers) -> None:
        self.powers = self._started_powers = chosen

    def _powers_view(self) -> list[dict[str, Any]]:
        if self.powers is None:
            return []
        return [
            {"name": name, "words": words, "on": getattr(self.powers, name)}
            for name, words in powers.EXPLAIN.items()
        ]

    async def _save_powers(self, folder: Path, chosen: powers.Powers) -> None:
        try:
            await asyncio.to_thread(powers.save, folder, chosen)
        except OSError:
            return self._refuse("The switch could not be saved")
        self.powers = chosen
        self._restart_powers = chosen != self._started_powers
        self._publish()

    def store_key(self, provider: str, key: str) -> None:
        """A model key goes straight to Credential Manager; it is never logged or published."""
        if self._model_hub is None or not hasattr(self._model_hub, "add_key"):
            return self._refuse("Model keys are unavailable in this shell")
        if self._task is not None or self.jobs.running() or self._switching is not None:
            return self._refuse("Add keys between tasks")
        self._spawn(self._key_change(self._model_hub.add_key(provider, key), "Key stored"))

    def remove_key(self, provider: str) -> None:
        if self._model_hub is None or not hasattr(self._model_hub, "remove_key"):
            return self._refuse("Model keys are unavailable in this shell")
        if self._task is not None or self.jobs.running() or self._switching is not None:
            return self._refuse("Remove keys between tasks")
        self._spawn(self._key_change(self._model_hub.remove_key(provider), "Key removed"))

    def chatgpt(self, sign_in: bool) -> None:
        """Continue with ChatGPT (D146), or sign out of it. The sign-in page opens in the
        person's own browser; Zoro sees neither their password nor the page."""
        hub = self._model_hub
        if hub is None or not hasattr(hub, "chatgpt_sign_in"):
            return self._refuse("ChatGPT sign-in is unavailable in this shell")
        if self._task is not None or self.jobs.running() or self._switching is not None:
            return self._refuse("Sign in between tasks")
        if self._signing_in:
            return self._refuse("Finish the sign-in in your browser first")
        self._spawn(self._chatgpt(hub, sign_in))

    def engine_sign_in(self, name: str) -> None:
        """Opens the vendor's own sign-in in the person's terminal (D173). Zoro starts it and
        looks away: what is typed or shown there is never read. `name` picks from a fixed list."""
        engine = getattr(self._model_hub, "engines", {}).get(name)
        try:
            command = engine.sign_in() if engine is not None else []
        except EngineError as exc:
            return self._refuse(str(exc))
        if not command:
            return self._refuse("Install that program from its own website first")
        terminal = shutil.which("xdg-terminal-exec")
        if terminal is None:
            return self._refuse(f"Open a terminal and run: zoro-models sign-in {name}")
        self._spawn(self._engine_sign_in([terminal, *command]))

    async def _engine_sign_in(self, command: list[str]) -> None:
        nothing = asyncio.subprocess.DEVNULL
        try:
            process = await asyncio.create_subprocess_exec(
                *command, stdin=nothing, stdout=nothing, stderr=nothing, start_new_session=True
            )
            await process.wait()
        except OSError:
            return self._refuse("The terminal could not be opened")
        await self.check_engines()

    def engine_allow(self, name: str) -> None:
        """The person looked at what appeared in that program's settings folder (D181)."""
        engine = getattr(self._model_hub, "engines", {}).get(name)
        if engine is not None:
            self._spawn(self._engine_allow(engine))

    async def _engine_allow(self, engine: Any) -> None:
        await asyncio.to_thread(engine.allow)
        await self.check_engines()

    async def check_engines(self) -> None:
        if hasattr(self._model_hub, "engine_status"):
            await self._model_hub.engine_status()
            self._publish()

    async def _chatgpt(self, hub: Any, sign_in: bool) -> None:
        import webbrowser

        from zoro.intelligence.generative.chatgpt import SignInError

        self._signing_in = sign_in
        self._publish()
        try:
            if sign_in:
                await hub.chatgpt_sign_in(lambda url: asyncio.to_thread(webbrowser.open, url))
                self._toast_add("You're using your ChatGPT plan")
            elif await hub.chatgpt_sign_out(forget=True):
                self._toast_add("Signed out of ChatGPT")
            else:
                self._toast_add("Signed out here. Also disconnect Zoro in ChatGPT Settings")
        except SignInError as exc:
            self._refuse(str(exc))
        except Exception:
            self._refuse("ChatGPT sign-in did not work; try again")
        finally:
            self._signing_in = False
        await self._refresh_keys()
        await self._discover_models()

    async def _key_change(self, change: Any, done: str) -> None:
        try:
            await change
            self._toast_add(done + " in " + _store_name())
            self._log.add("model", done)
        except Exception:
            # Fixed text only: credential errors must never carry key material.
            self._refuse("Key change failed; check the provider and " + _short_store_name())
        await self._refresh_keys()
        if self._model_hub is not None and hasattr(self._model_hub, "discover"):
            await self._discover_models()

    async def _refresh_keys(self) -> None:
        hub = self._model_hub
        if hub is None or not hasattr(hub, "keys_present"):
            return
        try:
            self._keys = await hub.keys_present()
        except Exception:
            self._keys = {}
        self._publish()

    def check_hotkey(self, combo: str) -> None:
        self._spawn(self._check_hotkey(combo))

    async def _check_hotkey(self, combo: str) -> None:
        from zoro.shell.hotkey import available

        try:
            free = await asyncio.to_thread(available, combo)
        except ValueError:
            return self._refuse("Hotkey not recognised")
        self._hotkey_check = {"combo": combo, "free": free}
        self._publish()

    def pick_folder(self, change: bool = False) -> None:
        """Open the system folder dialog; the person's choice there is the confirmation.
        `change`: this folder's files may be changed too (D167)."""
        if self._task is not None:
            return self._refuse("Choose a folder between tasks")
        if self._grant is not None and (self._grant_change or not change):
            return self._refuse("A folder is already chosen for this session")
        if self.folder_picker is None or self._session is None:
            return self._refuse("Folder access is unavailable")
        loop = asyncio.get_running_loop()

        def chosen(path: str | None) -> None:
            if not loop.is_closed():
                loop.call_soon_threadsafe(self._folder_chosen, path, change)

        if not self.folder_picker(chosen):
            self._refuse("Folder dialog is unavailable")

    def _folder_chosen(self, path: str | None, change: bool) -> None:
        if path is None:
            return
        self._spawn(self._grant_folder(path, change))

    async def _grant_folder(self, path: str, change: bool) -> None:
        from zoro.session import add_read_grant, add_write_grant

        session = self._session
        if session is None or self._task is not None:
            return self._refuse("Choose a folder between tasks")
        if self.jobs.holds(Path(path)):
            return self._refuse("Another job works in that folder; choose another one")
        self.jobs.coming = Path(path)  # From now on no job may take it while it is being opened.
        try:
            await (add_write_grant if change else add_read_grant)(session, Path(path))
        except Exception as exc:
            if self._grant is not None:
                return self._refuse(f"Choose the same folder again: {self._grant}")
            return self._refuse(f"Folder not granted: {exception_chain(exc)}"[:300])
        finally:
            self.jobs.coming = None
        self._grant, self._grant_change = Path(path).name or path, change
        kind = "grant_change" if change else "grant_read"
        line = templates.notice(kind, self.companion, folder=self._grant)
        what = "Folder for reading and changes" if change else "Read-only folder"
        self._log.add("grant", f"{what} for this session: {clean(path)}")
        self._toast_add(line)

    def open_link(self, url: str) -> None:
        """A link the person clicked opens in their own browser, never in Zoro's."""
        from urllib.parse import urlsplit

        try:
            parts = urlsplit(url)
            valid = (
                parts.scheme in ("http", "https")
                and bool(parts.hostname)
                and parts.username is None
                and parts.password is None
            )
        except ValueError:
            valid = False
        if not valid:
            return self._refuse("Only plain http(s) links open")
        import webbrowser

        self._spawn(asyncio.to_thread(webbrowser.open, url, 2))

    def save_apps(self, text: str) -> None:
        """Settings' desktop allowlist editor: the same validation as --desktop-config (D79)."""
        from zoro.desktop.apps import AllowList, ConfigError

        if self.apps_path is None:
            return self._refuse("Desktop app list is unavailable")
        try:
            AllowList.parse(json.loads(text))
        except (ConfigError, ValueError, RecursionError) as exc:
            return self._refuse(f"App list not saved: {exc}"[:200])
        self.apps_text = text
        self._spawn(self._write_apps(self.apps_path, text))

    async def _write_apps(self, path: Path, text: str) -> None:
        def write() -> None:
            from zoro.storage import write_document

            write_document(path, json.loads(text))

        try:
            await asyncio.to_thread(write)
            self._apps_changed = True
            self._toast_add("App list saved; it applies the next time Zoro starts")
        except (OSError, ValueError) as exc:
            self._refuse(f"App list could not be saved: {exc}"[:200])

    @property
    def shutting_down(self) -> bool:
        return self._quitting

    @property
    def last_run(self) -> tuple[str, tuple[str, int] | None] | None:
        return self._last_run

    @property
    def last_scope(self) -> str | None:
        return self._last_scope

    @property
    def artifact_root(self) -> Path | None:
        return self._session.artifact_root if self._session is not None else None

    @property
    def running(self) -> bool:
        return self._task is not None

    @property
    def busy(self) -> bool:
        """Its own task or any job: their records and folders are in use."""
        return self._task is not None or bool(self.jobs.running())

    @property
    def approval_pending(self) -> bool:
        """Read from the hotkey thread: push-to-talk is refused while a card is pending."""
        return self._pending is not None

    def refresh(self) -> None:
        """Publish the view again (the voice state changed on another thread)."""
        if self._voice is not None and not self._quitting:
            self._early.heard(self._voice.view()["partial"])  # D197
        self._publish()

    # What a job beside the window's task needs (D185).

    @property
    def model_hub(self) -> Any:
        return self._model_hub

    @property
    def gate(self) -> WriteGate | None:
        return self._gate

    def log(self, kind: str, text: str) -> None:
        self._log.add(kind, text)

    def refuse(self, why: str) -> None:
        self._refuse(why)

    def jobs_blocked(self) -> str | None:
        """Why no job may start now, or None."""
        if self._session is None or self._quit is None or self._quit.is_set() or self._quitting:
            return "Zoro is not ready"
        if self._switching is not None or self.memory.switching:
            return "Zoro is switching; try again in a moment"
        if self._rewinding:
            return "Changes are being taken back; try again in a moment"
        if self._lesson or self._changing_lesson:
            return "Finish teaching before starting a job"
        if self._model_hub is not None and self._model_hub.view().get("selected") is None:
            return "Choose a model first: open the model menu under the message box"
        return None

    async def ask_for_job(self, pending: PendingApproval, job: Job) -> ApprovalDecision:
        return await self._ask(pending, state=job.state, job=job)

    def job_over(self, job: Job) -> None:
        self._log.add("finished" if job.state.status == Status.COMPLETED else "job", job.name)
        self._publish()
        if self._quitting:
            return
        if self.notify is not None and job.state.status != Status.CANCELLED:
            done = job.state.status == Status.COMPLETED
            self._spawn(self.notify(Notice.DONE if done else Notice.STOPPED))
        self._spawn(self._after_task())

    def _job_name(self, job: Job | None) -> str:
        if job is not None:
            return job.name
        goal = self._state.goal if self._state is not None else self._knight_goal
        return clean(goal or "the task in this window")[:80]

    def job(self, action: str, value: Any = None) -> None:
        """The window's commands for jobs beside its own task; the bridge has checked them."""
        jobs = self.jobs
        if action == "start":
            jobs.start(value)
        elif action == "stop":
            jobs.stop(value)
        elif action == "stop_all":
            jobs.stop_all()
        elif action == "dismiss":
            jobs.dismiss(value)
        elif action == "folder":
            self.pick_job_folder(value)
        elif action == "no_folder":
            jobs.use_folder(None, False)

    def pick_job_folder(self, change: bool = False) -> None:
        """The same system dialog, for the next job only (D185)."""
        if self.folder_picker is None or self._session is None:
            return self._refuse("Folder access is unavailable")
        loop = asyncio.get_running_loop()

        def chosen(path: str | None) -> None:
            if not loop.is_closed():
                folder = Path(path) if path is not None else None
                loop.call_soon_threadsafe(self.jobs.use_folder, folder, change)

        if not self.folder_picker(chosen):
            self._refuse("Folder dialog is unavailable")

    def reject(self, what: str) -> None:
        """A bridge call with bad input: recorded, never acted on."""
        self._log.add("rejected", what)

    # Runtime callbacks (on the loop thread, inside the task).

    async def _ask(
        self,
        pending: PendingApproval,
        *,
        knight: dict[str, Any] | None = None,
        state: AgentState | None = None,
        job: Job | None = None,
    ) -> ApprovalDecision:
        # Same worker preparation as the CLI. The card's facts come from the finished display.
        pending = await approval_view.prepared(pending)
        view = approval_view.build(pending)
        try:
            card = templates.card(pending, view, self.companion)
        except templates.MissingTemplate:
            # D74: no registered template and facts schema, so no card and no execution.
            text = templates.notice("missing_template", self.companion, tool=view.tool)
            self._log.add("refused", text)
            if job is None:
                self._step("fail", text)
            else:
                job.note(text)
            return ApprovalDecision(call_id=pending.call.id, approved=False, refused_by="system")
        if job is None and self._take_over != "none":
            return self._taken_over(pending)
        checked = await self._write_check(pending, view, state)
        if checked is not None and checked.refused:
            who: Refuser = "rule" if checked.source == "rule" else "write_gate"
            return ApprovalDecision(call_id=pending.call.id, approved=False, refused_by=who)
        concern = checked is not None and checked.state == "concern"
        if knight is None and state is None and not concern and self._run_info is not None:
            if await self._run_info.covers(pending):  # D151: the person chose this for the task.
                self._log.add(
                    "allowed by your choice",
                    f"{view.tool} {'; '.join(f'{k}: {v}' for k, v in view.fields)}",
                )
                return ApprovalDecision(call_id=pending.call.id, approved=True)
        # D185: the answer always belongs to the one card on the screen; the others wait in line.
        self._in_line.append(job)
        if job is not None:
            job.waiting = True
        self._publish()
        try:
            async with self._inbox:
                self._in_line.remove(job)
                if job is None and self._take_over != "none":
                    return self._taken_over(pending)
                return await self._show_card(pending, view, card, checked, knight, state, job)
        finally:
            if job in self._in_line:
                self._in_line.remove(job)
            if job is not None:
                job.waiting = False
            self._publish()

    def _taken_over(self, pending: PendingApproval) -> ApprovalDecision:
        self._log.add("approval decided", f"denied (take over): {pending.call.name}")
        return ApprovalDecision(call_id=pending.call.id, approved=False, refused_by="system")

    async def _show_card(
        self,
        pending: PendingApproval,
        view: approval_view.ApprovalView,
        card: templates.Card,
        checked: GateOutcome | None,
        knight: dict[str, Any] | None,
        state: AgentState | None,
        job: Job | None,
    ) -> ApprovalDecision:
        loop = asyncio.get_running_loop()
        future: asyncio.Future[bool] = loop.create_future()
        gate = self._gate
        shown = self._pending = _Pending(
            view,
            future,
            self._clock(),
            card,
            gate=checked,
            gate_mode=gate.mode if gate is not None else GateMode.OFF,
            knight=knight,
            job=job,
        )
        expiry = loop.call_later(
            self._expiry_s, self._decide, view.call_id, False, "expired after 10 minutes"
        )
        pointer, approved = None, False
        try:
            self._log.add(
                "approval shown",
                f"{view.tool} {'; '.join(f'{k}: {v}' for k, v in view.fields)} ({view.risk})",
            )
            if job is None:
                self._phase = "waiting"
                self._step("ask", status_lines.fixed("approval", self.companion))
            else:
                job.note("Waiting for your answer")
            self._publish()
            self._ui.show()
            if self._voice is not None:
                self._voice.on_card()
            if self._from_phone and self.remote is not None and job is None:
                self.remote.on_card()
            if self.notify is not None:
                self._spawn(self.notify(Notice.APPROVAL))
            if checked is None and gate is not None and gate.mode == GateMode.ADVISORY:
                self._spawn(self._advisory(pending, view, state))  # Never delays the card (D99).
            # Phase 5.2: outline the exact desktop element while the card is pending. Only the
            # window's own task has the desktop.
            desktop = self._session.desktop if self._session is not None and job is None else None
            pointer = desktop.point(pending.call) if desktop is not None else None
            approved = await future
        finally:
            if pointer is not None:
                pointer.close()  # Approve, deny, cancel, expiry, take over or quit.
            expiry.cancel()
            self._pending = None
            if job is None:
                self._phase = "working" if approved else "thinking"
            elif approved:
                job.note("Working")
            self._publish()
        # Bound to the exact pending call (invariant 3): no other ID can resolve this future.
        return ApprovalDecision(
            call_id=pending.call.id, approved=approved, refused_by=shown.refused_by
        )

    async def _write_check(
        self,
        pending: PendingApproval,
        view: approval_view.ApprovalView,
        knight_state: AgentState | None = None,
    ) -> GateOutcome | None:
        """D99: the person's rules, then (enforcing only) the model check, before any card. A
        refusal denies through the approval path; nothing here can approve."""
        gate, state = self._gate, knight_state or self._state
        if gate is None or state is None:
            return None
        site = site_of(state)
        outcome = gate.rules_check(state.task_id, pending, site)
        if outcome is None and gate.mode == GateMode.ENFORCING:
            self._step("think", templates.notice("gate_checking", self.companion))
            self._publish()
            outcome = await gate.review(state.task_id, state.goal, pending, view=view, site=site)
        if outcome is None or not outcome.refused:
            return outcome
        if outcome.source == "rule":
            kind = "gate_rule"
        elif outcome.state == "unavailable":
            kind = "gate_failed_closed"
        else:
            kind = "gate_refused"
        text = templates.notice(kind, self.companion)
        self._log.add("refused", text)
        if outcome.reason:  # The check's own words are data: shown quoted, never as our sentence.
            shown = (
                json.dumps(outcome.reason, ensure_ascii=True)
                if outcome.source == "model"
                else (outcome.reason)
            )
            self._log.add("write check", f"{view.tool}: {shown}")
        self._step("fail", text)
        self._publish()
        return outcome

    async def _advisory(
        self,
        pending: PendingApproval,
        view: approval_view.ApprovalView,
        knight_state: AgentState | None = None,
    ) -> None:
        """The advisory view lands on the card when it is ready; it changes nothing else."""
        gate, state = self._gate, knight_state or self._state
        if gate is None or state is None:
            return
        try:
            outcome = await gate.review(
                state.task_id, state.goal, pending, view=view, site=site_of(state)
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            return
        current = self._pending
        if current is not None and current.view.call_id == pending.call.id:
            current.gate = outcome
            self._publish()

    async def _checkpoint(self) -> None:
        if self._writing:  # Another step: the answer it wrote was refused (D161).
            self._writing = ""
            if self._voice is not None:
                self._voice.on_withdrawn()
        if self._take_over != "requested" or self._session is None:
            return
        self._take_over, self._resume = "active", asyncio.Event()
        self._session.browser.person_used = True  # They may sign in: its pages are private now.
        self._log.add("take over", TAKE_OVER_TEXT)
        self._phase = "take_over"
        self._step("ask", status_lines.fixed("take_over", self.companion))
        self._publish()
        self._ui.show()
        if self._voice is not None:
            self._voice.on_take_over()
        try:
            await self._resume.wait()
        finally:
            self._take_over, self._resume = "none", None
            self._phase = "thinking"
            self._publish()
        await self._session.browser.invalidate_snapshot()
        self._log.add("resumed", "Zoro reads the page again; earlier element IDs are stale")
        self._step("think", status_lines.fixed("resumed", self.companion))
        self._publish()

    def _on_writing(self, text: str) -> None:
        """The answer as the model writes it (D161): shown and spoken, never used."""
        if not text:
            return
        self._writing = clean(text)[:RESULT_LIMIT]
        if self._voice is not None:
            self._voice.on_writing(text)
        now = time.monotonic()
        if now - self._writing_shown >= WRITING_EVERY_S:
            self._writing_shown = now
            self._publish()

    def describe(self, name: str, fields: dict[str, Any]) -> tuple[str, str] | None:
        """Activity line for a telemetry event; adds the tool, target and arguments.

        On the loop thread during a task it also adds the persona status line (D74), built
        from this real event and the typed call, never from model text."""
        on_loop = threading.get_ident() == self._loop_thread
        if name == "model_rate_limited":
            seconds = fields["wait_ms"] / 1000
            if on_loop and self._state is not None:
                self._step("wait", status_lines.waiting(seconds, self.companion))
                self._publish()
            return name, f"Waiting {math.ceil(seconds)} s for the model service's rate limit"
        state = self._state
        if name == "model_started" and on_loop and state is not None and self._task is not None:
            thinking = status_lines.fixed("thinking", self.companion)
            if not self._steps or self._steps[-1]["text"] != thinking:
                self._step("think", thinking)
            self._phase = "thinking"
            self._publish()
            return None
        if name != "tool_requested" or state is None or not on_loop:
            return None
        record = next((r for r in state.tool_calls if r.call.id == fields.get("call_id")), None)
        if record is None:
            return None
        call = record.call
        target = resolve_target(call, state.observations)
        self._step(
            "act",
            status_lines.tool_line(
                call.name, call.arguments, target.name if target else None, self.companion
            ),
        )
        self._phase = "working"
        self._publish()
        subject = f"{target.role} {json.dumps(target.name, ensure_ascii=False)}" if target else ""
        arguments = _display(json.dumps(call.arguments, ensure_ascii=False))
        return "action", " ".join(part for part in (call.name, subject, arguments) if part)

    # Internals.

    async def _run(
        self,
        state: AgentState,
        session: Session | None = None,
        skill: tuple[str, int] | None = None,
        scope: str | None = None,
        *,
        approval: Any = None,
        resume: Any = None,
        seed: bool = True,
        after: Any = None,
        unattended: bool = False,
        use_journal: bool = True,
        use_gate: bool = True,
        prepare: Callable[[], Awaitable[Session]] | None = None,
        mode: Mode = Mode.ASK,
        rehearse: bool = False,
    ) -> None:
        active = session or self._session
        assert active is not None
        service = self.autonomy.service
        self._began = self._clock()
        writing = WRITING.set(None if unattended or self._quiet else self._on_writing)
        try:
            if prepare is not None:  # D119: the routed session, built inside this task.
                active = await prepare()
            if skill is None and seed:
                await self.memory.seed(state, scope)  # Usable memory as labelled data (D91).
            info = None
            if self.task_folder is not None:
                info = await self._begin_task(state, active, mode)
                if active.first is not None or (skill is None and resume is None):
                    active = info.wrap(active)

            async def run(on: Session, ask: Any) -> None:
                journal = service.journal if service is not None and use_journal else None
                await run_goal(
                    on,
                    state,
                    ask,
                    checkpoint=None if unattended else self._checkpoint,
                    taken_over=lambda: self._take_over != "none",
                    project_id=scope,
                    skill=skill,
                    gate=self._gate if use_gate and not rehearse else None,
                    journal=None if rehearse else journal,
                    resume=resume,
                )

            if rehearse and info is not None:
                self._note = await info.rehearsal(active, self._ask, run)
            else:
                await run(active, approval or self._ask)
        except asyncio.CancelledError:
            # The runtime recorded CANCELLED, unless the stop came before it had begun.
            if state.status == Status.CREATED:
                state.status = Status.CANCELLED
        except Exception as exc:
            self._log.add("failed", f"Run could not be recorded ({exception_chain(exc)})")
        finally:
            WRITING.reset(writing)
            self._writing = ""
            # Still this task: nothing else can start yet. A second cancel must not skip the rest.
            receipt = None
            if self._run_info is not None:
                ending = asyncio.ensure_future(self._end_task())
                while not ending.done():
                    with suppress(asyncio.CancelledError):
                        await asyncio.shield(ending)
                receipt = ending.result()
            self._take_window_back()
            self._task = None  # A card on the screen now belongs to another job (D185).
            self._take_over, self._resume = "none", None
            if after is not None:
                try:
                    await asyncio.shield(after(state))
                except Exception as exc:
                    self._log.add("failed", f"After the task ({exception_chain(exc)})")
            self._finish(state, receipt)
            if not self._quitting:
                self._spawn(self._after_task())

    def _take_window_back(self) -> None:
        """D231: the app the person pointed at belongs to that one task."""
        if self._session is not None and self._session.desktop is not None:
            self._session.desktop.take_back()

    async def _begin_task(self, state: AgentState, session: Session, mode: Mode) -> TaskRun:
        folder = self.task_folder
        assert folder is not None
        habits = await asyncio.to_thread(load_habits, folder)
        info = TaskRun(
            session,
            state,
            folder,
            permission=self._permission(session, state, mode),
            habits=habits,
            hub=self._model_hub,
            tell=self._handed_over,
        )
        self._run_info = info
        low, high, source = await asyncio.to_thread(info.estimate)
        self._log.add("estimate", f"about {low:,} to {high:,} tokens (from {source})")
        if mode is not Mode.ASK:
            self._log.add("permission", f"{mode}: {WORDS[mode]}")
        self._publish()
        return info

    @staticmethod
    def _permission(session: Session, state: AgentState, mode: Mode) -> TaskPermission:
        hand = session.desktop.hand if session.desktop is not None else None
        return TaskPermission(mode, window=hand.pid if hand is not None and state.away else None)

    async def _end_task(self) -> dict[str, Any] | None:
        info, self._run_info = self._run_info, None
        if info is None:
            return None
        try:
            return {"task_id": info.state.task_id, **(await info.end()).view()}
        except Exception as exc:
            self._log.add("failed", f"The receipt could not be made ({exception_chain(exc)})")
            return None

    def _handed_over(self, step: Handover) -> None:
        self._step("think", f"{step.before} reached its limit; going on with {step.after}")
        self._log.add("relay", f"{step.before} -> {step.after}: {step.why}")
        self._publish()

    def ask_again(self) -> None:
        """The stop key of Autopilot and Full: from now on every change asks."""
        info = self._run_info
        if info is None or info.permission.mode is Mode.ASK:
            return
        info.permission.stop()
        self._log.add("permission", "ask: every change asks again")
        self._publish()

    def rewind(self, task_id: str) -> None:
        if self.task_folder is None or not self.idle():
            return self._refuse("Rewind works between tasks")
        self._rewinding = True
        self._spawn(self._rewind(self.task_folder, task_id))

    async def _rewind(self, folder: Path, task_id: str) -> None:
        try:
            back = await rewind_task(folder, task_id, self.companion.undo_history)
            result = {"task_id": task_id, **dataclasses.asdict(back)}
            self._log.add("rewound", f"{len(back.done)} taken back, {len(back.left)} left as is")
            self.jobs.taken_back(task_id)
            shown = (self._result or {}).get("receipt") or {}
            if self._result is not None and shown.get("task_id") == task_id:
                self._result["rewound"] = result
            some = f"{len(back.done)} taken back; {len(back.left)} could not be"
            self._toast_add(some if back.left else "Everything was taken back")
        except (ShadowError, ToolError) as exc:
            self._refuse(str(exc))
        except Exception as exc:
            self._refuse(f"Rewind stopped ({exception_chain(exc)})")
        finally:
            self._rewinding = False
            await self._refresh_history()

    async def _after_task(self) -> None:
        """The list of unfinished and waiting work may have changed; a deferred slot may start."""
        await self.autonomy.refresh()
        self.autonomy.nudge()
        self._publish()

    def _finish(self, state: AgentState, receipt: dict[str, Any] | None = None) -> None:
        companion = self.companion
        ran_skill = self._skill_run
        replayed, self._skill_run = ran_skill is not None, None
        if state.status != Status.CANCELLED:
            self._last_run = (state.task_id, ran_skill)
            self._last_scope = self._task_scope
        if state.status == Status.COMPLETED and not replayed and not self._quiet:
            self.memory.offer_skill(state)  # An offer only: nothing is saved without a card.
        if state.status == Status.COMPLETED and state.completion is not None:
            label, text = state.completion.verification, state.final_result or ""
            self._log.add("finished", f"({label}) {text}")
            self._result = {"status": "completed", "verification": label}
            kind = "done_verified" if label == "evidence_bound" else "done_unverified"
            line = templates.notice(kind, companion)
            looked = any(
                o.data is not None and o.tool not in (MEMORY_RECALL_TOOL, MORE, "shortcut.steps")
                for o in state.observations
            )
            if label != "evidence_bound" and not looked and not replayed:
                # D177: nothing was read for this answer, and the person is told so.
                line, self._result["unchecked"] = UNCHECKED, True
            self._phase, step = "done", ("done", status_lines.fixed("done", companion))
        elif state.status == Status.CANCELLED:
            text = "Task cancelled; nothing more will run"
            self._log.add("cancelled", text)
            self._result = {"status": "cancelled", "verification": None}
            line = templates.notice("cancelled", companion)
            self._phase, step = "idle", ("fail", status_lines.fixed("cancelled", companion))
        else:
            message = state.failures[-1].message if state.failures else "no detail"
            code = state.failures[-1].code if state.failures else str(state.status)
            text = f"{state.status}: {message}"
            self._log.add("failed", text)
            self._result = {"status": str(state.status), "verification": None}
            line = templates.notice("failed", companion, code=clean(code)[:60])
            self._phase, step = "error", ("fail", status_lines.fixed("failed", companion))
        self._result["text"] = text[:RESULT_LIMIT]
        self._result["line"] = line
        # The model's own words, shown as its chat reply (persona layer), never on a template.
        self._result["answer"] = (state.final_result or "")[:RESULT_LIMIT]
        note, self._note = self._note, None
        self._result["files"] = _file_results(state, companion) if note is None else []
        if note is not None:
            self._result["note"] = note
            self._step("think", note)
        if receipt is not None:
            self._result["receipt"] = receipt
        self._step(*step)
        self._recent.appendleft(
            {
                "goal": clean(state.goal)[:200],
                "status": self._result["status"],
                "time": time.strftime("%H:%M"),
            }
        )
        if self._result["files"]:
            self._spawn(self._refresh_history())
        self._publish()
        quiet, self._quiet = self._quiet, False
        if self.notify is not None and self._clock() - self._began >= NOTIFY_AFTER_S:
            if state.status == Status.COMPLETED:
                self._spawn(self.notify(Notice.DONE))
            elif state.status != Status.CANCELLED:
                self._spawn(self.notify(Notice.STOPPED))
        from_phone, self._from_phone = self._from_phone, False
        if from_phone and self.remote is not None:
            self.remote.on_result(self._result["status"], state.final_result or text)
        if self._voice is not None and not quiet:  # A scheduled task never speaks.
            answer = state.final_result or "" if state.status == Status.COMPLETED else text
            self._voice.on_result(self._result["status"], answer)
        if self.routing is not None and not self._quitting:
            self.routing.finished(state)  # D119.6: an offer at most; it starts nothing.
            self._publish()

    async def _refresh_history(self) -> None:
        session = self._session
        mutations = getattr(session, "mutations", None) if session is not None else None
        if mutations is None:
            return
        try:
            self._history = await mutations.history()
        except Exception:
            self._history = []
        self._publish()

    def _answer(self, call_id: str, approved: bool) -> None:
        pending, verb = self._pending, "approve" if approved else "deny"
        if pending is None or call_id != pending.view.call_id:
            return self.reject(f"{verb}: no pending approval with that ID; nothing ran")
        if self._clock() - pending.shown_at < self._arming_s:
            self._log.add("ignored", f"{verb} within 600 ms of the card appearing")
            return
        self._decide(call_id, approved, "owner")

    def _decide(self, call_id: str, approved: bool, reason: str) -> None:
        pending = self._pending
        if pending is None or call_id != pending.view.call_id or pending.future.done():
            return
        verdict = "approved" if approved else "denied"
        self._log.add("approval decided", f"{verdict} ({reason}): {pending.view.tool}")
        if not approved:
            kind = "expired" if reason.startswith("expired") else "denied"
            said = templates.notice(kind, self.companion, tool=pending.view.tool)
            if pending.job is None:
                self._step("fail", said)
            else:
                pending.job.note(said)
            pending.refused_by = (
                "expired" if kind == "expired" else "person" if reason == "owner" else "system"
            )
        pending.future.set_result(approved)

    async def _stop_task(self) -> None:
        pending = [t for t in (self._switching, self._discovering) if t is not None]
        pending += list(self._workers)
        for worker in pending:
            worker.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        task = self._task
        if task is not None:
            task.cancel()
            await asyncio.wait([task])

    def _spawn(self, work: Any) -> None:
        task = asyncio.get_running_loop().create_task(work)
        self._workers.add(task)
        task.add_done_callback(self._workers.discard)

    def _step(self, kind: str, text: str) -> None:
        if kind == "wait" and self._steps and self._steps[-1]["kind"] == "wait":
            self._steps.pop()
        self._steps.append({"kind": kind, "text": clean(text)[:200]})

    def _toast_add(self, text: str) -> None:
        self._toasts += 1
        self._toast = {"id": self._toasts, "text": clean(text)[:240]}
        self._publish()

    def tell(self, text: str) -> None:
        self._log.add("note", text)
        self._toast_add(text)

    def _refuse(self, why: str) -> None:
        self._log.add("refused", why)
        self._toast_add(why)

    def _gate_view(self, pending: _Pending) -> dict[str, Any]:
        """What the card shows of the write check: a sentence from the template layer, and the
        check's own words only as an exact JSON-quoted value (data, never a sentence of ours)."""
        outcome = pending.gate
        if outcome is None:
            state = "checking"
            kind = "gate_checking"
        else:
            state = outcome.state
            kind = {
                "clear": "gate_clear",
                "concern": "gate_concern",
                "unavailable": "gate_unavailable",
                "off": "gate_clear",
                "refused": "gate_refused",
            }[outcome.state]
        reason = json.dumps(outcome.reason, ensure_ascii=True) if outcome and outcome.reason else ""
        return {
            "mode": str(pending.gate_mode),
            "state": state,
            "line": templates.notice(kind, self.companion),
            "reason": reason,
        }

    def _task_view(self) -> dict[str, Any]:
        info = self._run_info
        if info is None:
            return {"task": None}
        left = info.permission.left_s()
        return {
            "task": {
                "id": info.state.task_id,
                "mode": str(info.permission.mode),
                "left_s": None if left is None else round(left),
                "covered": info.permission.used,
                "fuel": info.fuel.view(info.state),
                "models": [info.relay.name] if info.relay is not None else [],
            }
        }

    def _publish(self) -> None:
        pending = self._pending
        card = None
        if pending is not None:
            view = pending.view
            card = {
                "call_id": view.call_id,
                "tool": strip_direction(view.tool),
                "risk": view.risk,
                "fields": [[label, strip_direction(value)] for label, value in view.fields],
                "details": list(view.details),
                "consequence": view.consequence,
                "arming_ms": round(self._arming_s * 1000),
            }
            if view.picture is not None:
                card["picture"] = base64.b64encode(view.picture).decode("ascii")
            if pending.gate_mode != GateMode.OFF:
                card["gate"] = self._gate_view(pending)
            if pending.card is not None:
                persona = pending.card.view()
                card.update(
                    title=persona["title"],
                    line=persona["line"],
                    go=persona["go"],
                    stop=persona["stop"],
                    voice_note=persona["voice_note"],
                    facts=[[label, strip_direction(value)] for label, value in persona["facts"]],
                )
            if pending.knight is not None:
                knight = pending.knight
                card["knight"] = {
                    "name": knight["name"],
                    "index": knight["index"],
                    "of": knight["of"],
                    "role": knight["role"],
                    "line": knight["line"],
                }
                labelled = [[label, strip_direction(value)] for label, value in knight["facts"]]
                shown: list[Any] = card.get("facts", card["fields"])  # type: ignore[assignment]
                card["facts"] = labelled + list(shown)
            elif self.routing is not None and pending.job is None:
                # D119.4: the route and the task budget, trusted text, before the action's facts.
                routed = self.routing.card_facts(self._state)
                if routed is not None:
                    current: list[Any] = card.get("facts", card["fields"])  # type: ignore[assignment]
                    card["facts"] = routed + list(current)
            jobs = self.jobs.running()
            if jobs:  # D185: with more than one job, every card says whose it is.
                card["job"] = self._job_name(pending.job)
                card["waiting"] = [self._job_name(j) for j in self._in_line]
        state = self._state
        self.pet.hear()  # First: a sentence said to the widget is not the window's.
        voice = None
        if self._voice is not None:
            self._voice.observe(running=self._task is not None, card=pending is not None)
            voice = self._voice.view()
            if voice.get("final") is not None:
                voice["final"]["elsewhere"] = self.pet.owns(voice["final"]["id"])
        take_over_text = (
            templates.notice("take_over", self.companion) if self._take_over == "active" else None
        )
        # D119: the key exists only when routing was configured, so the off view is unchanged.
        routing = {} if self.routing is None else {"routing": self.routing.view(state)}
        self._log.publish(
            {
                **routing,
                **self._task_view(),
                **key_store_view(),
                "product": NAME,
                "ready": self._session is not None,
                "running": self._task is not None,
                "writing": self._writing,
                "goal": state.goal if state is not None else self._knight_goal,
                "approval": card,
                "teaching": self._lesson is not None,
                "take_over": self._take_over,
                "take_over_text": take_over_text,
                "result": dict(self._result) if self._result is not None else None,
                "voice": voice,
                "models": self._model_hub.view() if self._model_hub is not None else None,
                "switching_model": self._switching is not None,
                "companion": self.companion.view(),
                "look": self.looks.view(self.companion),
                "pet": self.pet.view(),
                "restart_needed": _restart_needed(self._started, self.companion, self._apps_changed)
                + (["powers"] if self._restart_powers else []),
                "apps_text": self.apps_text,
                "hotkeys": dict(self.hotkeys),
                "phase": self._phase,
                "place": _place(state, self._grant),
                "signing_in": self._signing_in,
                "powers": self._powers_view(),
                "steps": list(self._steps),
                "recent": list(self._recent),
                "history": list(self._history),
                "keys": dict(self._keys),
                "hotkey_check": self._hotkey_check,
                "toast": self._toast,
                "grant": self._grant,
                "grant_change": self._grant_change,
                "memory": self.memory.view(),
                "autonomy": self.autonomy.view(),
                "knights": self.knights.view(),
                "jobs": self.jobs.view(),
            }
        )
        self.pet.push()


def _place(state: AgentState | None, folder: str | None = None) -> dict[str, str] | None:
    """The page, app or file Zoro looked at last, from its own tool results."""
    for seen in reversed(state.observations if state is not None else []):
        data = seen.data or {}
        for kind, key in (("page", "url"), ("app", "app"), ("file", "path")):
            value = data.get(key)
            if isinstance(value, str) and value and seen.call_id != MEMORY_RECALL_ID:
                if kind == "file" and value == ".":
                    value = folder or "the chosen folder"
                return {"kind": kind, "text": strip_direction(clean(value))[:300]}
    return None


def _store_name() -> str:
    from zoro.platform.secrets import store_name

    return store_name()


def _short_store_name() -> str:
    """'Credential Manager' on Windows (the pre-D127 text); the full name elsewhere."""
    name = _store_name()
    return name.removeprefix("Windows ")


def key_store_view() -> dict[str, str]:
    """D127: off Windows the view names the key store; on Windows the view is unchanged."""
    from zoro.platform import System, current
    from zoro.platform.secrets import store_name

    system = current()
    return {} if system is System.WINDOWS else {"key_store": store_name(), "platform": system.value}


def _restart_needed(started: Companion, current: Companion, apps: bool) -> list[str]:
    names = [
        name
        for name in ("hotkey", "talk_hotkey", "undo_history")
        if getattr(started, name) != getattr(current, name)
    ]
    return names + (["desktop_apps"] if apps else [])


def _file_results(state: AgentState, companion: Companion) -> list[dict[str, Any]]:
    """Result cards for applied file changes, from typed call arguments and tool results."""
    results: list[dict[str, Any]] = []
    observations = {o.call_id: o for o in state.observations}
    for record in state.tool_calls:
        verb = _FILE_TOOLS.get(record.call.name)
        observation = observations.get(record.call.id)
        if verb is None or record.status != "succeeded" or observation is None:
            continue
        data = observation.data or {}
        arguments = record.call.arguments
        if record.call.name == "workspace.organise":
            moves = arguments.get("moves")
            what = f"{verb} {len(moves) if isinstance(moves, list) else 0} items"
        elif record.call.name == "workspace.undo":
            what = f"{verb} the last file change"
        else:
            path = arguments.get("path")
            name = templates._clean(path) if isinstance(path, str) else "a file"
            what = f"{verb} “{name}”" if isinstance(path, str) else f"{verb} a file"
        results.append(
            {
                "tool": record.call.name,
                "what": what,
                "line": templates.notice("file_result", companion, what=what),
                "undoable": record.call.name != "workspace.undo" and data.get("status") != "undone",
            }
        )
    return results[-10:]
