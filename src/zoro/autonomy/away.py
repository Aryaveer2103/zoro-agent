"""7.3 Away mode: an unattended run is read-only, enforced in code (D101).

A run started by a schedule or a trigger has no person to ask, so it can never write. Three
independent layers, any one of which is enough:

1. `AwayRegistry` shows the run only the tools its named scope lists, and replaces the effect of
   every tool that is not a read with a function that raises `away_write_blocked`. Whatever the
   policy says (even allow-all), whatever an approval callback returns, a write's effect is gone.
2. `AwayApproval` is the approval callback of the run: it answers no to everything, and keeps what
   was proposed as a waiting item (queue.py). It has no code path that answers yes.
3. The scope is a plain list of tool names. It has no field that grants a write, a risk change or
   a destination: unknown fields are refused.

A write the run proposes therefore ends as a waiting item the person opens later; opening it
prepares the step again and shows the normal approval card.
"""

import re
from typing import Any

from pydantic import Field, field_validator

from zoro.agent.state import AgentState
from zoro.autonomy.journal import page_of, storable
from zoro.autonomy.queue import ApprovalQueue, NewItem, QueueError, QueueFull, item_key
from zoro.contracts import Model
from zoro.memory import privacy
from zoro.policy.approvals import ApprovalDecision, PendingApproval, resolve_target
from zoro.policy.risk import ActionRisk
from zoro.telemetry import event
from zoro.tools.base import PreparedCall, ToolCall, ToolError
from zoro.tools.registry import ToolRegistry

MAX_TOOLS = 30
_TOOL = re.compile(r"[a-z][a-z0-9_]{0,39}(?:\.[a-z][a-z0-9_]{0,39}){0,2}")
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,39}")


class Scope(Model):
    """A named set of tools an unattended run may see. Nothing else: it grants no write."""

    name: str
    tools: list[str] = Field(default_factory=list, max_length=MAX_TOOLS)

    @field_validator("name")
    @classmethod
    def _name_ok(cls, value: str) -> str:
        if not _NAME.fullmatch(value):
            raise ValueError("A scope name is 1 to 40 plain characters")
        return value

    @field_validator("tools")
    @classmethod
    def _tools_ok(cls, values: list[str]) -> list[str]:
        for value in values:
            if not _TOOL.fullmatch(value):
                raise ValueError("A scope lists tool names such as browser.get_page_state")
        if len(set(values)) != len(values):
            raise ValueError("A tool is listed once")
        return values


class AwayRegistry(ToolRegistry):
    def __init__(self, inner: ToolRegistry, scope: Scope, state: AgentState):
        super().__init__()
        self._inner, self._scope, self._state = inner, scope, state
        self._names = frozenset(scope.tools)

    def register(self, tool: Any) -> None:
        raise ValueError("An away registry is a view of another registry")

    def specs(self) -> list[Any]:
        return [spec for spec in self._inner.specs() if spec.name in self._names]

    def prepare(self, call: ToolCall) -> PreparedCall:
        if call.name not in self._names:
            raise ToolError("tool_not_in_scope", "That tool is not part of this scheduled task")
        prepared = self._inner.prepare(call)
        if prepared.spec.risk == ActionRisk.READ:
            return prepared

        async def blocked() -> Any:
            raise ToolError(
                "away_write_blocked",
                "A scheduled task never writes; this step is waiting for you instead",
            )

        return PreparedCall(prepared.spec, blocked, prepared.approval_display)


class AwayApproval:
    """The approval callback of an unattended run: it queues what was proposed and says no."""

    def __init__(
        self,
        queue: ApprovalQueue,
        state: AgentState,
        *,
        schedule_id: str,
        schedule_name: str,
        slot: str = "",
    ):
        self._queue, self._state = queue, state
        self._schedule_id, self._schedule_name, self._slot = schedule_id, schedule_name, slot
        self.queued = 0
        self.duplicates = 0
        self.full = False

    async def __call__(self, pending: PendingApproval) -> ApprovalDecision:
        call = pending.call
        found = resolve_target(call, self._state.observations)
        target = {"role": found.role, "name": found.name} if found is not None else None
        args, resumable, why = storable(call.name, dict(call.arguments), target)
        key = item_key(
            self._schedule_id,
            self._slot,
            call.name,
            args if args is not None else {"arguments": sorted(call.arguments)},
            target,
        )
        summary = privacy.safe_arguments(
            call.name, dict(call.arguments), target["name"] if target else None
        )
        item = NewItem(
            key=key,
            schedule_id=self._schedule_id,
            schedule_name=self._schedule_name,
            run_id=self._state.task_id,
            tool=call.name,
            risk=str(pending.risk.value),
            summary=summary,
            resumable=resumable,
            why=why,
            args=args,
            target=target,
            page=page_of(self._state),
            goal=privacy.clip(privacy.redact(privacy.one_line(self._state.goal))[0], 300),
        )
        try:
            _, new = await self._queue.add(item)
        except QueueFull:
            self.full = True
        except QueueError as exc:
            event("queue_problem", task_id=self._state.task_id, reason=type(exc).__name__)
        else:
            if new:
                self.queued += 1
            else:
                self.duplicates += 1
        # No branch here answers yes: a scheduled task has nobody to ask. Nobody said no either.
        return ApprovalDecision(call_id=call.id, approved=False, refused_by="system")
