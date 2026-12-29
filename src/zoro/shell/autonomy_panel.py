"""The shell's autonomy window logic (D98-D102): the write check, unfinished tasks, waiting steps,
scheduled tasks, watching and suggestions.

Everything runs on the one asyncio loop (D16). A request reads or edits Zoro's own settings and
records and nothing else: no handler approves, denies, takes over, resumes a card or quits. A
change that widens what Zoro may do (the strict write check, scheduled work while the person is
away, watching, suggestions, a new schedule, redoing a step) opens a decision card from the P1
template layer, answered by a click through `memory_decide`; a change that only narrows it applies
at once. Starting a resume or opening a waiting step starts an ordinary task: its writes ask on the
normal approval card, with a NEW call.
"""

import asyncio
import dataclasses
import sys
from collections import deque
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, Protocol
from uuid import uuid4

from zoro.agent.state import AgentState, Status
from zoro.autonomy.away import AwayApproval, Scope
from zoro.autonomy.config import ConfigRefused, GateRules, loosens
from zoro.autonomy.health import Health, daily_use, unread, with_unread
from zoro.autonomy.journal import GOAL_CHARS, ActionView, JournalError, RunView
from zoro.autonomy.ledger import LedgerClosed, LedgerDamaged
from zoro.autonomy.observe import ObserveRunner, ObserveScope, label
from zoro.autonomy.queue import QueueError, QueueItem, QueueStepRegistry, settle_after
from zoro.autonomy.reports import Report, Reports, now_text, row
from zoro.autonomy.requests import parse
from zoro.autonomy.resume import (
    ResumeHandle,
    ResumeNotReady,
    ResumeProvider,
    ResumeStep,
    plan_resume,
    resume_config,
    resume_goal,
)
from zoro.autonomy.scheduler import Fire, Scheduler
from zoro.autonomy.schedules import (
    Document,
    Schedule,
    ScheduleDamaged,
    ScopeTaken,
    add_schedule,
    remove_schedule,
)
from zoro.autonomy.service import AutonomyService
from zoro.autonomy.triggers import TriggerPoller
from zoro.background import state
from zoro.intelligence.generative.registry import ModelChoice
from zoro.memory.errors import MemoryRefused
from zoro.memory.privacy import clip, one_line
from zoro.persona import templates
from zoro.shell.events import clean
from zoro.task.fuel import tokens

CARD = {"decision": True}  # What a handler returns once a card is open.
RECORDS_SHOWN = 30
MODE_TEXT = {
    "off": "Off: no second check is made. Your own rules still apply.",
    "advisory": "Advisory: a second check is shown on each card and changes nothing.",
    "enforcing": (
        "Strict: a second check can refuse an action before any card, and if it cannot run the "
        "action is stopped. Not measured yet."
    ),
}
_ORDER = {"off": 0, "advisory": 1, "enforcing": 2}
_PROBLEMS = (
    MemoryRefused,
    JournalError,
    QueueError,
    ScheduleDamaged,
    LedgerDamaged,
    LedgerClosed,
    ConfigRefused,
    ResumeNotReady,
)


class Host(Protocol):
    companion: Any
    memory: Any
    jobs: Any

    def _publish(self) -> None: ...
    def _toast_add(self, text: str) -> None: ...
    def _spawn(self, work: Any) -> None: ...
    def idle(self) -> bool: ...
    def has_model(self) -> bool: ...
    def _goes_on(self, why: str) -> None: ...
    def submit(self, command: str) -> None: ...
    def start_planned(
        self,
        state: AgentState,
        *,
        session: Any,
        label: str,
        scope: str | None = None,
        approval: Any = None,
        resume: Any = None,
        seed: bool = True,
        after: Any = None,
        unattended: bool = False,
        use_journal: bool = True,
        use_gate: bool = True,
    ) -> Any: ...
    async def run_fire(self, fire: Fire) -> str: ...

    pause_key: str
    pause_key_setter: Callable[[str | None], Awaitable[bool]] | None

    @property
    def session(self) -> Any: ...


class AutonomyPanel:
    def __init__(self, host: Host, log: Any):
        self._host, self._log = host, log
        self.service: AutonomyService | None = None
        self.problem: str | None = "Autonomy is off"
        self.unfinished: list[RunView] = []
        self.waiting: list[QueueItem] = []
        self.document: Document | None = None
        self.projects: list[dict[str, str]] = []
        self.notices: deque[dict[str, Any]] = deque(maxlen=30)
        self._next_notice = 0
        self._flush: asyncio.Handle | None = None
        self.scheduler: Scheduler | None = None
        self.poller: TriggerPoller | None = None
        self.watcher: ObserveRunner | None = None
        self.reports: list[dict[str, Any]] = []  # What routines did with the window closed.
        self._handlers: dict[str, Callable[[dict[str, Any]], Awaitable[Any]]] = {
            "state": self._state,
            "gate.set": self._gate_set,
            "gate.rules": self._gate_rules,
            "unfinished.resume": self._unfinished_resume,
            "unfinished.resolve": self._unfinished_resolve,
            "unfinished.discard": self._unfinished_discard,
            "queue.open": self._queue_open,
            "queue.resolve": self._queue_resolve,
            "queue.dismiss": self._queue_dismiss,
            "unattended.set": self._unattended_set,
            "background.set": self._background_set,
            "unattended.model": self._unattended_model,
            "schedule.create": self._schedule_create,
            "schedule.remove": self._schedule_remove,
            "schedule.enable": self._schedule_enable,
            "suggestions.set": self._suggestions_set,
            "suggestion.accept": self._suggestion_accept,
            "suggestion.dismiss": self._suggestion_dismiss,
            "suggestions.clear": self._suggestions_clear,
            "observe.start": self._observe_start,
            "observe.pause": self._observe_pause,
            "observe.resume": self._observe_resume,
            "observe.stop": self._observe_stop,
            "observe.clear": self._observe_clear,
            "notices.clear": self._notices_clear,
            "data.wipe": self._data_wipe,
        }

    # ------------------------------------------------------------------ lifecycle

    def attach(self, service: AutonomyService | None) -> None:
        self.service = service
        if service is not None:
            service.observer.listeners.append(self._recorded)
        self.problem = None if service is not None else "Autonomy is off"
        if service is not None and service.problem:
            self.problem = service.problem

    def _recorded(self, _seen: object) -> None:
        """Something was recorded or suggested: show it, at most once per pass of the loop."""
        if self._flush is None:
            self._flush = asyncio.get_running_loop().call_soon(self._publish_now)

    def _publish_now(self) -> None:
        self._flush = None
        self._host._publish()

    async def load(self) -> None:
        """Read what is waiting, start the background parts that are switched on, and say what was
        left unfinished. Nothing here runs a task."""
        service = self.service
        if service is None:
            return
        await self.refresh()
        if self.unfinished:
            self._notice("resume_found", count=len(self.unfinished))
        if self.waiting:
            self._notice("notify_waiting", count=len(self.waiting))
        for report in await asyncio.to_thread(Reports(service.directory).take):
            self.report(report)
        await self._background()
        self._host._publish()

    async def reconcile(self) -> None:
        """At start, before any list is read or anything runs: settle what a crash left between
        a waiting step's records (queue.py). Nothing here runs a step."""
        service = self.service
        if service is None:
            return
        try:
            await service.queue.reconcile()
        except QueueError:
            pass  # The list reports the damage when it is read.

    async def refresh(self) -> None:
        service = self.service
        if service is None:
            return
        try:
            busy = {j.id for j in self._host.jobs.running()}
            left = await service.journal.list_unfinished()
            self.unfinished = [v for v in left if v.run_id not in busy]
        except JournalError:
            self.unfinished = []
        try:
            await service.queue.expire()
            self.waiting = await service.queue.list()
        except QueueError:
            self.waiting = []
        try:
            self.document = await service.schedules.load()
        except ScheduleDamaged:
            self.document = None
        memory = getattr(self._host.memory, "service", None)
        try:
            listed = await memory.list_projects() if memory is not None else []
        except Exception:
            listed = []
        self.projects = [{"id": p["id"], "name": p["name"]} for p in listed][:50]
        await self.plan()

    async def _background(self) -> None:
        """Start the scheduler and the folder watch when the person turned unattended work on."""
        service = self.service
        if service is None or not service.config.unattended.enabled:
            return
        host = self._host
        if self.scheduler is None:
            self.scheduler = Scheduler(
                service.schedules,
                service.ledger,
                host.run_fire,
                clock=service.clock,
                enabled=lambda: service.config.unattended.enabled,
                can_start=host.idle,
                health=Health(service.directory, service.clock, self.report),
            )
            self._host._spawn(self.scheduler.run())
        if self.poller is None:
            self.poller = TriggerPoller(
                self.scheduler,
                service.schedules,
                enabled=lambda: service.config.unattended.enabled,
                now=service.clock,
                # With the background service one listing counts for both (D182).
                remember=service.directory / "folders.json"
                if service.config.unattended.background
                else None,
            )
            self.poller.start()
        self.scheduler.nudge()

    @property
    def background_folder(self) -> Path | None:
        """Where the background service looks, when the person switched it on."""
        service = self.service
        if service is None or not service.config.unattended.background:
            return None
        return state.folder(service.directory.parent)

    async def plan(self) -> None:
        """Tell the background service what to wait for when this window is closed."""
        service, where = self.service, self.background_folder
        if service is not None and where is not None:
            from zoro.background.job import plan

            try:
                await plan(service, where)
            except (OSError, TimeoutError, ScheduleDamaged, LedgerDamaged) as exc:
                self._log.add("failed", f"The background plan was not written ({exc})")

    def report(self, report: Report) -> None:
        self.reports = [row(report), *self.reports][:30]
        if report.status == "done":
            self._notice("notify_scheduled", name=report.name, waiting=report.waiting)
        elif report.status in ("paused", "missed"):
            self._notice("notify_scheduled_missed", name=report.name)
        elif report.status != "unchanged":
            self._notice("notify_scheduled_failed", name=report.name)
        self._host._publish()

    async def _stop_background(self) -> None:
        if self.scheduler is not None:
            self.scheduler.stop()
            self.scheduler = None
        if self.poller is not None:
            await self.poller.stop()
            self.poller = None

    def nudge(self) -> None:
        """A task ended: a deferred scheduled slot may start now."""
        if self.scheduler is not None:
            self.scheduler.nudge()

    async def close(self) -> None:
        await self._stop_background()
        await self._stop_watching()
        if self.service is not None:
            await self.service.close()

    # ------------------------------------------------------------------ the view

    def _tools(self) -> list[Any]:
        session = getattr(self._host, "_session", None)
        return list(session.registry.specs()) if session is not None else []

    def _say(self, kind: str, **slots: Any) -> str:
        return templates.notice(kind, self._host.companion, **slots)

    def _notice(self, kind: str, **slots: Any) -> None:
        self._next_notice += 1
        text = self._say(kind, **slots)
        self.notices.appendleft({"id": self._next_notice, "kind": kind, "text": clean(text)[:240]})

    def view(self) -> dict[str, Any]:
        service = self.service
        if service is None:
            return {"on": False, "problem": self.problem}
        suggestions = [
            {"id": s.id, "text": self._say(s.kind, **s.slots), "goal": s.goal}
            for s in service.suggester.live()
        ]
        seen = service.observer.records()[-RECORDS_SHOWN:]
        return {
            "on": True,
            "problem": self.problem,
            "gate": {
                "mode": service.config.gate.mode,
                "text": MODE_TEXT[service.config.gate.mode],
                "rules": service.config.gate.rules.model_dump(),
                "measured": False,
            },
            "unfinished": [_run_row(v) for v in self.unfinished],
            "waiting": [_item_row(i) for i in self.waiting],
            "unattended": service.config.unattended.enabled,
            "background": {
                "on": service.config.unattended.background,
                "possible": sys.platform == "linux",
                "model": service.config.unattended.model,
                "daily_tokens": service.config.unattended.daily_tokens,
            },
            "reports": list(self.reports),
            "schedules": _schedule_rows(self.document),
            "suggestions": {"on": service.config.suggestions.enabled, "live": suggestions},
            "observe": {
                **service.observer.view(),
                "pause_key": self._host.pause_key,
                "line": (
                    self._say("observe_paused")
                    if service.observer.state == "paused"
                    else self._say(
                        "observe_on", places=", ".join(service.observer.view()["places"])
                    )
                    if service.observer.state == "on"
                    else ""
                ),
                "records": [
                    {
                        "kind": r.kind,
                        "where": r.source,
                        "name": r.name,
                        "time": r.at.strftime("%H:%M"),
                    }
                    for r in reversed(seen)
                ],
            },
            "notices": list(self.notices),
            "projects": list(self.projects),
            "tools": [
                {"name": spec.name, "write": str(spec.risk) != "read"} for spec in self._tools()
            ],
        }

    # ------------------------------------------------------------------ requests

    async def request(self, action: str, params: dict[str, Any]) -> dict[str, Any]:
        """{"ok": True, "data": ...}, {"ok": True, "decision": True} (a card is open) or
        {"ok": False, "error": text}."""
        try:
            action, params = parse(action, params)
        except ValueError:
            return {"ok": False, "error": "That request was not valid"}
        handler = self._handlers.get(action)
        if handler is None:
            return {"ok": False, "error": "That request was not valid"}
        if self.service is None:
            return {"ok": False, "error": self.problem or "Autonomy is off"}
        try:
            data = await handler(params)
        except _PROBLEMS as exc:
            return {"ok": False, "error": str(exc)[:200]}
        except KeyError:  # A record that is gone (settled, deleted) by the time it was asked for.
            return {"ok": False, "error": "That item is no longer there"}
        if data is CARD:
            return {"ok": True, "decision": True}
        self._host._publish()
        return {"ok": True, "data": data}

    def _svc(self) -> AutonomyService:
        assert self.service is not None
        return self.service

    def _card(
        self,
        kind: str,
        facts: list[tuple[str, str]],
        slots: dict[str, Any],
        apply: Callable[[], Awaitable[str]],
    ) -> dict[str, bool]:
        async def done() -> str:
            try:
                text = await apply()
            except _PROBLEMS as exc:
                raise MemoryRefused(str(exc)[:200]) from exc
            await self.refresh()
            return text

        self._host.memory.ask(kind, facts, slots, done)
        return CARD

    async def _state(self, params: dict[str, Any]) -> dict[str, Any]:
        await self.refresh()
        return self.view()

    # ---- the write check (7.1)

    async def _gate_set(self, params: dict[str, Any]) -> Any:
        service, new = self._svc(), params["mode"]
        old = service.config.gate.mode
        if new == old:
            return {"mode": new}

        async def apply() -> str:
            service.set_mode(new)
            await service.save()
            return f"Write check: {new}"

        if new != "enforcing" and _ORDER[new] > _ORDER[old]:
            self._say_ok(await apply())
            return {"mode": new}
        kind = "gate.enforce" if new == "enforcing" else "gate.loosen"
        return self._card(
            kind,
            [
                ("Now", MODE_TEXT[old]),
                ("After", MODE_TEXT[new]),
                (
                    "What happens",
                    "Saved. It applies from the next action. You still approve every change.",
                ),
            ],
            {},
            apply,
        )

    def _say_ok(self, text: str) -> None:
        self._host._toast_add(text)

    async def _gate_rules(self, params: dict[str, Any]) -> Any:
        service = self._svc()
        new = GateRules.model_validate(params["rules"])
        old = service.config.gate.rules

        async def apply() -> str:
            service.set_rules(new)
            await service.save()
            return "Your rules were saved"

        if not loosens(old, new):
            self._say_ok(await apply())
            return {"saved": True}
        return self._card(
            "gate.loosen",
            [
                ("Now", _rules_text(old)),
                ("After", _rules_text(new)),
                ("What happens", "Saved. A rule you remove no longer stops anything."),
            ],
            {},
            apply,
        )

    # ---- unfinished tasks (7.2)

    async def _unfinished_resume(self, params: dict[str, Any]) -> Any:
        service, host = self._svc(), self._host
        if not host.idle():
            raise MemoryRefused("Do that between tasks")
        view = await service.journal.load(params["id"])
        session = host.session
        tools = {spec.name for spec in session.registry.specs()}
        # A goal that was too long to keep whole is never given to a model in part.
        goes_on = host.has_model() and bool(view.whole or len(view.goal) < GOAL_CHARS - 1)
        steps = plan_resume(view, tools, goes_on)
        provider = ResumeProvider(view, steps, tools, hand_over=goes_on)
        config = resume_config(len(steps), session.config)
        if goes_on:  # D211: the open steps first, then the person's model does the rest.
            tell = host._goes_on
            replaced = dataclasses.replace(session, first=(provider, config, tell))
        else:
            replaced = dataclasses.replace(session, model=provider, config=config)
        host.start_planned(
            AgentState(goal=(view.whole or view.goal) if goes_on else resume_goal(view)),
            session=replaced,
            resume=ResumeHandle(view.run_id, provider, view),
            scope=view.project_id,
            label=f"Resuming: {clip(one_line(view.goal), 80)}",
            seed=False,
        )
        return {"started": len(steps)}

    async def _unfinished_resolve(self, params: dict[str, Any]) -> Any:
        service = self._svc()
        view = await service.journal.load(params["id"])
        step = next((a for a in view.actions if a.id == params["step"]), None)
        if step is None or step.state != "uncertain":
            raise MemoryRefused("That step is not waiting for an answer")
        choice = params["choice"]

        async def apply() -> str:
            await service.journal.resolve(view.run_id, step.id, choice)
            return "Recorded. " + (
                "That step is skipped." if choice == "done" else "I will ask about it again."
            )

        return self._card(
            "resume.mark_done" if choice == "done" else "resume.mark_not_done",
            [
                ("Step", _action_text(step)),
                (
                    "What happened",
                    "Zoro stopped while this step was running, so nobody can tell if it happened.",
                ),
                (
                    "What happens",
                    "Your answer is saved. "
                    + (
                        "The step is treated as done and never run again."
                        if choice == "done"
                        else "The step is prepared again and shown on a normal approval card."
                    ),
                ),
            ],
            {},
            apply,
        )

    async def _unfinished_discard(self, params: dict[str, Any]) -> Any:
        service = self._svc()
        view = await service.journal.load(params["id"])
        steps = len(view.actions)

        async def apply() -> str:
            await service.journal.discard(view.run_id)
            return "That unfinished task was forgotten"

        return self._card(
            "resume.discard",
            [
                ("Task", clip(one_line(view.goal), 200)),
                ("What happens", "Its recorded steps are deleted. Nothing is run."),
            ],
            {"steps": steps},
            apply,
        )

    # ---- waiting steps (7.3)

    async def _queue_open(self, params: dict[str, Any]) -> Any:
        service, host = self._svc(), self._host
        if not host.idle():
            raise MemoryRefused("Do that between tasks")
        item = await service.queue.get(params["id"])
        if item.status != "waiting":
            raise MemoryRefused(_ITEM_WHY.get(item.status, "That step can't be opened"))
        if not item.resumable or item.args is None:
            raise MemoryRefused("I can't redo this kind of step; dismiss it or do it yourself")
        session = host.session
        tools = {spec.name for spec in session.registry.specs()}
        if item.tool not in tools:
            raise MemoryRefused(f"This session has no {item.tool} tool")
        step = ResumeStep(item.id, item.tool, dict(item.args), item.target, item.page, item.summary)
        goal = item.goal or f"A waiting step from {item.schedule_name}"
        view = RunView(item.run_id or "0" * 32, goal, None, "queue", item.created, False, False)
        provider = ResumeProvider(view, [step], tools)
        state = AgentState(goal=clip(goal, 400))
        # D104: the item is linked to this run durably before anything runs, and it is the one
        # write-ahead record of the step (attempt before the effect, effected after).
        await service.queue.begin(item.id, state.task_id)
        replaced = dataclasses.replace(
            session,
            model=provider,
            registry=QueueStepRegistry(session.registry, service.queue, item.id),
            config=resume_config(1, session.config),
        )

        async def after(done: AgentState) -> None:
            outcome = await settle_after(service.queue, item.id, done)
            if outcome == "uncertain":
                self._notice("queue_uncertain")
            await self.refresh()

        try:
            host.start_planned(
                state,
                session=replaced,
                scope=None,
                label=f"Waiting step from {item.schedule_name}",
                seed=False,
                after=after,
                use_journal=False,
            )
        except BaseException:
            await service.queue.release(item.id)
            raise
        return {"started": True}

    async def _queue_resolve(self, params: dict[str, Any]) -> Any:
        service = self._svc()
        item = await service.queue.get(params["id"])
        if item.status != "uncertain":
            raise MemoryRefused("That step is not waiting for an answer")
        choice = params["choice"]

        async def apply() -> str:
            await service.queue.resolve(item.id, choice)
            if choice == "done":
                await service.queue.settle(item.id, "done")
                return "Recorded. That step is treated as done."
            return "Recorded. It waits again; opening it shows a normal approval card."

        return self._card(
            "resume.mark_done" if choice == "done" else "resume.mark_not_done",
            [
                ("Step", f"{item.tool}: {item.summary}"),
                (
                    "What happened",
                    "Zoro stopped while this step was running, so nobody can tell if it happened.",
                ),
                (
                    "What happens",
                    "Your answer is saved. "
                    + (
                        "The step is treated as done and never run again."
                        if choice == "done"
                        else "It waits again; opening it prepares it again on a normal card."
                    ),
                ),
            ],
            {},
            apply,
        )

    async def _queue_dismiss(self, params: dict[str, Any]) -> Any:
        service = self._svc()
        item = await service.queue.get(params["id"])

        async def apply() -> str:
            await service.queue.settle(item.id, "removed")
            return "That waiting step was dropped"

        return self._card(
            "queue.discard",
            [
                ("Waiting step", f"{item.tool}: {item.summary}"),
                ("What happens", "It is removed from the list. Nothing is run."),
            ],
            {},
            apply,
        )

    # ---- scheduled tasks (7.3)

    async def _unattended_set(self, params: dict[str, Any]) -> Any:
        service = self._svc()
        if not params["on"]:
            service.config.unattended.enabled = False
            await service.save()
            await self._stop_background()
            await self._plan_nothing()
            self._say_ok("Scheduled tasks are off")
            return {"on": False}

        async def apply() -> str:
            service.config.unattended.enabled = True
            await service.save()
            await self._background()
            await self.plan()
            return "Scheduled tasks are on"

        return self._card(
            "unattended.on",
            [
                (
                    "What happens",
                    "Tasks you schedule may start while you are away. They can only read. "
                    "Anything that would change something waits for you as a card; nothing is "
                    "done without your yes. You can turn this off at any time.",
                )
            ],
            {},
            apply,
        )

    async def _plan_nothing(self) -> None:
        where = self.background_folder
        if where is not None:
            await asyncio.to_thread(state.plan, where, None, ())

    async def _background_set(self, params: dict[str, Any]) -> Any:
        """The systemd user service (D182). Off removes it again."""
        service = self._svc()
        from zoro.background import unit

        if not params["on"]:
            await self._plan_nothing()
            await unit.off()
            service.config.unattended.background = False
            await service.save()
            self._say_ok("Zoro no longer works with its window closed")
            return {"on": False}

        async def apply() -> str:
            problem = await unit.on(state.folder(service.directory.parent))
            if problem is not None:
                return problem
            service.config.unattended.background = True
            await service.save()
            await self._stop_background()
            await self._background()
            await self.plan()
            return "Zoro now waits in the background, also with its window closed"

        return self._card(
            "background.on",
            [
                (
                    "What happens",
                    "A small program of Zoro starts when you sign in to this computer. It waits "
                    "for your timers, downloads and scheduled tasks. It has no window, no model "
                    "and no key; scheduled tasks can only read, as always.",
                ),
                ("What is added", f"One file: {unit.path()}. Turning this off removes it."),
            ],
            {},
            apply,
        )

    async def _unattended_model(self, params: dict[str, Any]) -> Any:
        service = self._svc()
        if params["model"]:
            choice = ModelChoice.parse(params["model"])
            if choice.adapter == "engine":
                raise MemoryRefused("Scheduled tasks do not use a subscription program")
        service.config.unattended.model = params["model"]
        service.config.unattended.daily_tokens = params["daily_tokens"]
        await service.save()
        self._say_ok("Saved")
        return {}

    async def _schedule_create(self, params: dict[str, Any]) -> Any:
        service, host = self._svc(), self._host
        scope = Scope.model_validate(params["scope"])
        known = {spec.name: spec for spec in host.session.registry.specs()}
        unknown = [t for t in scope.tools if t not in known]
        if unknown:
            raise MemoryRefused(f"This session has no tool called {unknown[0]}")
        project = params.get("project_id")
        project_name = "none"
        if project is not None:
            found = await host.memory.service.get_project(project) if host.memory.service else None
            if found is None:
                raise MemoryRefused("That project does not exist")
            project_name = found["name"]
        fields = {k: v for k, v in params.items() if k != "scope"}
        schedule = Schedule.model_validate(
            {
                **fields,
                "id": uuid4().hex,
                "scope": scope.name,
                "created": service.clock().isoformat(),
            }
        )
        doc = await service.schedules.load()
        if len(doc.schedules) >= 20 or any(
            s.name.casefold() == schedule.name.casefold() for s in doc.schedules
        ):
            raise MemoryRefused("That name is taken, or there are too many scheduled tasks")
        try:
            add_schedule(doc, schedule, scope)  # Refuses a scope name another schedule has.
        except ScopeTaken as exc:
            raise MemoryRefused(str(exc)) from None
        tools = ", ".join(
            t + (" (waits for you)" if str(known[t].risk) != "read" else "") for t in scope.tools
        )

        async def apply() -> str:
            fresh = await service.schedules.load()
            try:  # Checked again: the name may have been taken while the card was open.
                updated = add_schedule(fresh, schedule, scope)
            except (ScopeTaken, ValueError):
                return "Not added: that scope name or schedule name is now taken"
            await service.schedules.save(updated)
            await self.plan()
            if self.scheduler is not None:
                self.scheduler.nudge()
            return "Scheduled task added"

        return self._card(
            "schedule.create",
            [
                ("Name", schedule.name),
                ("Goal", schedule.goal),
                ("When", _when_text(schedule)),
                ("Tools", tools or "none"),
                ("Project", project_name),
                ("Folder it may read", schedule.folder or "none"),
                ("Only when this page changes", schedule.page or "no page"),
                ("Uses", daily_use(schedule, service.config.unattended.daily_tokens)),
                (
                    "What happens",
                    "It is saved. It runs only while scheduled tasks are on, and then while you "
                    "are away: it reads, and anything that would change something waits for you.",
                ),
            ],
            {"tools": len(scope.tools)},
            apply,
        )

    async def _schedule_remove(self, params: dict[str, Any]) -> Any:
        service = self._svc()
        doc = await service.schedules.load()
        found = next((s for s in doc.schedules if s.id == params["id"]), None)
        if found is None:
            raise MemoryRefused("There is no such scheduled task")

        async def apply() -> str:
            fresh = await service.schedules.load()
            await service.schedules.save(remove_schedule(fresh, found.id))
            await self.plan()
            return "Scheduled task removed"

        return self._card(
            "schedule.delete",
            [
                ("Schedule", f"{found.name}: {found.goal}"),
                ("What happens", "It is deleted and will not run again."),
            ],
            {},
            apply,
        )

    async def _schedule_enable(self, params: dict[str, Any]) -> Any:
        service = self._svc()
        doc = await service.schedules.load()
        found = next((s for s in doc.schedules if s.id == params["id"]), None)
        if found is None:
            raise MemoryRefused("There is no such scheduled task")

        async def apply() -> str:
            fresh = await service.schedules.load()
            for s in fresh.schedules:
                if s.id == found.id:
                    s.enabled = params["on"]
            await service.schedules.save(fresh)
            await self.plan()
            return "Scheduled task " + ("on" if params["on"] else "off")

        if not params["on"]:
            self._say_ok(await apply())
            await self.refresh()
            return {"on": False}
        return self._card(
            "schedule.enable",
            [
                ("Schedule", f"{found.name}: {found.goal}"),
                ("What happens", "It may run again, while you are away and read-only."),
            ],
            {},
            apply,
        )

    # ---- suggestions and watching (7.4)

    async def _suggestions_set(self, params: dict[str, Any]) -> Any:
        service = self._svc()
        if not params["on"]:
            service.config.suggestions.enabled = False
            await service.save()
            service.suggester.clear()
            return {"on": False}

        async def apply() -> str:
            service.config.suggestions.enabled = True
            await service.save()
            return "Suggestions are on"

        return self._card(
            "suggestions.on",
            [
                (
                    "What happens",
                    "While you are watched (and only then), I may offer a sentence such as "
                    "'tidy these new files'. A suggestion does nothing by itself; if you tap it, "
                    "it becomes an ordinary task and every change still asks you.",
                )
            ],
            {},
            apply,
        )

    async def _suggestion_accept(self, params: dict[str, Any]) -> Any:
        service, host = self._svc(), self._host
        found = service.suggester.get(params["id"])
        if found is None:
            raise MemoryRefused("That suggestion is gone")
        if not host.idle():
            raise MemoryRefused("Do that between tasks")
        service.suggester.dismiss(found.id)
        host.submit(
            found.goal
        )  # Exactly as if it had been typed: the normal path, every write asks.
        return {"started": True}

    async def _suggestion_dismiss(self, params: dict[str, Any]) -> Any:
        return {"dismissed": self._svc().suggester.dismiss(params["id"])}

    async def _suggestions_clear(self, params: dict[str, Any]) -> Any:
        return {"cleared": self._svc().suggester.clear()}

    async def _observe_start(self, params: dict[str, Any]) -> Any:
        service = self._svc()
        scope = ObserveScope.model_validate(params)
        if service.observer.state != "off":
            raise MemoryRefused("Watching is already on")

        async def apply() -> str:
            setter = self._host.pause_key_setter
            if setter is not None and not await setter(self._host.pause_key):
                raise MemoryRefused(
                    f"I can't start watching: the pause key {self._host.pause_key} is used by "
                    "another program"
                )
            service.observer.start(scope)
            if self.watcher is None:
                self.watcher = ObserveRunner(service.observer)
            await self.watcher.begin()
            self.watcher.start()
            self._notice("observe_on", places=", ".join(service.observer.view()["places"]))
            return "Watching started"

        places = [label(f) for f in scope.folders] + list(scope.apps)
        return self._card(
            "observe.start",
            [
                ("Watching", ", ".join(places)),
                (
                    "What is noted",
                    "New file names in those folders, and when those apps come to the front. "
                    "Never file contents, window titles or anything on screen.",
                ),
                (
                    "What happens",
                    "Kept in memory only, until you stop or close Zoro. A visible bar shows "
                    "while it is on, and one key pauses it. It never acts; suggestions are "
                    "only sentences.",
                ),
            ],
            {"folders": len(scope.folders), "apps": len(scope.apps)},
            apply,
        )

    async def _observe_pause(self, params: dict[str, Any]) -> Any:
        self._svc().observer.pause()
        return {"state": self._svc().observer.state}

    async def _observe_resume(self, params: dict[str, Any]) -> Any:
        service = self._svc()
        service.observer.resume()
        if self.watcher is not None and service.observer.state == "on":
            await self.watcher.begin()  # What happened while paused is not recorded.
        return {"state": service.observer.state}

    async def _observe_stop(self, params: dict[str, Any]) -> Any:
        service = self._svc()
        await self._stop_watching()
        service.observer.stop()
        service.suggester.clear()
        return {"state": "off"}

    async def _stop_watching(self) -> None:
        if self.watcher is not None:
            await self.watcher.stop()
            self.watcher = None
        setter = self._host.pause_key_setter
        if setter is not None:
            await setter(None)  # The pause key exists only while watching.

    def pause_from_key(self) -> None:
        """The pause key was pressed (it can only pause). Resuming is a button in the window."""
        service = self.service
        if service is not None and service.observer.state == "on":
            service.observer.pause()
            self._host._publish()

    async def _observe_clear(self, params: dict[str, Any]) -> Any:
        return {"cleared": self._svc().observer.clear()}

    async def _data_wipe(self, params: dict[str, Any]) -> Any:
        """Rule 20: everything this page keeps can be deleted. Settings stay (not records)."""
        service = self._svc()
        await self.refresh()
        counts = {
            "unfinished": len(self.unfinished),
            "waiting": len(self.waiting),
            "schedules": len(self.document.schedules) if self.document else 0,
        }

        async def apply() -> str:
            await self._stop_background()
            await self._stop_watching()
            service.config.unattended.enabled = False
            try:
                await service.save()
            except ConfigRefused:
                pass  # A damaged settings file is left alone; the records are still deleted.
            await self._plan_nothing()
            await service.wipe()
            self.notices.clear()
            self.reports.clear()
            return "Everything on the autonomy page was deleted"

        return self._card(
            "autonomy.wipe",
            [
                (
                    "What happens",
                    "Unfinished task records, waiting steps, scheduled tasks and their run "
                    "records are deleted, scheduled work is turned off and watching stops. Your "
                    "write check settings and rules stay. Nothing is run.",
                )
            ],
            counts,
            apply,
        )

    async def _notices_clear(self, params: dict[str, Any]) -> Any:
        self.notices.clear()
        return {"cleared": True}

    # ------------------------------------------------------------------ after a scheduled run

    def after_fire(self, fire: Fire, ran: AgentState, ask: AwayApproval) -> None:
        done = ran.status == Status.COMPLETED
        why = ran.failures[-1].message if ran.failures else ""
        text = (ran.final_result or "") if done else why
        if done and not ask.queued and not unread(ran):
            health = Health(self._svc().directory, self._svc().clock, self.report)
            if health.same_answer(fire.schedule, text):
                self._host._spawn(self._after_fire_refresh())
                return  # D210: nothing is new, so nobody is disturbed.
        self.report(
            Report(
                at=now_text(self._svc().clock()),
                name=fire.schedule.name,
                status="done" if done else "failed",
                text=with_unread(text, ran)[:2000],
                waiting=ask.queued,
                tokens=tokens(ran.usage) or 0,
            )
        )
        if self.notices:
            self._host._toast_add(self.notices[0]["text"])
        self._host._spawn(self._after_fire_refresh())

    async def _after_fire_refresh(self) -> None:
        await self.refresh()
        self._host._publish()


# ------------------------------------------------------------------ rows for the window


def _action_text(action: ActionView) -> str:
    where = f" on {action.page}" if action.page else ""
    return clip(f"{action.tool}: {action.summary}{where}", 400)


def _run_row(view: RunView) -> dict[str, Any]:
    return {
        "id": view.run_id,
        "goal": clip(one_line(view.goal), 200),
        "started": view.started[:16].replace("T", " "),
        "status": view.status,
        "damaged": view.damaged,
        "steps": [
            {
                "id": a.id,
                "text": _action_text(a),
                "state": a.state,
                "redo": a.resumable,
                "why": a.why,
            }
            for a in view.actions
        ],
    }


_ITEM_WHY = {
    "opened": "This step is being prepared again.",
    "uncertain": (
        "This step was started and may have happened. It will not run again by itself; "
        "say whether it happened."
    ),
    "effected": "This step already ran.",
    "expired": "This step expired, so it will not run. Drop it, or do it yourself.",
}


def _item_row(item: QueueItem) -> dict[str, Any]:
    waiting = item.status == "waiting"
    return {
        "id": item.id,
        "from": item.schedule_name,
        "text": clip(f"{item.tool}: {item.summary}", 400),
        "page": item.page,
        "state": item.status,
        "redo": waiting and item.resumable,
        "why": item.why if waiting else _ITEM_WHY.get(item.status, item.why),
        "created": item.created[:16].replace("T", " "),
    }


def _when_text(schedule: Schedule) -> str:
    if schedule.kind == "interval":
        seconds = schedule.every_s or 0
        return f"every {seconds // 3600} h" if seconds % 3600 == 0 else f"every {seconds // 60} min"
    if schedule.kind == "daily":
        names = "Mon Tue Wed Thu Fri Sat Sun".split()
        days = (
            "every day"
            if len(schedule.days) == 7
            else ", ".join(names[d] for d in sorted(schedule.days))
        )
        return f"daily at {schedule.at} ({days})"
    if schedule.kind == "once":
        return f"once, at {schedule.when}"
    spec = schedule.trigger
    extensions = f" ({', '.join(spec.extensions)})" if spec and spec.extensions else ""
    return f"when a new file appears in {spec.path if spec else '?'}{extensions}"


def _schedule_rows(doc: Document | None) -> list[dict[str, Any]]:
    if doc is None:
        return []
    return [
        {
            "id": s.id,
            "name": s.name,
            "goal": clip(s.goal, 300),
            "when": _when_text(s),
            "tools": list(doc.scopes[s.scope].tools),
            "enabled": s.enabled,
            "project": s.project_id,
            "missed": s.missed,
        }
        for s in doc.schedules
    ]


def _rules_text(rules: GateRules) -> str:
    parts = [
        f"{name.replace('_', ' ')}: {', '.join(values)}"
        for name in ("block_tools", "block_paths", "block_words", "block_sites")
        if (values := getattr(rules, name))
    ]
    if rules.max_writes_per_task is not None:
        parts.append(f"at most {rules.max_writes_per_task} changes per task")
    return "; ".join(parts) or "no rules"
