"""K.1 knight runtime (D113.2-4).

A knight is one bounded worker: the unchanged `AgentRuntime` with its own state, its own registry
view, its own budgeted model provider, its own approval callback and its own resources, which a
trusted factory makes for it alone and which it tears down however it ends. Nothing it outputs is
authority: its answer is data for the merge; it cannot approve, lease, spawn or change scope.

The registry view (`KnightRegistry`) is the knight's whole tool surface: an allowlist, a
read-only refusal at prepare, a tool-call budget, the desktop/microphone lease right before the
effect (the effect itself fenced to that lease), the knight's remaining budget as the whole
allowance of a nested coding agent (D117), and an UNCERTAIN record for an effect interrupted by
cancellation or by its lease ending. Phase 7's registries (journal, write gate, away mode) wrap the
factory's registry underneath it unchanged.

Teardown runs once however the knight ends and cannot be abandoned: a further cancellation while
resources close is absorbed until the cleanup has finished or `TEARDOWN_S` has passed, which is a
visible failure (`knight_teardown_timeout`). Leases are released only after the resources closed.
"""

import asyncio
import contextlib
import re
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import ConfigDict, Field, field_validator

from zoro.agent.runtime import AgentRuntime, RuntimeConfig
from zoro.agent.state import AgentState, Status
from zoro.agent_tools import allowance
from zoro.contracts import Model, exception_chain
from zoro.intelligence.generative.base import (
    Generation,
    GenerationRequest,
    GenerativeModelProvider,
    ProviderError,
)
from zoro.isolation.models import MAX_AGENT_TOOL_CALLS, MAX_AGENT_TURNS, AgentLimits
from zoro.knights.approvals import ApprovalBroker, KnightLabel
from zoro.knights.leases import Lease, LeaseManager, LeaseRefused, lease_for
from zoro.knights.limits import Budget, BudgetExhausted, KnightBudget, TaskLimits
from zoro.policy.approvals import ApprovalDecision, PendingApproval
from zoro.policy.risk import ActionRisk
from zoro.telemetry import event
from zoro.tools.base import PreparedCall, ToolCall, ToolError
from zoro.tools.registry import ToolRegistry

KnightState = Literal[
    "queued", "running", "waiting_lease", "waiting_approval", "done", "failed", "cancelled"
]
Role = Literal["worker", "builder", "reviewer", "researcher", "writer", "caretaker"]
ResultStatus = Literal["done", "failed", "cancelled", "not_started"]
_TOOL = re.compile(r"[a-z][a-z0-9_]{0,39}(?:\.[a-z][a-z0-9_]{0,39}){0,2}")
_ID = r"^[a-z0-9][a-z0-9_-]{0,31}$"
STATUS_HISTORY = 32
TEARDOWN_S = 30.0  # Bound on closing one knight's resources; past it the failure is visible.
MODELS_SEEN = 8


class KnightSpec(Model):
    """One subgoal for one knight. Data from a plan; validated by trusted code before admission."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    subgoal_id: str = Field(pattern=_ID)
    goal: str = Field(min_length=1, max_length=2000)
    key: str | None = Field(default=None, pattern=_ID)
    role: Role = "worker"
    tools: tuple[str, ...] = Field(default=(), max_length=30)
    provider: str = Field(pattern=r"^[a-z][a-z0-9-]{0,30}$")
    model: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,99}$")
    read_only: bool = False
    depth: int = Field(default=1, ge=1, le=8)
    project_id: str | None = Field(default=None, max_length=64)
    budget: KnightBudget = Field(default_factory=KnightBudget)

    @field_validator("tools")
    @classmethod
    def _tool_names(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        if any(not _TOOL.fullmatch(value) for value in values) or len(set(values)) != len(values):
            raise ValueError("Tools are distinct registered tool names")
        return values

    @property
    def question(self) -> str:
        """Subgoals that share a question key are compared by the merge (D114.5)."""
        return self.key or self.subgoal_id


@dataclass(frozen=True)
class KnightContext:
    knight_id: str
    name: str
    index: int
    spec: KnightSpec
    task_id: str
    project_id: str | None
    depth: int = 1


@dataclass
class KnightResources:
    """What the trusted factory made for exactly one knight. The stack tears all of it down."""

    registry: ToolRegistry
    model: GenerativeModelProvider
    stack: AsyncExitStack = field(default_factory=AsyncExitStack)
    max_iterations: int = 12


ResourceFactory = Callable[[KnightContext], Awaitable[KnightResources]]


@dataclass
class KnightStatus:
    state: KnightState = "queued"
    code: str | None = None
    history: list[tuple[KnightState, float]] = field(default_factory=list)

    def set(self, state: KnightState, code: str | None = None) -> None:
        if self.history and self.history[-1][0] == state and code is None:
            return
        self.state = state
        if code is not None:
            self.code = code
        if len(self.history) < STATUS_HISTORY:
            try:
                now = asyncio.get_running_loop().time()
            except RuntimeError:
                now = 0.0
            self.history.append((state, now))


@dataclass(frozen=True)
class KnightResult:
    knight_id: str
    name: str
    index: int
    subgoal_id: str
    key: str
    role: str
    provider: str
    model: str
    status: ResultStatus
    code: str | None = None
    answer: str = ""
    verification: str | None = None
    evidence: tuple[str, ...] = ()
    uncertain: tuple[str, ...] = ()
    model_calls: int = 0
    tool_calls: int = 0
    tokens: int | None = None
    elapsed_s: float = 0.0
    run_id: str | None = None
    # What the provider reported for each generation ("provider:model"), not the spec's label.
    models_used: tuple[str, ...] = ()
    cost_usd: float | None = None  # UNKNOWN unless every generation reported a cost.
    teardown: str | None = None  # A teardown failure, visible however the knight ended.


class BudgetedModel:
    """Charges one model call before each generation; refuses once the knight is exhausted."""

    def __init__(self, inner: GenerativeModelProvider, knight: "KnightRuntime"):
        self._inner, self._knight = inner, knight

    async def generate(self, request: GenerationRequest) -> Generation:
        knight = self._knight
        if knight.exhausted is not None:
            raise ProviderError("knight_budget_exhausted", "The knight's budget is used up")
        try:
            knight.budget.charge("model_calls")
        except BudgetExhausted as exc:
            knight.exhausted = exc.dimension
            raise ProviderError(
                "knight_budget_exhausted", "The knight's budget is used up"
            ) from None
        generation = await self._inner.generate(request)
        usage = generation.usage
        known = usage.input_tokens is not None and usage.output_tokens is not None
        knight.budget.add_tokens(
            (usage.input_tokens or 0) + (usage.output_tokens or 0) if known else None
        )
        knight.budget.add_cost(usage.cost_usd)
        identity = f"{usage.provider}:{usage.model}" if usage.model else usage.provider
        if identity not in knight.models_used and len(knight.models_used) < MODELS_SEEN:
            knight.models_used.append(identity[:120])
        return generation


class NestedGrant:
    """D117: the knight's remaining budget as one nested coding-agent run's whole allowance.
    Fixed when the call is prepared (so the card shows the exact capped argv) and charged once,
    in full, when it runs. One model call is kept for the knight's own next turn."""

    def __init__(self, knight: "KnightRuntime"):
        self._knight = knight
        budget = knight.budget
        turns = min(MAX_AGENT_TURNS, budget.remaining("model_calls") - 1)
        calls = min(MAX_AGENT_TOOL_CALLS, budget.remaining("tool_calls"))
        self._limits = (
            AgentLimits(model_turns=turns, tool_calls=calls) if turns >= 1 and calls >= 1 else None
        )
        self._charged = False

    def limits(self) -> AgentLimits:
        if self._limits is None:
            raise allowance.exhausted()
        return self._limits

    def charge(self) -> None:
        limits = self.limits()
        budget = self._knight.budget
        if (
            self._charged
            or budget.remaining("model_calls") < limits.model_turns
            or budget.remaining("tool_calls") < limits.tool_calls
        ):
            raise allowance.exhausted()
        try:
            budget.charge("model_calls", limits.model_turns)
            budget.charge("tool_calls", limits.tool_calls, wall=False)
        except BudgetExhausted:
            raise allowance.exhausted() from None
        self._charged = True


class KnightRegistry(ToolRegistry):
    """The knight's whole tool surface; a view of the factory's registry."""

    def __init__(self, inner: ToolRegistry, knight: "KnightRuntime"):
        super().__init__()
        self._inner, self._knight = inner, knight
        self._allowed = frozenset(knight.ctx.spec.tools)

    def register(self, tool: Any) -> None:
        raise ValueError("A knight registry is a view of another registry")

    def specs(self) -> list[Any]:
        return [spec for spec in self._inner.specs() if spec.name in self._allowed]

    def prepare(self, call: ToolCall) -> PreparedCall:
        knight = self._knight
        if call.name not in self._allowed:
            raise ToolError(
                "tool_not_in_knight_scope", "That tool is not part of this knight's task"
            )
        try:
            knight.budget.charge("tool_calls")
        except BudgetExhausted as exc:
            knight.exhausted = exc.dimension
            raise ToolError("knight_budget_exhausted", "The knight's budget is used up") from None
        grant = NestedGrant(knight)
        with allowance.granted(grant):  # A nested agent's card shows its exact allowance.
            prepared = self._inner.prepare(call)
        risk = prepared.spec.risk
        if knight.ctx.spec.read_only and risk != ActionRisk.READ:
            raise ToolError("knight_read_only", "This knight only reads; nothing was changed")
        resource = lease_for(call.name)

        async def execute() -> Any:
            lease = await knight.hold(resource) if resource is not None else None
            knight.in_flight.add(call.id)
            try:
                with allowance.granted(grant):
                    if lease is None:
                        return await prepared.execute()
                    try:
                        return await knight.leases.run(lease, prepared.execute)
                    except LeaseRefused as exc:
                        if exc.code == "lease_expired" and risk != ActionRisk.READ:
                            knight.uncertain.append(call.name)  # Stopped mid-effect.
                        raise ToolError(exc.code, str(exc)) from None
            except asyncio.CancelledError:
                if risk != ActionRisk.READ:
                    # Cancellation is not rollback: the effect may or may not have happened.
                    knight.uncertain.append(call.name)
                raise
            finally:
                knight.in_flight.discard(call.id)

        return PreparedCall(prepared.spec, execute, prepared.approval_display)


class KnightRuntime:
    def __init__(
        self,
        ctx: KnightContext,
        budget: Budget,
        *,
        factory: ResourceFactory,
        leases: LeaseManager,
        broker: ApprovalBroker,
        limits: TaskLimits,
        journal: Any = None,
        gate: Any = None,
        away: bool = False,
        on_change: Callable[[], None] | None = None,
    ):
        self.ctx, self.budget, self.limits = ctx, budget, limits
        self.factory, self.leases, self.broker = factory, leases, broker
        self.journal, self.gate, self.away = journal, gate, away
        self.on_change = on_change
        self.status = KnightStatus()
        self.status.set("queued")
        self.state: AgentState | None = None
        self.resources: KnightResources | None = None
        self.exhausted: str | None = None
        self.finished = False
        self.ended = False  # Set only after teardown: until then its resources may still act.
        self.models_used: list[str] = []
        self.in_flight: set[str] = set()
        self.uncertain: list[str] = []
        self.task: asyncio.Task[Any] | None = None
        self.started = False
        self.cancel_requested = False
        self._leases: dict[str, Lease] = {}
        self.teardown_error: str | None = None

    @property
    def label(self) -> KnightLabel:
        spec = self.ctx.spec
        return KnightLabel(
            parent_task_id=self.ctx.task_id,
            knight_id=self.ctx.knight_id,
            knight_name=self.ctx.name,
            role=spec.role,
            why=spec.goal,
        )

    def _set(self, state: KnightState, code: str | None = None) -> None:
        self.status.set(state, code)
        if self.on_change is not None:
            self.on_change()

    def lease_names(self) -> list[str]:
        return sorted(r for r, lease in self._leases.items() if self.leases.valid(lease))

    async def hold(self, resource: str) -> Lease:
        """Hold the resource for this knight, waiting in FIFO order if another knight has it."""
        current = self._leases.get(resource)
        if current is not None and self.leases.valid(current):
            return current
        self._set("waiting_lease")
        try:
            lease = await self.leases.acquire(
                resource,  # type: ignore[arg-type]
                self.ctx.knight_id,
                hold_s=self.limits.lease_hold_s,
                wait_s=min(self.limits.lease_wait_s, max(0.0, self.budget.seconds_left())),
                alive=lambda: not self.ended,
            )
        except LeaseRefused as exc:
            raise ToolError(exc.code, str(exc)) from None
        finally:
            if not self.finished:
                self._set("running")
        if not self.leases.valid(lease):
            raise ToolError("lease_lost", f"The {resource} was not held; nothing was done")
        self._leases[resource] = lease
        return lease

    async def _approve(self, pending: PendingApproval) -> ApprovalDecision:
        if self.finished or self.away:
            # Away: nobody to ask; the write's effect is already gone (AwayRegistry).
            return ApprovalDecision(call_id=pending.call.id, approved=False, refused_by="system")
        self._set("waiting_approval")
        try:
            timeout = min(self.limits.approval_s, max(0.001, self.budget.seconds_left()))
            return await self.broker.request(self.label, pending, timeout_s=timeout)
        finally:
            if not self.finished:
                self._set("running")

    def _wrap(self, inner: ToolRegistry, state: AgentState) -> ToolRegistry:
        registry = inner
        if self.gate is not None:
            from zoro.autonomy.gate import GatedRegistry

            registry = GatedRegistry(registry, self.gate, state)
        if self.away:
            from zoro.autonomy.away import AwayRegistry, Scope

            scope = Scope(name=f"knight {self.ctx.index + 1}", tools=list(self.ctx.spec.tools))
            registry = AwayRegistry(registry, scope, state)
        return KnightRegistry(registry, self)

    async def run(self) -> KnightResult:
        loop = asyncio.get_running_loop()
        self.task = asyncio.current_task()
        self.started = True
        started = loop.time()
        code: str | None = None
        cancelled = False
        journal_run: Any = None
        self._set("running")
        event("knight_started", task_id=self.ctx.task_id, knight=self.ctx.knight_id)
        try:
            if self.cancel_requested:
                raise asyncio.CancelledError
            async with asyncio.timeout_at(self.budget.deadline):
                self.resources = await self.factory(self.ctx)
                self.state = AgentState(goal=self.ctx.spec.goal)
                inner = self.resources.registry
                if self.journal is not None:
                    from zoro.autonomy.journal import JournaledRegistry

                    journal_run = await self.journal.open_run(
                        self.state, project_id=self.ctx.project_id
                    )
                    inner = JournaledRegistry(inner, journal_run, self.state)
                await AgentRuntime(
                    BudgetedModel(self.resources.model, self),
                    self._wrap(inner, self.state),
                    config=RuntimeConfig(
                        max_iterations=self.resources.max_iterations,
                        timeout_seconds=max(1.0, self.budget.seconds_left()),
                    ),
                    approval=self._approve,
                ).run(self.state)
                if self.state.status == Status.COMPLETED:
                    produced = len((self.state.final_result or "").encode("utf-8"))
                    if produced > self.budget.remaining("output_bytes"):
                        code = "knight_output_budget_exhausted"
                    else:
                        self.budget.charge("output_bytes", produced, wall=False)
        except TimeoutError:
            code = "knight_wall_budget_exhausted"
        except asyncio.CancelledError:
            cancelled = True
            task = asyncio.current_task()
            if task is not None and task.cancelling():
                task.uncancel()  # This knight's own end; the coordinator awaits the result.
        except Exception as exc:
            code = "knight_resources_unavailable" if self.state is None else "knight_runtime_error"
            event("knight_failed", task_id=self.ctx.task_id, reason=exception_chain(exc))
        finally:
            self.finished = True
            await self._finish_teardown(journal_run)
        return self._result(code, cancelled, loop.time() - started)

    async def _finish_teardown(self, journal_run: Any) -> None:
        """Run teardown to its end. A cancellation arriving meanwhile is absorbed: the knight is
        already ending, and abandoning cleanup halfway would leave its resources behind."""
        cleanup = asyncio.get_running_loop().create_task(self._teardown(journal_run))
        interrupted = False
        while not cleanup.done():
            try:
                await asyncio.shield(cleanup)
            except asyncio.CancelledError:
                interrupted = True
        if interrupted:
            task = asyncio.current_task()
            while task is not None and task.cancelling():
                task.uncancel()
        cleanup.result()

    async def _teardown(self, journal_run: Any) -> None:
        """Always runs, outside the knight's deadline: the journal's end record, the knight's
        resources (bounded by TEARDOWN_S), then leases, tickets and the budget."""
        try:
            async with asyncio.timeout(TEARDOWN_S):
                if journal_run is not None and self.state is not None:
                    with contextlib.suppress(Exception):
                        await journal_run.end(self.state.status)
                if self.resources is not None:
                    await self.resources.stack.aclose()
        except TimeoutError:
            self.teardown_error = "knight_teardown_timeout"
            event("knight_teardown_failed", task_id=self.ctx.task_id, reason=self.teardown_error)
        except Exception as exc:
            self.teardown_error = exception_chain(exc)
            event("knight_teardown_failed", task_id=self.ctx.task_id, reason=self.teardown_error)
        finally:
            self.ended = True
            self.leases.release_owner(self.ctx.knight_id)
            self.broker.close_knight(self.ctx.knight_id)
            self.budget.close()

    def _result(self, code: str | None, cancelled: bool, elapsed: float) -> KnightResult:
        state, spec = self.state, self.ctx.spec
        status: Literal["done", "failed", "cancelled"]
        answer, verification = "", None
        evidence: tuple[str, ...] = ()
        if cancelled:
            status, code = "cancelled", "cancelled"
        elif code is not None:
            status = "failed"
        elif self.exhausted is not None:
            status, code = "failed", "knight_budget_exhausted"
        elif state is not None and state.status == Status.COMPLETED and state.completion:
            status = "done"
            answer = state.final_result or ""
            verification = state.completion.verification
            evidence = tuple(state.completion.evidence_call_ids)
        else:
            status = "failed"
            code = state.failures[-1].code if state is not None and state.failures else "failed"
        if self.teardown_error is not None and status == "done":
            status, code, answer = "failed", "knight_teardown_failed", ""
        self._set(status, code)
        event("knight_finished", task_id=self.ctx.task_id, knight=self.ctx.knight_id, status=status)
        return KnightResult(
            knight_id=self.ctx.knight_id,
            name=self.ctx.name,
            index=self.ctx.index,
            subgoal_id=spec.subgoal_id,
            key=spec.question,
            role=spec.role,
            provider=spec.provider,
            model=spec.model,
            status=status,
            code=code,
            answer=answer,
            verification=verification,
            evidence=evidence,
            uncertain=tuple(self.uncertain),
            model_calls=state.model_calls if state is not None else 0,
            tool_calls=len(state.tool_calls) if state is not None else 0,
            tokens=self.budget.tokens,
            elapsed_s=round(elapsed, 3),
            run_id=state.task_id if state is not None else None,
            models_used=tuple(self.models_used),
            cost_usd=self.budget.cost_usd,
            teardown=None if self.teardown_error is None else self.teardown_error[:120],
        )

    def cancel(self) -> None:
        """Stop this knight. Before it has started, it only marks it, so it still ends through
        `run` (teardown, release, a cancelled result) instead of never running at all."""
        self.cancel_requested = True
        if self.started and self.task is not None and not self.task.done():
            self.task.cancel()
