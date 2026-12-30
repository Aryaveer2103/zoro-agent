"""Resources opened once and shared by every run: the CLI uses one per goal, the shell one
per process (D15). The agent loop itself stays in `AgentRuntime`."""

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import partial
from importlib.util import find_spec
from pathlib import Path
from typing import Any, Literal

import httpx

from zoro.agent.context import DEFAULT_MAX_INPUT_BYTES
from zoro.agent.runtime import AgentRuntime, RuntimeConfig
from zoro.agent.state import MEMORY_RECALL_ID as MEMORY_RECALL_ID  # Re-exported (D129.2).
from zoro.agent.state import AgentState, Status
from zoro.contracts import exception_chain
from zoro.engines.base import engine_of
from zoro.intelligence.generative.base import GenerativeModelProvider
from zoro.intelligence.generative.compatible import CompatibleProvider
from zoro.online import back, lost
from zoro.policy.approvals import ApprovalDecision, PendingApproval
from zoro.telemetry import event
from zoro.tools.base import ToolError
from zoro.tools.browser.playwright_backend import PlaywrightBackend
from zoro.tools.browser.tools import register_browser_tools, register_look, register_upload
from zoro.tools.registry import ToolRegistry
from zoro.tools.workspace.capability import WorkspaceCapability
from zoro.tools.workspace.tools import (
    WorkspaceAdmissionProvider,
    register_workspace_create,
    register_workspace_tools,
)
from zoro.tools.workspace.write_capability import WorkspaceWriteCapability

Approval = Callable[[PendingApproval], Awaitable[ApprovalDecision]]
Checkpoint = Callable[[], Awaitable[None]]


# A step or a card between two answers takes longer than the 5 s that httpx keeps a connection.
KEEP_WARM = httpx.Limits(max_connections=20, max_keepalive_connections=5, keepalive_expiry=120)

_DOUBTS = {
    "loading": "the page is still loading something",
    "invalid": "the page marks a field that you filled as wrong",
    "missing": "a required field of the form that you filled is still empty",
}


@dataclass
class Session:
    """Mutable only between tasks: add_read_grant may add the read tools and wrap the model."""

    config: RuntimeConfig
    artifact_root: Path
    model: GenerativeModelProvider
    registry: ToolRegistry
    browser: Any  # PlaywrightBackend, or a test double with the same tool methods.
    desktop: Any = None  # DesktopController when --desktop-config is given (Phase 5).
    mutations: Any = None  # WorkspaceMutations with a write grant (undo history view).
    writer: Any = None  # WorkspaceWriteCapability, for the same-root check of a later read grant.
    reader: Any = None  # WorkspaceCapability: the one read grant, at start or chosen later.
    stack: AsyncExitStack | None = field(default=None, repr=False)
    # Phase 6 (D89): the person's local memory store, when the host asked for one. It is data
    # only; nothing in it reaches the registry, the policy or an approval.
    memory: Any = None  # MemoryService, or None (off, or it could not be opened).
    memory_problem: str | None = None  # Fixed text saying why it is off, never file contents.
    # Phase 8 owner configuration, when given: knights get their own isolation from it (D117).
    phase8: Any = None
    undo_history: int = 64
    documents: bool = False  # Document tools come with a folder that is chosen later.
    signed_in: bool = False  # The browser uses the person's own profile (D150, D157).
    # D179: a saved shortcut (its provider, its config, whom to tell) goes before `model`.
    first: "tuple[Any, RuntimeConfig, Callable[[str], None]] | None" = None
    knights: bool = False  # D212: two or three readers at once. Off.
    tell: Callable[[str], None] = lambda _: None  # Shows the person a line during a task.

    def private_pages(self) -> bool:
        """Whether pages can show what only this person sees: their own profile, or a browser they
        used themselves since it opened (take over, or a field Zoro does not fill in; D170)."""
        return self.signed_in or bool(getattr(self.browser, "person_used", False))

    async def doubts(self, state: AgentState) -> str | None:
        """D183: what on the page speaks against "done", in fixed words. No text of the page."""
        look = getattr(self.browser, "doubts", None)
        used = any(
            r.status == "succeeded" and r.call.name.startswith("browser.") for r in state.tool_calls
        )
        if look is None or not used:
            return None
        try:
            found = await look()
        except ToolError:  # There is no page any more.
            return None
        said = [_DOUBTS[code] for code in found if code in _DOUBTS]
        if not said:
            return None
        return (
            f"Before you finish: {'; '.join(said)}. Look at the page again. "
            "If the goal is really reached, finish again."
        )


async def add_read_grant(session: Session, root: Path) -> None:
    """U.1 (D77): the person picked a folder in the system dialog; it becomes this session's one
    read-only grant until quit. Never called by onboarding; never a write grant."""
    if session.reader is not None:
        raise ValueError("A folder is already readable in this session")
    if session.stack is None:
        raise ValueError("This session cannot add a folder")
    workspace = await session.stack.enter_async_context(await WorkspaceCapability.open(root))
    if session.writer is not None:
        session.writer.require_same_root(workspace)
    _use_reader(session, workspace)


async def add_write_grant(session: Session, root: Path) -> None:
    """D167: the person picked this folder in the system dialog for changes. Reading comes with it.
    Every change still goes through the policy and, unless the person chose otherwise for one
    task, an approval. Until quit; never stored; never called by onboarding."""
    if session.writer is not None:
        raise ValueError("Files in a folder can already be changed in this session")
    if session.stack is None:
        raise ValueError("This session cannot add a folder")
    writer = await session.stack.enter_async_context(await WorkspaceWriteCapability.open(root))
    if session.reader is not None:
        writer.require_same_root(session.reader)
    else:
        workspace = await session.stack.enter_async_context(await WorkspaceCapability.open(root))
        writer.require_same_root(workspace)
        _use_reader(session, workspace)
    register_workspace_create(session.registry, writer)
    from zoro.tools.workspace.mutation_tools import register_workspace_mutations
    from zoro.tools.workspace.mutations import WorkspaceMutations

    session.mutations = WorkspaceMutations(writer, undo_history=session.undo_history)
    register_workspace_mutations(session.registry, session.mutations)
    if session.documents:
        from zoro.tools.documents.tools import register_document_tools

        register_document_tools(session.registry, None, writer)
    session.writer = writer
    session.config = fit_catalog(session.config, session.registry)


def _use_reader(session: Session, workspace: WorkspaceCapability) -> None:
    register_workspace_tools(session.registry, workspace)
    register_upload(session.registry, session.browser, workspace.read_bytes)
    if session.documents:
        from zoro.tools.documents.tools import register_document_tools

        register_document_tools(session.registry, workspace, None)
    session.config = fit_catalog(session.config, session.registry)
    if not isinstance(session.model, WorkspaceAdmissionProvider):
        session.model = WorkspaceAdmissionProvider(session.model, session.config)
    session.reader = workspace


# The tool catalog Zoro had when max_input_bytes was chosen. Beyond it the ceiling grows with the
# catalog, so more tools never leave less room for what they return (D138).
_BASE_CATALOG_BYTES = 4_500
_MAX_INPUT_BYTES = 64_000


def fit_catalog(config: RuntimeConfig, registry: ToolRegistry) -> RuntimeConfig:
    size = len(json.dumps([s.arguments for s in registry.specs()]).encode())
    size += sum(len(s.name) + len(s.description) + 60 for s in registry.specs())
    extra = max(0, size - _BASE_CATALOG_BYTES)
    if not extra:
        return config
    ceiling = min(_MAX_INPUT_BYTES, DEFAULT_MAX_INPUT_BYTES + extra)
    return config.model_copy(update={"max_input_bytes": max(config.max_input_bytes, ceiling)})


def _can_point(wanted: bool) -> bool:
    """D231: this computer has the parts for work in windows; without them nothing changes."""
    from zoro import platform
    from zoro.platform import Feature

    if not wanted or not platform.available(Feature.DESKTOP):
        return False
    return platform.current() is platform.System.WINDOWS or find_spec("gi") is not None


@asynccontextmanager
async def open_session(
    config: RuntimeConfig,
    *,
    model: str,
    base_url: str,
    api_key: str,
    artifact_root: Path,
    headless: bool,
    artifact_dir: Path | None = None,
    trusted_destinations: tuple[str, ...] = (),
    workspace_root: Path | None = None,
    workspace_write_root: Path | None = None,
    undo_history: int = 64,
    undo_folder: Path | None = None,
    action_format: Literal["json_object", "tools"] = "tools",
    rate_limit_wait_s: float = 0,
    browser_factory: Callable[..., Any] = PlaywrightBackend,
    provider_factory: Callable[[httpx.AsyncClient], Awaitable[GenerativeModelProvider]]
    | None = None,
    desktop_config: Path | None = None,
    pointing: bool = False,  # D231: the shell can hand one window over by a click.
    desktop_factory: Callable[[Any], Any] | None = None,
    memory_path: Path | None = None,
    phase8_config: Path | None = None,
    downloads_dir: Path | None = None,
    browser_profile: Path | None = None,
    web: bool = False,
    search_url: str | None = None,
    documents: bool = False,
    can_see: Callable[[], bool] | None = None,
    picture_goes_to: Callable[[], str] | None = None,
    mcp_config: Path | None = None,
    clipboard: bool = False,
) -> AsyncIterator[Session]:
    """Open workspace grants, the HTTP client, the provider and the browser; close all on exit.

    `artifact_dir` is where browser screenshots go (default: `artifact_root`)."""
    if phase8_config is not None:
        from zoro import platform
        from zoro.platform import Feature

        platform.require(Feature.ISOLATION)  # D127: before the config is read or anything opens.
    # Non-streaming inference may be silent for most of the run budget.
    # The runtime still enforces one total deadline across all iterations.
    timeout = httpx.Timeout(min(30.0, config.timeout_seconds), read=config.timeout_seconds)
    async with AsyncExitStack() as stack:
        workspace = None
        if workspace_root is not None:
            workspace = await stack.enter_async_context(
                await WorkspaceCapability.open(workspace_root)
            )
        writer = None
        if workspace_write_root is not None:
            writer = await stack.enter_async_context(
                await WorkspaceWriteCapability.open(workspace_write_root)
            )
            if workspace is not None:
                writer.require_same_root(workspace)
        client = await stack.enter_async_context(
            httpx.AsyncClient(timeout=timeout, limits=KEEP_WARM)
        )
        provider: GenerativeModelProvider
        if provider_factory is not None:
            # The factory owns the provider (the shell's model hub). With no model chosen yet
            # (U.2, D78) `model` is empty, so no default provider is built from it.
            provider = await provider_factory(client)
        else:
            provider = CompatibleProvider(
                client,
                base_url=base_url,
                model=model,
                api_key=api_key,
                action_format=action_format,
                rate_limit_wait_s=rate_limit_wait_s,
            )
        chosen = {"downloads_dir": downloads_dir, "profile_dir": browser_profile}
        browser = await stack.enter_async_context(
            browser_factory(
                **{name: path for name, path in chosen.items() if path is not None},
                artifact_dir=artifact_dir or artifact_root,
                headless=headless,
                trusted_destinations=trusted_destinations,
            )
        )
        registry = ToolRegistry()
        register_browser_tools(registry, browser)
        if can_see is not None:
            register_look(registry, browser, can_see)
        if web:
            from zoro.tools.web.tools import register_web_tools

            register_web_tools(registry, browser, search_url)
        phase8 = None
        if phase8_config is not None:
            from zoro.execution.config import attach_phase8, load_config

            phase8 = await asyncio.to_thread(
                load_config,
                phase8_config,
                trusted_paths=(
                    artifact_root,
                    artifact_dir or artifact_root,
                    *((memory_path.parent,) if memory_path else ()),
                ),
            )
            execution = await attach_phase8(registry, phase8)
            stack.push_async_callback(execution.close)
        if workspace is not None:
            register_workspace_tools(registry, workspace)
            register_upload(registry, browser, workspace.read_bytes)
        mutations = None
        if writer is not None:
            register_workspace_create(registry, writer)
            from zoro.tools.workspace.mutation_tools import register_workspace_mutations
            from zoro.tools.workspace.mutations import WorkspaceMutations

            mutations = WorkspaceMutations(writer, undo_folder, undo_history=undo_history)
            register_workspace_mutations(registry, mutations)
        desktop = None
        if desktop_config is not None or _can_point(pointing):
            # Phase 5: without the operator's allowlist, no desktop tool exists.
            from zoro.desktop.apps import AllowList
            from zoro.desktop.service import DesktopController
            from zoro.desktop.tools import register_desktop_tools

            allow = AllowList.load(desktop_config) if desktop_config is not None else AllowList(())
            factory = desktop_factory or DesktopController
            try:
                desktop = await stack.enter_async_context(factory(allow))
            except Exception:
                if desktop_config is not None:
                    raise
                desktop = None  # Only the widget would have used it, and it says so itself.
        if desktop is not None:
            register_desktop_tools(registry, desktop)
            registry.asleep = lambda name: allow.empty and name.startswith("desktop.")
            if can_see is not None:
                from zoro.desktop.tools import register_desktop_look

                goes_to = picture_goes_to or (lambda: "the model you chose")
                register_desktop_look(registry, desktop, can_see, goes_to)
        if documents and (workspace is not None or writer is not None):
            from zoro.tools.documents.tools import register_document_tools

            register_document_tools(registry, workspace, writer)
        if clipboard:
            from zoro.tools.clipboard import available, register_clipboard_tools

            if available():
                register_clipboard_tools(registry)
        if mcp_config is not None:
            from zoro.intelligence.generative.credentials import CredentialStore
            from zoro.mcp.store import McpStore
            from zoro.mcp.tools import McpServers, register_mcp_tools

            listed = await asyncio.to_thread(McpStore(mcp_config).load)
            servers = McpServers(listed, mcp_config.parent / "mcp", CredentialStore())
            register_mcp_tools(registry, await stack.enter_async_context(servers))
        config = fit_catalog(config, registry)
        if workspace is not None or writer is not None:
            provider = WorkspaceAdmissionProvider(provider, config)
        memory, memory_problem = None, None
        if memory_path is not None:
            from zoro.memory.errors import MemoryStoreError
            from zoro.memory.service import MemoryService

            try:
                memory = await MemoryService.open(memory_path)
            except MemoryStoreError as exc:
                memory_problem = str(exc)  # Zoro still starts; the file is left untouched.
            else:
                stack.push_async_callback(memory.close)
        yield Session(
            config,
            artifact_root,
            provider,
            registry,
            browser,
            desktop,
            mutations=mutations,
            writer=writer,
            reader=workspace,
            stack=stack,
            memory=memory,
            memory_problem=memory_problem,
            phase8=phase8,
            undo_history=undo_history,
            documents=documents,
            signed_in=browser_profile is not None,
        )


def write_state(state: AgentState, artifact_root: Path) -> Path:
    state.finished_at = state.finished_at or datetime.now(UTC)
    artifact_dir = artifact_root / state.task_id
    artifact_dir.mkdir(parents=True, exist_ok=True)
    state_path = artifact_dir / "state.json"
    # Remembered text is not copied into run artifacts: deleting a memory must not leave a copy.
    kept = [o for o in state.observations if o.call_id != MEMORY_RECALL_ID]
    shown = (
        state
        if len(kept) == len(state.observations)
        else state.model_copy(update={"observations": kept})
    )
    from zoro.storage import write_state as write_disk_state

    write_disk_state(state_path, shown.model_dump_json(indent=2).encode("utf-8"))
    return state_path


async def run_goal(
    session: Session,
    state: AgentState,
    approval: Approval,
    *,
    checkpoint: Checkpoint | None = None,
    taken_over: Callable[[], bool] | None = None,
    project_id: str | None = None,
    skill: tuple[str, int] | None = None,
    gate: Any = None,
    journal: Any = None,
    resume: Any = None,
) -> Path:
    """Run one goal on an open session; state.json is written however the run ends, and the
    finished run is then kept in the person's history when a store is open (D89).

    Phase 7 wraps the registry, never the runtime: the action journal (D100) records every write
    around its effect, and a write gate (D99) checks it again when it executes. `resume` marks a
    run that proposes an interrupted task's recorded steps again (7.2)."""
    registry: ToolRegistry = session.registry
    if session.knights:
        from zoro.task.knights import Knights, tool

        more = ToolRegistry()
        for one in [*registry.tools(), tool(Knights(session, state))]:
            more.register(one)
        registry = more
    run = None
    if journal is not None:
        from zoro.autonomy.journal import JournaledRegistry

        if resume is not None:
            run = await journal.resume_run(resume.run_id, state)
            resume.provider.on_propose = run.expect
        else:
            run = await journal.open_run(state, project_id=project_id)
        registry = JournaledRegistry(registry, run, state)
    if gate is not None:
        from zoro.autonomy.gate import GatedRegistry

        registry = GatedRegistry(registry, gate, state)
    try:
        runtime = _runtime(session, registry, approval, checkpoint)
        runtime.taken_over = taken_over
        runtime.reconnect = partial(back, session.tell)
        await runtime.run(state)
    finally:
        try:
            path = write_state(state, session.artifact_root)
        finally:
            try:
                await remember_run(session, state, project_id, skill)
            finally:
                if run is not None:
                    await _end_journal(run, state, resume is not None)
    return path


def _runtime(
    session: Session, registry: ToolRegistry, approval: Approval, checkpoint: Checkpoint | None
) -> AgentRuntime:
    rest = _model_runtime(session, registry, approval, checkpoint)
    if session.first is None:
        return rest
    from zoro.memory.replay import ReplayRuntime

    provider, config, tell = session.first
    return ReplayRuntime(
        provider,
        registry,
        config=config,
        approval=approval,
        checkpoint=checkpoint,
        signed_in=session.private_pages,
        rest=rest,
        tell=tell,
    )


def _model_runtime(
    session: Session, registry: ToolRegistry, approval: Approval, checkpoint: Checkpoint | None
) -> AgentRuntime:
    """Zoro's own loop, or the one where the person's agent program thinks (D173)."""
    chosen = engine_of(session.model)
    if chosen is None:
        return AgentRuntime(
            session.model,
            registry,
            config=session.config,
            approval=approval,
            checkpoint=checkpoint,
            signed_in=session.private_pages,
            doubts=session.doubts,
        )
    from zoro.engines.runtime import EngineRuntime
    from zoro.task.fuel import FueledProvider
    from zoro.task.relay import RelayProvider

    fueled = session.model if isinstance(session.model, FueledProvider) else None
    relay = fueled.inner if fueled is not None else None
    return EngineRuntime(
        chosen,
        registry,
        config=session.config,
        approval=approval,
        checkpoint=checkpoint,
        signed_in=session.private_pages,
        doubts=session.doubts,
        spend=fueled.spend if fueled is not None else lambda _: True,
        hand_over=relay.hand_over if isinstance(relay, RelayProvider) else None,
        tell=session.tell,
        others=session.model,
    )


async def _end_journal(run: Any, state: AgentState, resumed: bool) -> None:
    """Close the task's journal. The person's own "no" on a resumed step gives that step up; a
    refusal by the write check, a rule or Zoro itself does not (D104). The file stays while a
    step may have happened or a resumed task still has steps that need the person."""
    try:
        declined = {
            o.call_id
            for o in state.observations
            if o.error is not None and o.error.code == "approval_denied"
        }
        failure = state.failures[-1].code if state.failures else ""
        gone = state.status in (Status.FAILED, Status.TIMED_OUT) and lost(failure)
        for record in state.tool_calls if resumed or gone else ():
            action = run.links.get(record.call.id)
            if record.status == "denied" and record.call.id in declined and action is not None:
                await asyncio.shield(run.dropped(action))
        if not gone:  # D211: else it stays among the unfinished tasks, with its steps.
            await asyncio.shield(run.end(state.status))
    except Exception as exc:
        event("journal_unavailable", task_id=state.task_id, reason=exception_chain(exc))


async def remember_run(
    session: Session,
    state: AgentState,
    project_id: str | None,
    skill: tuple[str, int] | None = None,
) -> None:
    """Keep a finished run. A store failure is reported and never changes the run: the run is
    already over, its state.json is written and nothing about it is retried."""
    memory = session.memory
    if memory is None:
        return
    try:
        # Shielded: a task cancelled at quit still leaves its (cancelled) run in the history.
        extra = {"skill": skill} if skill is not None else {}
        await asyncio.shield(memory.record_run(state, project_id=project_id, **extra))
    except Exception as exc:
        event("memory_unavailable", task_id=state.task_id, reason=exception_chain(exc))
