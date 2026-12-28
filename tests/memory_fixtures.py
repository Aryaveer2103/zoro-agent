"""Builders for finished AgentState values and a temporary store (no model, no browser)."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

from zoro.agent.state import AgentState, Completion, Observation, Status, ToolRecord
from zoro.contracts import Failure
from zoro.tools.base import ToolCall

T0 = datetime(2026, 10, 15, 9, 0, tzinfo=UTC)


def view(url: str, *elements: tuple[str, str, str], title: str = "Page") -> dict:
    """A browser page observation: elements are (id, role, name)."""
    return {
        "url": url,
        "title": title,
        "text": "page text that must not be stored",
        "elements": [{"id": i, "role": r, "name": n, "attributes": {}} for i, r, n in elements],
        "text_truncated": False,
        "elements_truncated": False,
    }


class Step:
    def __init__(
        self,
        tool: str,
        arguments: dict | None = None,
        *,
        data: dict | None = None,
        error: str | None = None,
        status: str = "succeeded",
    ):
        self.tool, self.arguments, self.data = tool, arguments or {}, data
        self.error, self.status = error, status


def make_state(
    goal: str,
    steps: list[Step] | None = None,
    *,
    status: Status = Status.COMPLETED,
    answer: str | None = "All done.",
    cite_last: bool = True,
    task_id: str | None = None,
    seconds: float = 2.0,
    model_calls: int = 3,
    failure: str | None = None,
    at: datetime = T0,
) -> AgentState:
    state = AgentState(goal=goal, task_id=task_id or uuid4().hex)
    ids: list[str] = []
    for step in steps or []:
        call = ToolCall(name=step.tool, arguments=step.arguments)
        state.tool_calls.append(ToolRecord(call=call, status=step.status))  # type: ignore[arg-type]
        if step.error is not None:
            state.observations.append(
                Observation(
                    call_id=call.id, tool=call.name, error=Failure(code=step.error, message="x")
                )
            )
        elif step.data is not None:
            state.observations.append(Observation(call_id=call.id, tool=call.name, data=step.data))
        if step.status == "succeeded":
            ids.append(call.id)
    state.status = status
    state.final_result = answer if status == Status.COMPLETED else None
    if status == Status.COMPLETED:
        state.completion = Completion(
            verification="evidence_bound" if cite_last and ids else "unverified",
            evidence_call_ids=ids[-1:] if cite_last and ids else [],
        )
    if failure:
        state.failures.append(Failure(code=failure, message="failed"))
    state.started_at = at
    state.finished_at = at + timedelta(seconds=seconds)
    state.elapsed_ms = seconds * 1000
    state.model_calls = model_calls
    return state
