"""What the owner is shown for one pending approval, shared by the CLI and the shell (D15).

Both front ends call `build`, so they show the same strings and refuse the same inputs.
"""

import json
from dataclasses import dataclass

from zoro.policy.approvals import PendingApproval
from zoro.policy.risk import ActionRisk

CREATE_FIELDS = ("Path", "Bytes", "Preview")
CREATE_CONSEQUENCE = "Creates one new local file; never replaces an existing file."
_LINE_LIMIT = 4096


@dataclass(frozen=True)
class ApprovalView:
    call_id: str
    tool: str
    risk: str
    fields: tuple[tuple[str, str], ...]  # Rendered values: D11 display fields or D9 target.
    consequence: str
    notice: str  # CLI line printed before asking.
    prompt: str  # CLI question.
    details: tuple[str, ...] = ()
    picture: bytes | None = None


async def resolve(pending: PendingApproval) -> ApprovalView:
    """Complete worker preparation before showing anything approvable; no runtime branch."""
    return build(await prepared(pending))


async def prepared(pending: PendingApproval) -> PendingApproval:
    """The same call with its finished display. Whoever needs the display's facts (the card, the
    write check) must use this one: the first one has only a preparation ID."""
    display = pending.display
    if display is not None and display.preparation_id is not None:
        from zoro.tools.workspace.mutation_tools import resolve_display

        display = await resolve_display(display.preparation_id, pending.call)
        pending = pending.model_copy(update={"display": display})
    return pending


def build(pending: PendingApproval) -> ApprovalView:
    """Render one pending approval; raise ValueError for anything that must not be asked."""
    call = pending.call
    if pending.display is not None and pending.display.preparation_id is not None:
        raise ValueError("Approval preparation has not completed")
    if call.name in {"workspace.edit", "workspace.organise", "workspace.undo"} and (
        pending.display is None or not pending.display.fields
    ):
        raise ValueError("Workspace mutation approval requires its prepared display")
    if call.name == "workspace.create" and (
        pending.display is None
        or tuple(label for label, _ in pending.display.fields) != CREATE_FIELDS
        or pending.display.consequence != CREATE_CONSEQUENCE
    ):
        raise ValueError("Create approval requires a valid prepared display")
    if pending.display is not None:
        display = pending.display
        fields = tuple(
            (label, json.dumps(value, ensure_ascii=True)) for label, value in display.fields
        )
        if pending.target is not None:  # D138: an upload shows its file and where it goes.
            on = pending.target
            fields += (
                ("Target", f"{on.role} {json.dumps(on.name, ensure_ascii=True)}"),
                ("Site", json.dumps(on.origin or "site unknown", ensure_ascii=True)),
            )
        joined = "; ".join(f"{label}: {value}" for label, value in fields)
        tool = json.dumps(call.name, ensure_ascii=True)
        detail = f"{tool} {joined} (risk: {pending.risk}; {display.consequence})"
        notice, prompt = f"Approval required: {detail}.", f"Approve {detail}? [yes/no]: "
        if any(len(line.encode("ascii")) > _LINE_LIMIT for line in (notice, prompt)):
            raise ValueError("Approval line exceeds 4096 bytes")
        return ApprovalView(
            call.id,
            call.name,
            pending.risk.value,
            fields,
            display.consequence,
            notice,
            prompt,
            tuple(json.dumps(line, ensure_ascii=True) for line in display.details),
            display.picture,
        )
    arguments = json.dumps(call.arguments, ensure_ascii=False)
    target = pending.target
    if target is None:
        subject = "target unknown"
        site = None
    else:
        name = json.dumps(target.name, ensure_ascii=False)
        subject = f"{target.role} {name} (element {call.arguments.get('element_id')})"
        # Hosted Phase T finding 1: the owner sees which site the element belongs to.
        site = target.origin or "site unknown"
    located = subject if site is None else f"{subject} at {site}"
    consequence = (
        "it may change files on this computer"
        if pending.risk == ActionRisk.LOCAL_WRITE
        else "it may change the page or send something to this website"
    )
    notice = (
        f"Approval required: {call.name} on {located} {arguments} "
        f"(risk: {pending.risk}; {consequence})."
    )
    prompt = f"Approve {call.name} on {located} {arguments} ({pending.risk})? [yes/no]: "
    fields = (("Target", subject),) + ((("Site", site),) if site is not None else ())
    fields += (("Arguments", arguments),)
    return ApprovalView(call.id, call.name, pending.risk.value, fields, consequence, notice, prompt)
