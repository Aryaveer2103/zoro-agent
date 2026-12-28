"""The shell's routing logic (D119). Routing is OFF unless the owner started the shell with an
enabled `--routing-config`.

A routed task is an ordinary task: `ShellCore` runs it through the same `_run` -> `run_goal` path
as a typed command (memory seed, approval card, write gate, action journal, project scope fixed at
submit, history); only the session's model (and, for the fast path, its iteration count) differs.
The route and the task budget are shown on the approval card and in the work view. An escalation
is offered on a `routing.escalate` decision card (click only, arming delay, Not now first); only a
yes starts the escalated attempt, with the same goal, scope and budget (no reset).
"""

import dataclasses
from dataclasses import dataclass, field
from typing import Any, Protocol

from zoro.agent.state import AgentState
from zoro.intelligence.generative.base import GenerationRequest, ProviderError
from zoro.memory.errors import MemoryRefused
from zoro.routing.budget import BudgetedProvider, TaskBudget
from zoro.routing.escalation import EscalationOffer, offer_for
from zoro.routing.fast_path import fast_config
from zoro.routing.router import RouteDecision, Router
from zoro.shell.events import clean

# Fixed words for the terminal code that made the offer (trusted text, never the run's own words).
_STOPPED = {
    "iteration_limit": "It used every step it had without finishing",
    "failure_limit": "Several steps in a row failed",
    "invalid_model_output": "The model's answer was not a valid action",
    "unsupported_finish_evidence": "It could not show evidence for its answer",
    "timeout": "It ran out of time",
    "context_budget_exceeded": "The task did not fit in the model's input budget",
    "provider_context_rejected": "The model service said the input was too large",
}
WHAT_HAPPENS = (
    "A new run of the same command starts on the next model, in the same project, with the same "
    "tools. Nothing from the first run is approved again: every change asks you again. It uses "
    "what is left of this task's budget; nothing is reset."
)


class Host(Protocol):
    memory: Any

    @property
    def session(self) -> Any: ...

    def idle(self) -> bool: ...
    def start_planned(
        self, state: AgentState, *, session: Any, label: str, scope: str | None = None
    ) -> Any: ...


class _Unavailable:
    """The route's model could not be built at run time: the task fails visibly, no fallback."""

    async def generate(self, request: GenerationRequest) -> Any:
        raise ProviderError(
            "route_unavailable", "The route's model is not available now; nothing was sent"
        )


@dataclass
class Attempt:
    decision: RouteDecision
    budget: TaskBudget
    goal: str
    scope: str | None
    escalations: int = 0
    task_id: str | None = field(default=None)


class RoutingPanel:
    def __init__(self, host: Host, log: Any, router: Router):
        self._host, self._log, self.router = host, log, router
        self.current: Attempt | None = None

    @property
    def enabled(self) -> bool:
        return self.router.enabled

    def _tools(self) -> list[Any]:
        return list(self._host.session.registry.specs())

    def begin(self, command: str, scope: str | None) -> Attempt | None:
        """Decide the route for a new typed command; None means the normal path, unchanged."""
        if not self.enabled:
            self.current = None
            return None
        decision = self.router.decide(command, [spec.name for spec in self._tools()])
        attempt = Attempt(decision, TaskBudget(self.router.settings.budget), command, scope)
        self.current = attempt
        self._log.add("route", f"{decision.label} ({decision.reason})")
        return attempt

    async def session_for(self, attempt: Attempt, session: Any, state: AgentState) -> Any:
        """The session for one attempt. Never raises: an unavailable model fails the run."""
        attempt.task_id = state.task_id
        decision, budget = attempt.decision, attempt.budget
        left = budget.machine_left()
        if decision.route == "fast_path":
            provider = await self.router.provider(decision, session.model, session.config)
            return dataclasses.replace(
                session, model=provider, config=fast_config(session.config, left)
            )
        try:
            base = await self.router.provider(decision, session.model, session.config)
        except (ValueError, ProviderError):
            base = _Unavailable()
        timeout = max(0.001, min(session.config.timeout_seconds, left))
        config = session.config.model_copy(update={"timeout_seconds": timeout})
        return dataclasses.replace(session, model=BudgetedProvider(base, budget), config=config)

    def card_facts(self, state: AgentState | None) -> list[list[str]] | None:
        attempt = self.current
        if attempt is None or state is None or attempt.task_id != state.task_id:
            return None
        return [["Route", attempt.decision.label], ["Budget", attempt.budget.line()]]

    def view(self, state: AgentState | None) -> dict[str, Any] | None:
        """The route of the task on screen only; a replay, resume or schedule shows none."""
        attempt = self.current
        if attempt is None or state is None or attempt.task_id != state.task_id:
            return None
        decision, budget = attempt.decision, attempt.budget
        return {
            "route": decision.route,
            "tier": decision.tier,
            "label": decision.label,
            "reason": decision.reason,
            "model": decision.model_id,
            "budget": budget.view(),
            "line": f"{decision.label} · {budget.line()}",
            "escalations": attempt.escalations,
        }

    def finished(self, state: AgentState) -> None:
        """A run ended: count its machine time; offer an escalation only on a typed outcome."""
        attempt = self.current
        if attempt is None or attempt.task_id != state.task_id:
            return
        budget = attempt.budget
        budget.add_machine_s(max(0.0, state.elapsed_ms - state.human_wait_ms) / 1000)
        risks = {spec.name: spec.risk for spec in self._tools()}
        left = (
            budget.used["model_calls"] < budget.limit["model_calls"] and budget.machine_left() > 0
        )
        offer = offer_for(
            self.router.settings,
            attempt.decision,
            state,
            risks,
            escalations=attempt.escalations,
            budget_left=left and budget.exhausted is None,
        )
        if offer is not None:
            self._offer(offer, attempt)

    def _offer(self, offer: EscalationOffer, attempt: Attempt) -> None:
        escalated = self.router.escalated(attempt.decision)
        if escalated is None:
            return
        facts = [
            ("Goal", attempt.goal),
            ("Ran on", attempt.decision.label),
            ("Stopped because", _STOPPED[offer.code]),
            ("Next", escalated.label),
            ("Budget left", attempt.budget.line()),
            ("What happens", WHAT_HAPPENS),
        ]
        host = self._host

        async def apply() -> str:
            if self.current is not attempt or not host.idle():
                raise MemoryRefused("Do that between tasks")
            follow = Attempt(
                escalated, attempt.budget, attempt.goal, attempt.scope, attempt.escalations + 1
            )
            state = AgentState(goal=attempt.goal)
            routed = await self.session_for(follow, host.session, state)
            host.start_planned(
                state,
                session=routed,
                label=f"escalated: {clean(attempt.goal)[:120]}",
                scope=attempt.scope,
            )
            self.current = follow
            return f"Running it again on {escalated.label.removeprefix('Escalated to ')}"

        try:
            host.memory.ask("routing.escalate", facts, {}, apply)
        except MemoryRefused as exc:
            self._log.add("route", f"No escalation offer: {exc}")
