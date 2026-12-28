"""9.2 escalation (D119.6): only trusted, typed signals; an outcome only offers.

`offer_for` reads exactly these typed fields and nothing else: the run's status, its terminal
failure code (assigned by the runtime or an adapter from fixed constants), each tool call's name
and status, the registry's trusted risk for that name, the route's tier, the owner's settings and
the budget. It never reads the goal, the result, a failure message, an observation, page text,
memory or anything a model wrote, so none of them can trigger or widen an escalation.

An offer starts nothing. Only the person's click (or keyboard) on the `routing.escalate` decision
card starts the escalated attempt (`may_escalate`).
"""

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum

from zoro.agent.state import AgentState, Status
from zoro.policy.risk import ActionRisk
from zoro.routing.settings import RoutingSettings

OFFER_CODES = frozenset(
    {
        "iteration_limit",
        "failure_limit",
        "invalid_model_output",
        "unsupported_finish_evidence",
        "timeout",
        "context_budget_exceeded",
        "provider_context_rejected",
    }
)
# A non-READ call in one of these states may have taken effect: no offer (an escalated run could
# repeat it). Statuses that prove nothing ran: requested, awaiting_approval, approval_failed,
# denied, blocked.
_MAY_HAVE_RUN = frozenset({"succeeded", "running", "failed", "cancelled"})
OWNER_SOURCES = frozenset({"click", "keyboard"})
MAX_ESCALATIONS = 1
TIERS = ("fast", "default", "strong")


class EscalationSignal(StrEnum):
    OWNER_REQUEST = "owner_request"
    RUN_OUTCOME = "run_outcome"


@dataclass(frozen=True)
class EscalationOffer:
    signal: EscalationSignal
    code: str
    from_tier: str
    to_tier: str
    to_model: str | None  # None: the person's own selected model.


def next_tier(settings: RoutingSettings, tier: str) -> tuple[str, str | None] | None:
    if tier == "fast":
        return "default", None
    if tier == "default" and settings.strong_model is not None:
        return "strong", settings.strong_model
    return None


def offer_for(
    settings: RoutingSettings,
    route: object,
    state: AgentState,
    risks: Mapping[str, ActionRisk],
    *,
    escalations: int,
    budget_left: bool,
) -> EscalationOffer | None:
    if (
        not settings.enabled
        or settings.escalation != "offer"
        or escalations >= MAX_ESCALATIONS
        or not budget_left
    ):
        return None
    if state.status not in (Status.FAILED, Status.TIMED_OUT) or not state.failures:
        return None
    code = state.failures[-1].code
    if code not in OFFER_CODES:
        return None
    for record in state.tool_calls:
        risk = risks.get(record.call.name)
        if record.status in _MAY_HAVE_RUN and risk != ActionRisk.READ:
            return None  # Unknown tools count as writes.
    tier = getattr(route, "tier", None)
    if not isinstance(tier, str) or tier not in TIERS:
        return None
    step = next_tier(settings, tier)
    if step is None:
        return None
    return EscalationOffer(EscalationSignal.RUN_OUTCOME, code, tier, step[0], step[1])


def may_escalate(signal: EscalationSignal, *, source: str) -> bool:
    """Only the person's own click or keyboard answer on the decision card starts a run."""
    return signal == EscalationSignal.OWNER_REQUEST and source in OWNER_SOURCES
