"""The shell's knights window logic (D113-D114).

Knights are OFF. The person starts one multi-agent task explicitly: `start` opens a `knights.start`
decision card (click only, arming delay, Not now first); only a yes runs the task, and nothing
stores "knights on". Every knight's write asks on the normal approval card, one at a time, with
the knight's name, role, task and subgoal shown as facts. Nothing here approves: approving a
card still goes through `ShellCore.approve(call_id)` for that exact call. Cancelling only narrows
and applies at once. The desktop and microphone leases are one manager for the whole shell.

D117: knights run only inside Phase 8 isolation (no isolation, no knights; never a host fallback),
each knight's writes go through the same Phase 7 journal and write gate as a normal task, and the
identity recorded for each knight is the model the person selected, never a placeholder.
"""

import json
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

from zoro.engines.base import engine_of
from zoro.knights.approvals import ApprovalBroker, KnightTicket
from zoro.knights.coordinator import Coordinator, Plan, PlanRefused, parse_plan
from zoro.knights.leases import LeaseManager
from zoro.knights.limits import KnightSettings, TaskLimits
from zoro.knights.requests import StartParams, parse
from zoro.knights.runtime import ResourceFactory
from zoro.knights.session import BROWSER_TOOLS
from zoro.memory.errors import MemoryRefused
from zoro.persona import templates
from zoro.shell.events import clean

UNAVAILABLE = "Helpers aren't available in this window"
ISOLATION_REQUIRED = (
    "Knights need Phase 8 isolation (start Zoro with --phase8-config); "
    "they never run on this computer directly"
)
MODEL_REQUIRED = "Choose a model first"
BROWSER_UNAVAILABLE = (
    "Knights can't have a browser: the isolated browser is not ready ({code}). Nothing started; "
    "there is no browser on this computer to use instead"
)
OFF_NOTE = (
    "Helpers are off. You can start one task with several helpers; they stop when it ends. "
    "Knights have not been measured yet."
)


class Host(Protocol):
    companion: Any
    memory: Any

    def _publish(self) -> None: ...
    def idle(self) -> bool: ...
    def cancel(self) -> None: ...
    def knight_model(self) -> tuple[str, str] | None: ...
    def phase7(self) -> tuple[Any, Any]: ...
    def start_knights(self, goal: str, coordinator: Coordinator, plan: Plan) -> Any: ...
    async def _ask_knight(self, ticket: KnightTicket, coordinator: Coordinator) -> Any: ...

    @property
    def session(self) -> Any: ...


class KnightsPanel:
    def __init__(self, host: Host, log: Any):
        self._host, self._log = host, log
        # Set by the app: the trusted per-knight resource factory and the tools it provides.
        self.factory_maker: Callable[[Any], ResourceFactory] | None = None
        self.tools_of: Callable[[Any], tuple[str, ...]] | None = None
        # D118: readiness of the pinned isolated browser (None means ready, else a code).
        self.browser_check: Callable[[Any], Awaitable[str | None]] | None = None
        self.limits = TaskLimits()
        self.leases = LeaseManager()
        self.broker = ApprovalBroker()
        self.coordinator: Coordinator | None = None
        self.last: dict[str, Any] | None = None

    @property
    def available(self) -> bool:
        return self.factory_maker is not None and self.tools_of is not None

    def _tools(self) -> tuple[str, ...]:
        """The isolated tools knights may use in this session; empty without Phase 8."""
        if self.tools_of is None:
            return ()
        try:
            session = self._host.session
        except AssertionError:
            return ()
        return tuple(self.tools_of(session)) if session is not None else ()

    async def request(self, action: str, params: dict[str, Any]) -> dict[str, Any]:
        try:
            action, parsed = parse(action, params)
        except ValueError:
            return {"ok": False, "error": "That request was not valid"}
        if action == "state":
            return {"ok": True, "data": self.view()}
        if action == "cancel":
            if self.coordinator is None or self.coordinator.state not in {"running", "planning"}:
                return {"ok": False, "error": "No knights are running"}
            self._log.add("cancel", "Stopping every knight; nothing more will run")
            self._host.cancel()
            return {"ok": True, "data": {}}
        try:
            return await self._start(parsed)
        except (MemoryRefused, PlanRefused) as exc:
            return {"ok": False, "error": str(exc)}

    async def _start(self, params: StartParams) -> dict[str, Any]:
        host = self._host
        if not self.available:
            raise MemoryRefused(UNAVAILABLE)
        if not host.idle():
            raise MemoryRefused("Do that between tasks")
        assert self.tools_of is not None and self.factory_maker is not None
        tools = list(self._tools())
        if not tools:
            raise MemoryRefused(ISOLATION_REQUIRED)  # Never a host browser or host shell.
        identity = host.knight_model()
        if identity is None:
            raise MemoryRefused(MODEL_REQUIRED)
        provider, model = identity
        if engine_of(provider) is not None:
            raise MemoryRefused(
                "Helpers do not work with a subscription program. Choose ChatGPT, an API key or a "
                "model on this computer first"
            )
        if params.browser:
            check = self.browser_check
            problem = await check(host.session) if check is not None else None
            if check is None:
                problem = "browser_runtime_unavailable"
            if problem is not None:
                # Refused before any card; never a host browser instead.
                raise MemoryRefused(BROWSER_UNAVAILABLE.format(code=problem))
            tools.extend(BROWSER_TOOLS)
        plan = parse_plan(
            {
                "subgoals": [
                    {
                        "subgoal_id": f"part-{index + 1}",
                        "goal": f"{params.goal}\nYour part: {part}"[:2000],
                        "tools": tools,
                        "provider": provider,
                        "model": model,
                    }
                    for index, part in enumerate(params.subgoals)
                ]
            }
        )
        limits = self.limits
        facts = [
            ("Goal", params.goal),
            ("Subgoals", "\n".join(f"{i + 1}. {p}" for i, p in enumerate(params.subgoals))),
            (
                "Limits",
                f"{len(params.subgoals)} knights, at most {limits.max_concurrent} at once; "
                f"{limits.model_calls} model calls, {limits.tool_calls} tool calls and "
                f"{int(limits.wall_s)} s for the whole task",
            ),
            ("Model", f"{provider}:{model}"),
            (
                "Browser",
                "Each knight gets its own isolated browser (Phase 8); no browser on this computer"
                if params.browser
                else "None",
            ),
            (
                "What happens",
                "Each knight works in its own isolated folder with its own isolated terminal"
                + (" and its own isolated browser" if params.browser else "")
                + " (Phase 8). Every command or page action that changes something asks you on a "
                "card that names the knight. Knights stop when this task ends.",
            ),
        ]
        factory = self.factory_maker

        async def apply() -> str:
            if not host.idle():
                raise MemoryRefused("Do that between tasks")
            journal, gate = host.phase7()  # The same journal and write gate as a normal task.
            coordinator = Coordinator(
                params.goal,
                settings=KnightSettings(enabled=True),  # This one task, by the person's yes.
                factory=factory(host.session),
                allowed_tools=tools,
                limits=self.limits,
                leases=self.leases,
                broker=self.broker,
                journal=journal,
                gate=gate,
                on_change=host._publish,
            )
            coordinator.validate(plan)
            self.coordinator, self.last = coordinator, None
            host.start_knights(params.goal, coordinator, plan)
            return "Knights started"

        host.memory.ask("knights.start", facts, {"knights": len(params.subgoals)}, apply)
        return {"ok": True, "decision": True}

    async def present(self, coordinator: Coordinator) -> None:
        """Show this task's tickets on the normal card, one at a time, oldest first."""
        broker = self.broker
        while True:
            change = broker.watch()
            tickets = [
                t for t in broker.open_tickets() if t.label.parent_task_id == coordinator.task_id
            ]
            if not tickets:
                await change.wait()
                continue
            ticket = tickets[0]
            approved, refused_by = await self._host._ask_knight(ticket, coordinator)
            if approved:
                # The person's click on the card for this exact call (ShellCore._answer).
                broker.answer(ticket.ticket_id, True, source="click", expected=ticket.fingerprint)
            else:
                broker.refuse(ticket.ticket_id, refused_by)

    def finished(self, coordinator: Coordinator) -> str:
        """The task ended: keep its final view; return the template line for the result."""
        self.last = coordinator.view()
        self.coordinator = None
        companion = self._host.companion
        merged = coordinator.merged
        if coordinator.state == "cancelled":
            return templates.notice("knights_cancelled", companion)
        if coordinator.state == "stopped_conflict" and merged is not None:
            return templates.notice("knights_conflict", companion, count=len(merged.conflicts))
        if merged is not None and merged.incomplete:
            return templates.notice("knights_incomplete", companion, missing=len(merged.incomplete))
        return templates.notice("knights_done", companion, count=len(coordinator.knights))

    def card_label(self, ticket: KnightTicket, coordinator: Coordinator) -> dict[str, Any]:
        """The knight facts for the normal card. The subgoal is data: JSON-quoted only."""
        label = ticket.label
        knight = next((k for k in coordinator.knights if k.ctx.knight_id == label.knight_id), None)
        index = knight.ctx.index if knight is not None else 0
        return {
            "name": label.knight_name,
            "index": index,
            "of": len(coordinator.knights),
            "role": label.role,
            "line": templates.notice("knight_card", self._host.companion, knight=label.knight_name),
            "facts": [
                [
                    "Knight",
                    f"{label.knight_name} (knight {index + 1} of "
                    f"{len(coordinator.knights)}, {label.role})",
                ],
                ["Part of task", clean(coordinator.goal)[:120]],
                ["Why", json.dumps(label.why[:300], ensure_ascii=True)],
            ],
        }

    def view(self) -> dict[str, Any]:
        running = self.coordinator is not None
        task = self.coordinator.view() if self.coordinator is not None else self.last
        note = UNAVAILABLE
        if self.available:
            note = OFF_NOTE if running or self._tools() else ISOLATION_REQUIRED
        return {
            "available": self.available,
            "ready": self.available and bool(self._tools()),  # Else the window has no Team (D212).
            "note": note,
            "running": running,
            "task": task,
            "limits": {
                "max_concurrent": self.limits.max_concurrent,
                "max_knights": self.limits.max_knights,
            },
        }

    async def close(self) -> None:
        coordinator = self.coordinator
        if coordinator is not None and not coordinator.closed:
            await coordinator.cancel()
        self.leases.shutdown()
