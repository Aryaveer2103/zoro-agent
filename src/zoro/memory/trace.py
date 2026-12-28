"""A finished run as an ordered list of calls, each with the target it named and the page it was
named on, resolved against only what had been observed before that call (never later pages)."""

from dataclasses import dataclass

from zoro.agent.state import AgentState, Observation, ToolRecord
from zoro.policy.approvals import ApprovalTarget, resolve_target


@dataclass(frozen=True)
class TraceStep:
    index: int
    record: ToolRecord
    observation: Observation | None
    target: ApprovalTarget | None
    page_url: str | None  # URL of the observation that listed the target element.


def _listing_url(element_id: object, seen: list[Observation]) -> str | None:
    if not isinstance(element_id, str):
        return None
    for observation in reversed(seen):
        data = observation.data or {}
        listed = data.get("elements")
        if isinstance(listed, list) and any(
            isinstance(e, dict) and e.get("id") == element_id for e in listed
        ):
            url = data.get("url")
            return url if isinstance(url, str) else None
    return None


def trace(state: AgentState) -> list[TraceStep]:
    by_call = {o.call_id: o for o in state.observations}
    seen: list[Observation] = []
    steps: list[TraceStep] = []
    for index, record in enumerate(state.tool_calls):
        call = record.call
        steps.append(
            TraceStep(
                index=index,
                record=record,
                observation=by_call.get(call.id),
                target=resolve_target(call, seen),
                page_url=_listing_url(call.arguments.get("element_id"), seen),
            )
        )
        observation = by_call.get(call.id)
        if observation is not None:
            seen.append(observation)
    return steps
