"""The receipt (D156): what a task did, the proof, the cost, and what nobody checked.

Built only from the recorded state. The model's own words are never used as proof of anything."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from zoro.agent.state import AgentState, Status
from zoro.task import fuel
from zoro.task.relay import Handover
from zoro.task.rewind import ON_THE_COPY, OPERATIONS, REHEARSED, describe, plan

UNKNOWN = "UNKNOWN"
_STATUS = {
    Status.COMPLETED: "Finished",
    Status.FAILED: "Stopped before it was finished",
    Status.TIMED_OUT: "Ran out of time",
    Status.CANCELLED: "Cancelled",
}


_REFUSED = {
    "approval_denied": "you said no",
    "approval_expired": "nobody answered in time",
    "write_gate_refused": "the write check refused it",
    "rule_refused": "your own rule refused it",
    "already_declined": "it was refused before",
}


@dataclass(frozen=True)
class Receipt:
    status: str
    done: tuple[tuple[str, str], ...]  # (what, proof)
    looked: str
    refused: tuple[str, ...]
    not_checked: tuple[str, ...]
    can_rewind: tuple[str, ...]
    cannot_rewind: tuple[str, ...]
    seconds: float
    waited: float
    tokens: str
    cost: str
    models: tuple[str, ...]
    handovers: tuple[str, ...]
    model_calls: int

    def view(self) -> dict[str, Any]:
        return {k: list(v) if isinstance(v, tuple) else v for k, v in self.__dict__.items()}

    def lines(self) -> list[str]:
        out = [f"{self.status}. {self.looked}"]
        out += [f"  Did: {what} [{proof}]" for what, proof in self.done]
        out += [f"  Not done: {what}" for what in self.refused]
        out += [f"  Not checked: {what}" for what in self.not_checked]
        out += [f"  Cannot be undone: {what}" for what in self.cannot_rewind]
        out += [f"  Changed model: {what}" for what in self.handovers]
        out.append(
            f"  Time {self.seconds:.0f} s (plus {self.waited:.0f} s waiting for you), "
            f"{self.model_calls} model calls, tokens {self.tokens}, cost {self.cost}, "
            f"model {', '.join(self.models) or UNKNOWN}"
        )
        return out


def make(
    state: AgentState,
    reads: Callable[[str], bool],
    handovers: Sequence[Handover] = (),
    shell_kept: bool = False,
    rehearsed: bool = False,
) -> Receipt:
    seen = {o.call_id: o.data for o in state.observations if o.data is not None}
    errors = {o.call_id: o.error.code for o in state.observations if o.error is not None}
    done, refused, unsure, looked = [], [], [], 0
    outside, practised = False, 0
    for index, record in enumerate(state.tool_calls):
        name = record.call.name
        if rehearsed and name.startswith(ON_THE_COPY):
            practised += record.status == "succeeded" and not reads(name)
            continue
        if reads(name):
            looked += record.status == "succeeded"
            continue
        words = describe(state, index)
        if record.status == "succeeded":
            done.append((words, _proof(name, seen.get(record.call.id))))
            outside |= name.startswith(("browser.", "desktop.", "mcp."))
        elif record.status == "denied":
            refused.append(f"{words} ({_REFUSED.get(errors.get(record.call.id, ''), 'refused')})")
        elif record.status in ("running", "cancelled"):
            unsure.append(f"{words}: it was interrupted, so it may or may not have happened")
        elif record.status == "failed":
            unsure.append(f"{words}: it failed, and part of it may have happened")
    if state.completion is not None and state.status == Status.COMPLETED:
        cited = len(state.completion.evidence_call_ids)
        unsure.append(
            f"The answer names {cited} result{'' if cited == 1 else 's'} it is based on; "
            "whether its wording is right was not checked"
            if state.completion.verification == "evidence_bound"
            else "The answer names no result it is based on"
        )
    if outside:
        unsure.append("Whether the website or app did what you wanted; only the step was seen")
    if practised and not any(r.call.name == REHEARSED for r in state.tool_calls):
        unsure.insert(0, f"{practised} steps ran on a copy only; your folder was not changed")

    def skip(name: str) -> bool:
        return reads(name) or (rehearsed and name.startswith(ON_THE_COPY))

    can, never = plan(state, skip, shell_kept)
    used, price = fuel.tokens(state.usage), fuel.cost(state.usage)
    calls_known = len(state.usage) == state.model_calls
    models = tuple(dict.fromkeys(u.model for u in state.usage if u.model))
    status = _STATUS.get(state.status, "Not finished")
    if state.status == Status.COMPLETED and any(
        (seen.get(r.call.id) or {}).get("status") == "partial" for r in state.tool_calls
    ):  # The model may have called it done; the record says otherwise.
        status = "Finished, but a change was only partly done"
    return Receipt(
        status=status,
        done=tuple(done),
        looked=f"Looked at {looked} thing{'' if looked == 1 else 's'}, "
        + (f"made {len(done)} change{'s' * (len(done) != 1)}" if done else "changed nothing"),
        refused=tuple(refused),
        not_checked=tuple(unsure),
        can_rewind=tuple(step.words for step in can),
        cannot_rewind=tuple(never),
        seconds=max(0.0, (state.elapsed_ms - state.human_wait_ms) / 1000),
        waited=state.human_wait_ms / 1000,
        tokens=f"{used:,}" if used is not None and calls_known and state.usage else UNKNOWN,
        cost=f"${price:.4f}" if price is not None and calls_known and state.usage else UNKNOWN,
        models=models,
        handovers=tuple(f"{h.before} -> {h.after} ({h.why})" for h in handovers),
        model_calls=fuel.calls(state),
    )


def _proof(name: str, data: dict[str, Any] | None) -> str:
    if data is None:
        return "the step reported success, with no details"
    if data.get("stopped"):
        return "it stopped there, as the step reported"
    if isinstance(data.get("content_sha256"), str):
        return f"written, SHA-256 {data['content_sha256'][:12]}"
    if name in OPERATIONS:
        partly = data.get("status") == "partial"
        return "only part of it was done" if partly else "recorded in the undo history"
    if type(data.get("exit_code")) is int:
        return f"the program ended with code {data['exit_code']}"
    if isinstance(data.get("url"), str):
        return "the page answered afterwards"
    return "the step reported success"
