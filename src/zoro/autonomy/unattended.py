"""One routine without a window (D182). The same three layers as with it: only the tools of its
scope, no effect of any write, and an approval that always says no and keeps the proposal
(away.py). On top of them: nothing of the desktop, the clipboard, the person's own browser profile
or tool servers exists here, and the day's tokens are limited."""

import json
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from pathlib import Path

from zoro.agent.runtime import RuntimeConfig
from zoro.agent.state import AgentState, Status
from zoro.autonomy.away import AwayApproval, AwayRegistry
from zoro.autonomy.files import one_at_a_time, write_atomic
from zoro.autonomy.health import Health, unread, with_unread
from zoro.autonomy.reports import Report, Reports, now_text
from zoro.autonomy.scheduler import Fire
from zoro.autonomy.service import AutonomyService
from zoro.autonomy.spent import Spent
from zoro.contracts import exception_chain
from zoro.engines.base import engine_of
from zoro.session import Session, run_goal
from zoro.task.fuel import Fuel, FueledProvider
from zoro.telemetry import event
from zoro.tools.base import ToolCall, ToolError
from zoro.tools.registry import ToolRegistry

MOST_PER_RUN = 100_000
NO_PLAN = (
    "It did not run. Routines do not use a subscription program. Choose an API key, ChatGPT or a "
    "model on this computer for them"
)
LIMIT = "It did not run. Today's tokens for routines are used up"

Opener = Callable[[RuntimeConfig, Path | None], AbstractAsyncContextManager[Session]]


class Pages:
    """Whether a page changed since the last look. Only a hash of its text is kept."""

    def __init__(self, folder: Path):
        self._path, self._lock = folder / "pages.json", folder / ".lock"

    def _known(self) -> dict[str, str]:
        try:
            known = json.loads(self._path.read_bytes())
        except (OSError, ValueError):
            return {}
        return known if isinstance(known, dict) else {}

    def changed(self, schedule_id: str, mark: str) -> bool:
        """The first look is where the watching begins: nothing has changed yet."""
        with one_at_a_time(self._lock):
            old = self._known().get(schedule_id)
        if old is None:
            self.keep(schedule_id, mark)
        return old is not None and old != mark

    def keep(self, schedule_id: str, mark: str) -> None:
        """The person was told about this state of the page. Not called when the run failed, so a
        change is never lost to a full day's limit or a network problem: the next look sees it."""
        with one_at_a_time(self._lock):
            known = self._known()
            known.pop(schedule_id, None)
            known[schedule_id] = mark
            write_atomic(self._path, json.dumps(dict(list(known.items())[-50:])).encode())


async def page_mark(registry: ToolRegistry, fire: Fire) -> str:
    """Read the routine's page by code: a hash of its text. No model sees it here."""
    from zoro.tools.web.tools import ReadResult  # It brings the browser library: only when used.

    assert fire.schedule.page is not None
    name = next((t.name for t in registry.specs() if t.name == "web.read"), None)
    if name is None or name not in fire.scope.tools:
        raise ToolError("tool_not_in_scope", "This routine may not read web pages")
    call = ToolCall(name=name, arguments={"urls": [fire.schedule.page]})
    seen = await registry.prepare(call).execute()
    if not isinstance(seen, ReadResult):
        raise ToolError("tool_not_in_scope", "This routine may not read web pages")
    page = seen.sources[0]
    if page.error is not None:  # A lost connection is not a change of the page.
        raise ToolError("page_not_read", page.error)
    return seen.marks[0]


async def run(service: AutonomyService, fire: Fire, opener: Opener) -> Report:
    schedule, unattended = fire.schedule, service.config.unattended
    spent = Spent(service.directory, service.clock)
    folder = schedule.folder or (schedule.trigger.path if schedule.trigger is not None else None)
    config = RuntimeConfig(
        max_iterations=schedule.max_iterations, timeout_seconds=float(schedule.timeout_s)
    )

    def told(status: str, text: str, waiting: int = 0, tokens: int = 0) -> Report:
        return Report(
            at=now_text(service.clock()),
            name=schedule.name,
            status=status,
            text=text,
            waiting=waiting,
            tokens=tokens,
        )

    pages, mark = Pages(service.directory), ""
    if spent.used() + 1000 > unattended.daily_tokens:
        return told("limit", LIMIT)
    try:
        async with opener(config, Path(folder) if folder else None) as session:
            if engine_of(session.model) is not None:
                return told("refused", NO_PLAN)
            if schedule.page is not None:
                mark = await page_mark(session.registry, fire)
                if not pages.changed(schedule.id, mark):
                    return told("unchanged", "The page did not change, so no model was asked")
            allowance = spent.take(unattended.daily_tokens, MOST_PER_RUN)
            if not allowance:
                return told("limit", LIMIT)
            fuel = Fuel(allowance)
            state = AgentState(goal=schedule.goal)
            ask = AwayApproval(
                service.queue,
                state,
                schedule_id=schedule.id,
                schedule_name=schedule.name,
                slot=fire.slot,
            )
            session.registry = AwayRegistry(session.registry, fire.scope, state)
            session.model = FueledProvider(session.model, fuel)
            session.config = config
            try:
                await run_goal(session, state, ask, project_id=schedule.project_id)
            finally:
                spent.give_back(allowance - fuel.used)
    except ToolError as exc:
        where = f"Could not be read: {schedule.page}. " if schedule.page and not mark else ""
        return told("failed", where + str(exc))
    except Exception as exc:  # Fixed words: the text of an error may hold anything.
        event("routine_failed", schedule=schedule.id, reason=exception_chain(exc))
        return told("failed", f"It stopped ({exception_chain(exc)})")
    if state.status is Status.COMPLETED:
        if mark:
            pages.keep(schedule.id, mark)
        answer = state.final_result or ""
        health = Health(service.directory, service.clock, lambda _: None)
        if health.same_answer(schedule, answer) and not ask.queued and not unread(state):
            return told("unchanged", "It found what it had found before", tokens=fuel.used)
        return told("done", with_unread(answer, state), ask.queued, fuel.used)
    why = state.failures[-1].message if state.failures else "It did not finish"
    return told("failed", with_unread(why, state), ask.queued, fuel.used)


def runner(
    service: AutonomyService, opener: Opener, told: Callable[[Report], None]
) -> Callable[[Fire], Awaitable[str]]:
    reports = Reports(service.directory)

    async def one(fire: Fire) -> str:
        report = await run(service, fire, opener)
        if report.status != "unchanged":
            reports.add(report)
        told(report)
        return "done" if report.status in ("done", "unchanged") else "failed"

    return one
