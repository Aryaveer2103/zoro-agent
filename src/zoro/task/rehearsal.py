"""Rehearsal (D154): the task runs on a shadow copy of the person's folder; they see the exact
difference and apply all of it with one yes. Until then nothing real has changed.

The rehearsing session has only reading tools and the shadow's own file and program tools, so there
is nothing in it that could change the real folder, a website or an app."""

import asyncio
import dataclasses
import shutil
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path
from typing import Any

from zoro import approval_view, platform
from zoro.agent.state import AgentState, Observation, ToolRecord
from zoro.contracts import Failure
from zoro.platform import Feature
from zoro.policy.approvals import ApprovalDecision, PendingApproval
from zoro.policy.risk import ActionRisk
from zoro.task.rewind import ON_THE_COPY, REHEARSED
from zoro.task.shadow import Change, Shadow, ShadowError
from zoro.tools.base import ApprovalDisplay, ToolCall
from zoro.tools.registry import ToolRegistry

CONSEQUENCE = "Makes all of these changes in your folder at once. Rewind can take them back."


type Ask = Callable[[PendingApproval], Awaitable[ApprovalDecision]]


@dataclasses.dataclass
class Rehearsal:
    session: Any
    shadow: Shadow
    store: Path
    shell: bool  # Programs can run on the copy too.
    ask: Ask  # The person.

    async def allow(self, pending: PendingApproval) -> ApprovalDecision:
        """Only the copy's own tools are practice. Anything else that asks (an address that could
        carry private text away) is as real as ever, so the person answers it (D170)."""
        if not pending.call.name.startswith(ON_THE_COPY):
            return await self.ask(pending)
        await approval_view.prepared(pending)
        return ApprovalDecision(call_id=pending.call.id, approved=True)

    async def result(self) -> tuple[list[Change], PendingApproval | None]:
        """What would change, and the one question about it (None: nothing would)."""
        changes = await asyncio.to_thread(self.shadow.changes)
        if not changes:
            return [], None
        shown = await asyncio.to_thread(self.shadow.describe, changes)
        kinds = [c.kind for c in changes]
        counts = ", ".join(f"{kinds.count(k)} {w}" for k, w in _KINDS if k in kinds)
        display = ApprovalDisplay(
            fields=(("Folder", str(self.shadow.real)[-200:]), ("Files", counts)),
            consequence=CONSEQUENCE,
            details=tuple(shown),
        )
        call = ToolCall(name=REHEARSED, arguments={"files": len(changes)})
        return changes, PendingApproval(call=call, risk=ActionRisk.LOCAL_WRITE, display=display)

    async def apply(self, state: AgentState, call: ToolCall, changes: list[Change]) -> str | None:
        """After the person's yes. Returns why it stopped, or None; the record says the same."""
        record = ToolRecord(call=call, status="running")
        state.tool_calls.append(record)
        try:
            await _whole(self.shadow.apply, changes, self.store / "steps")
        except (ShadowError, OSError) as exc:
            why = str(exc) if isinstance(exc, ShadowError) else "The files could not be written"
            began = (self.store / "steps" / "steps.json").exists()
            record.status = "succeeded" if began else "failed"
            if began:  # Part of it is real now: it must stay in the receipt and in Rewind.
                state.observations.append(
                    Observation(call_id=call.id, tool=call.name, data={"status": "partial"})
                )
            else:
                error = Failure(code="rehearsal_stopped", message=why)
                state.observations.append(Observation(call_id=call.id, tool=call.name, error=error))
            return why
        record.status = "succeeded"
        state.observations.append(
            Observation(call_id=call.id, tool=call.name, data={"status": "applied"})
        )
        return None


_KINDS = (("added", "new"), ("changed", "changed"), ("removed", "removed"))


async def _whole(function: Any, *args: Any) -> None:
    """File work that a cancelled task must not leave half done."""
    work = asyncio.ensure_future(asyncio.to_thread(function, *args))
    try:
        await asyncio.shield(work)
    except asyncio.CancelledError:
        await asyncio.wait([work])
        raise


@asynccontextmanager
async def rehearse(session: Any, real: Path, store: Path, ask: Ask) -> AsyncIterator[Rehearsal]:
    from zoro.tools.documents.tools import register_document_tools
    from zoro.tools.workspace.capability import WorkspaceCapability
    from zoro.tools.workspace.mutation_tools import register_workspace_mutations
    from zoro.tools.workspace.mutations import WorkspaceMutations
    from zoro.tools.workspace.tools import register_workspace_create, register_workspace_tools
    from zoro.tools.workspace.write_capability import WorkspaceWriteCapability

    await asyncio.to_thread(store.mkdir, 0o700, True, True)
    copy = store / "copy"
    try:
        shadow = await asyncio.to_thread(Shadow.make, real, copy)
        async with AsyncExitStack() as stack:
            reader = await stack.enter_async_context(await WorkspaceCapability.open(copy))
            writer = await stack.enter_async_context(await WorkspaceWriteCapability.open(copy))
            registry = ToolRegistry()
            for tool in session.registry.tools():
                if tool.spec().risk == ActionRisk.READ and not tool.name.startswith(ON_THE_COPY):
                    registry.register(tool)
            register_workspace_tools(registry, reader)
            register_workspace_create(registry, writer)
            mutations = WorkspaceMutations(writer, store / "undo")
            register_workspace_mutations(registry, mutations)
            register_document_tools(registry, reader, writer)
            shell = platform.available(Feature.ISOLATION)
            if shell:
                from zoro.execution.tools import register_execution_tools
                from zoro.isolation.backend import isolation_class

                isolation = await asyncio.to_thread(isolation_class(), copy)
                register_execution_tools(registry, isolation)
            inner = dataclasses.replace(
                session, registry=registry, mutations=mutations, writer=writer, reader=reader
            )
            yield Rehearsal(inner, shadow, store, shell, ask)
    finally:
        # Zoro's own copy; what Rewind needs is kept elsewhere in the store.
        await asyncio.shield(asyncio.to_thread(shutil.rmtree, copy, True))
        await asyncio.shield(asyncio.to_thread(shutil.rmtree, store / "undo", True))
