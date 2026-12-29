"""One task's own things, the same for the window and the command line: its permission, its fuel,
its relay, its receipt, and what Rewind needs later."""

import asyncio
import dataclasses
import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from pydantic import Field

from zoro.agent.state import AgentState, Status
from zoro.contracts import Failure, Model
from zoro.policy.approvals import ApprovalDecision, PendingApproval
from zoro.policy.egress import private_read
from zoro.policy.risk import ActionRisk
from zoro.storage import FormatRefused, read_document, write_document
from zoro.task import fuel, rewind
from zoro.task.fuel import DEFAULT_LIMIT, Fuel, FueledProvider
from zoro.task.permission import Mode, TaskPermission
from zoro.task.receipt import Receipt, make
from zoro.task.relay import MAX_MODELS, Handover, RelayProvider
from zoro.task.shadow import ShadowError
from zoro.tools.workspace.tools import WorkspaceAdmissionProvider

_PAST = 200


class Habits(Model):
    """The person's own choices for every task. No key and no permission is kept here."""

    relay: tuple[str, ...] = Field(default=(), max_length=MAX_MODELS)
    token_limit: int = Field(default=DEFAULT_LIMIT, ge=1000, le=100_000_000)


def load_habits(folder: Path) -> Habits:
    path = folder / "tasks.json"
    if not path.exists():
        return Habits()
    try:
        return Habits.model_validate_json(json.dumps(read_document(path)["habits"]))
    except (FormatRefused, OSError, ValueError, KeyError, TypeError):
        raise ValueError(f"The task settings cannot be used: {path}") from None


def save_habits(folder: Path, habits: Habits) -> None:
    write_document(folder / "tasks.json", {"habits": habits.model_dump(mode="json")})


def past_tokens(folder: Path) -> list[int]:
    """Totals of earlier tasks: numbers only, for the estimate."""
    try:
        rows = read_document(folder / "fuel.json")["totals"]
        return [n for n in rows if type(n) is int][-_PAST:]
    except (FormatRefused, OSError, ValueError, KeyError, TypeError):
        return []


class TaskRun:
    def __init__(
        self,
        session: Any,
        state: AgentState,
        folder: Path,
        *,
        mode: Mode = Mode.ASK,
        habits: Habits | None = None,
        hub: Any = None,
        tell: Callable[[Handover], None] = lambda _: None,
        permission: TaskPermission | None = None,
    ):
        self.state, self.folder, self.habits = state, folder, habits or Habits()
        self.permission = permission or TaskPermission(mode)
        self.fuel = Fuel(self.habits.token_limit)
        self.relay: RelayProvider | None = None
        self.rehearsed = False  # The file steps ran on a copy (D154).
        self._hub, self._tell = hub, tell
        self._base = session
        self._risks = {s.name: s.risk for s in session.registry.specs()}
        phase8 = session.phase8
        # Programs run without asking only where they reach no network, and after a copy was kept.
        self._exchange = (
            Path(phase8.exchange) if phase8 is not None and not phase8.network.allow else None
        )

    def reads(self, name: str) -> bool:
        return self._risks.get(name) == ActionRisk.READ or name.startswith("memory.")

    def wrap(self, session: Any) -> Any:
        """The session this task runs on: same tools, with its limit and its list of models."""
        model = session.model
        name = self._hub.view().get("selected") if self._hub is not None else None
        if self.habits.relay and name is not None:
            guarded = isinstance(model, WorkspaceAdmissionProvider)

            async def build(choice: str) -> Any:
                other = await self._hub.provider_for(choice)
                return WorkspaceAdmissionProvider(other, session.config) if guarded else other

            self.relay = RelayProvider(model, name, self.habits.relay, build, self._tell)
            model = self.relay
        return dataclasses.replace(session, model=FueledProvider(model, self.fuel))

    async def covers(self, pending: PendingApproval) -> bool:
        """Whether this task's mode already answers yes for exactly this call."""
        if pending.call.name in rewind.SHELL:
            if self._exchange is None or self.permission.mode is not Mode.FULL:
                return False
            store = rewind.task_store(self.folder, self.state.task_id)
            try:
                await asyncio.to_thread(rewind.keep_shell, store, self._exchange)
            except (ShadowError, OSError):
                return False  # What cannot be taken back is asked.
        if pending.call.name.startswith("browser.") and private_read(
            self.state, signed_in=self._base.private_pages()
        ):
            return False  # A page can send typed text away by itself (D157).
        return self.permission.covers(pending)

    async def rehearsal(
        self,
        session: Any,
        ask: Callable[[PendingApproval], Awaitable[ApprovalDecision]],
        run: Callable[[Any, Any], Awaitable[Any]],
    ) -> str:
        """Run on a copy, then ask once (D154). Returns one true sentence about the real folder."""
        from zoro.session import write_state
        from zoro.task.rehearsal import rehearse

        state, self.rehearsed = self.state, True
        store = rewind.task_store(self.folder, state.task_id)
        try:
            if session.writer is None:
                raise ShadowError("Choose a folder Zoro may change first")
            async with rehearse(session, session.writer.folder, store, ask) as copy:
                await run(copy.session, copy.allow)
                if state.status != Status.COMPLETED:
                    return "The rehearsal did not finish, so your folder was not changed"
                changes, question = await copy.result()
                if question is None:
                    return "The rehearsal changed nothing, so your folder stays as it is"
                if not (await ask(question)).approved:
                    return "You did not approve the changes, so your folder was not changed"
                stopped = await copy.apply(state, question.call, changes)
                await asyncio.to_thread(write_state, state, session.artifact_root)
                return stopped or f"Applied {len(changes)} changes to your folder"
        except ShadowError as exc:
            if state.status == Status.CREATED:
                state.transition(Status.RUNNING)
                state.failures.append(Failure(code="rehearsal_unavailable", message=str(exc)))
                state.transition(Status.FAILED)
                await asyncio.to_thread(write_state, state, session.artifact_root)
            return f"{exc}. Your folder was not changed"

    def estimate(self) -> tuple[int, int, str]:
        catalog = len(json.dumps([s.model_dump(mode="json") for s in self._base.registry.specs()]))
        config = self._base.config
        return fuel.estimate(past_tokens(self.folder), catalog, config.max_iterations)

    def receipt(self) -> Receipt:
        store = rewind.task_store(self.folder, self.state.task_id)
        handovers = self.relay.handovers if self.relay is not None else ()
        return make(self.state, self.reads, handovers, rewind.shell_kept(store), self.rehearsed)

    async def end(self) -> Receipt:
        """Permission ends with the task; what Rewind needs is written down."""
        self.permission.stop()
        receipt = self.receipt()
        root = self._base.writer.folder if self._base.writer is not None else None

        def write() -> None:
            total = fuel.tokens(self.state.usage)
            if total:
                rows = [*past_tokens(self.folder), total][-_PAST:]
                write_document(self.folder / "fuel.json", {"totals": rows})
            if receipt.can_rewind:
                store = rewind.task_store(self.folder, self.state.task_id)
                store.mkdir(mode=0o700, parents=True, exist_ok=True)
                document = {
                    "state": self.state.model_dump(mode="json"),
                    "root": str(root) if root is not None else None,
                    "reads": sorted(
                        name
                        for name in {*self._risks, *(r.call.name for r in self.state.tool_calls)}
                        if self.reads(name)
                        or (self.rehearsed and name.startswith(rewind.ON_THE_COPY))
                    ),
                }
                write_document(store / "task.json", document)

        try:
            await asyncio.shield(asyncio.to_thread(write))
        except OSError:
            pass  # The receipt is still shown; Rewind will say that it knows nothing.
        return receipt


async def rewind_task(
    folder: Path, task_id: str, undo_history: int = 64, undo_folder: Path | None = None
) -> rewind.Rewound:
    """The button and `zoro rewind`. Only the person can call this."""
    from zoro.tools.workspace.capability import WorkspaceConfigurationError
    from zoro.tools.workspace.mutations import WorkspaceMutations
    from zoro.tools.workspace.write_capability import WorkspaceWriteCapability

    store = rewind.task_store(folder, task_id)
    try:
        saved = await asyncio.to_thread(read_document, store / "task.json")
        state = AgentState.model_validate_json(json.dumps(saved["state"]))
        reads, root = frozenset(saved["reads"]), saved["root"]
    except (FormatRefused, OSError, ValueError, KeyError, TypeError):
        raise ShadowError("Nothing is known about this task that could be taken back") from None

    def is_read(name: str) -> bool:
        return name in reads

    if root is None:
        return await rewind.rewind(state, folder, None, None, is_read)
    try:
        writer = await WorkspaceWriteCapability.open(Path(root))
    except WorkspaceConfigurationError:
        raise ShadowError(f"The folder cannot be opened: {root}") from None
    async with writer:
        mutations = WorkspaceMutations(writer, undo_folder, undo_history=undo_history)
        return await rewind.rewind(state, folder, mutations, Path(root), is_read)
