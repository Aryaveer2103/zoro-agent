"""The shell's per-knight resource factory (D113.2 as repaired by D117 and D118).

K.1 puts each knight's workspace, terminal and browser inside the Phase 8.1 isolation boundary.
A shell-started knight gets its own `WslIsolation` instance over its own new, empty exchange folder
(`<Phase 8 exchange>/knights/<task>/<knight>`, the knight's workspace at `/project`), with the
isolated terminal `execution.shell` under the owner's configured Phase 8 limits and network. Every
command asks on the normal card; the knight sees nothing of another knight's folder.

A knight whose task needs a browser additionally gets its own isolated browser (D118): a separate
long-lived Phase 8 unit running the owner's pinned Chromium, driven through
`IsolatedPlaywrightBackend`, with its network ending at that knight's own trust gate. Only when the
pinned runtime is configured (and, in the shell, its readiness check passed) are browser tools
offered; otherwise the task refuses.

There is no host path of any kind: no host browser, no host shell, no host folder grant, and no
fallback when isolation or the pinned browser is absent. The model provider is the session's
stateless transport; each knight wraps it in its own budget.
"""

import asyncio
import math
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any

from zoro.execution.tools import register_execution_tools
from zoro.isolation.backend import WslIsolation, isolation_class
from zoro.isolation.browser import IsolatedBrowserSession, check_runtime
from zoro.knights.runtime import KnightContext, KnightResources, ResourceFactory
from zoro.tools.base import ToolError
from zoro.tools.browser.isolated import IsolatedPlaywrightBackend
from zoro.tools.browser.tools import register_browser_tools
from zoro.tools.registry import ToolRegistry

# The tool a shell-started knight may use: the isolated terminal and nothing wider. Least
# authority: `execution.python` adds nothing a terminal cannot run, so it is not offered.
KNIGHT_TOOLS = ("execution.shell",)
# Browser tools for a knight that needs one (D118). No screenshot: it writes to host disk.
BROWSER_TOOLS = (
    "browser.navigate",
    "browser.get_page_state",
    "browser.click",
    "browser.type",
    "browser.select",
    "browser.wait_for",
    "browser.extract_text",
)
IsolationFactory = Callable[..., Any]
Check = Callable[[Any, Any], Awaitable[None]]


def unavailable() -> ToolError:
    return ToolError(
        "knight_isolation_unavailable",
        "Knights run only inside Phase 8 isolation, and none is configured",
    )


def default_isolation(exchange: Path, **options: Any) -> WslIsolation:
    """D127: the platform's controller (WslIsolation on Windows, BwrapIsolation on Linux)."""
    return isolation_class()(exchange, **options)


def knight_browser_refusal() -> ToolError | None:
    """D127 L1c: the knights' isolated browser is Windows-only; elsewhere a typed refusal."""
    from zoro import platform
    from zoro.platform import Feature

    if platform.available(Feature.KNIGHT_BROWSER):
        return None
    refusal = platform.refusal(Feature.KNIGHT_BROWSER)
    error = ToolError(refusal.code, str(refusal))
    error.__cause__ = refusal
    return error


def browser_unavailable() -> ToolError:
    return ToolError(
        "browser_runtime_unavailable",
        "This knight needs a browser, and no pinned isolated browser is configured",
    )


def _protected(config: Any) -> tuple[Path, ...]:
    source = getattr(config, "_source", None)
    return (*getattr(config, "_protected", ()), *((source,) if source else ()))


def session_factory(
    session: Any,
    *,
    isolation_factory: IsolationFactory = default_isolation,
    trusted_destinations: tuple[str, ...] = (),
    artifact_root: Path | None = None,
) -> ResourceFactory:
    async def make(ctx: KnightContext) -> KnightResources:
        config = getattr(session, "phase8", None)
        if config is None:
            raise unavailable()
        wants_browser = any(tool in BROWSER_TOOLS for tool in ctx.spec.tools)
        if wants_browser and (refused := knight_browser_refusal()) is not None:
            raise refused
        runtime = getattr(config, "browser", None)
        if wants_browser and runtime is None:
            raise browser_unavailable()  # Never a host browser instead.
        exchange = Path(config.exchange) / "knights" / ctx.task_id / ctx.knight_id
        # A new, empty folder per knight: nothing of another knight's work is in its /project.
        await asyncio.to_thread(exchange.mkdir, parents=True, exist_ok=False)
        isolation = await asyncio.to_thread(
            isolation_factory, exchange, distro=config.distro, trusted_paths=_protected(config)
        )
        registry = ToolRegistry()
        register_execution_tools(registry, isolation, limits=config.limits, network=config.network)
        stack = AsyncExitStack()
        try:
            if wants_browser and runtime is not None:
                pinned = runtime
                limits = config.browser_limits
                seconds = min(limits.seconds, max(10, math.ceil(ctx.spec.budget.wall_s)))
                limits = limits.model_copy(update={"seconds": seconds})

                def open_session(egress: tuple[str, int]) -> IsolatedBrowserSession:
                    # This knight's own unit, sandbox, CDP link and egress channels.
                    return IsolatedBrowserSession(isolation, pinned, limits, egress)

                root = artifact_root / "knights" if artifact_root is not None else exchange
                backend = IsolatedPlaywrightBackend(
                    open_session=open_session,
                    artifact_dir=root / ctx.task_id / ctx.knight_id,
                    trusted_destinations=trusted_destinations,
                )
                await stack.enter_async_context(backend)
                register_browser_tools(registry, backend)
        except BaseException:
            await stack.aclose()
            raise
        # Each isolated run stops and verifies its own service; the browser unit is stopped by the
        # stack. The knight's folder is task output, never deleted (as in Phase 8).
        return KnightResources(registry=registry, model=session.model, stack=stack)

    return make


def tool_names(session: Any, *, browser: bool = False) -> tuple[str, ...]:
    """The tools a shell-started knight may use: the isolated terminal when the owner's Phase 8
    isolation is configured, plus the browser tools only when asked for and a pinned isolated
    browser is configured. Never computed from model text."""
    config = getattr(session, "phase8", None)
    if config is None:
        return ()
    if (
        browser
        and getattr(config, "browser", None) is not None
        and knight_browser_refusal() is None
    ):
        return (*KNIGHT_TOOLS, *BROWSER_TOOLS)
    return KNIGHT_TOOLS


async def browser_problem(
    session: Any,
    *,
    check: Check = check_runtime,
    isolation_factory: IsolationFactory = default_isolation,
) -> str | None:
    """None when the pinned isolated browser is ready; otherwise the visible refusal code."""
    config = getattr(session, "phase8", None)
    runtime = getattr(config, "browser", None) if config is not None else None
    if config is None or runtime is None:
        return "browser_runtime_unavailable"
    if (refused := knight_browser_refusal()) is not None:
        return refused.code
    try:
        controller = await asyncio.to_thread(
            isolation_factory,
            Path(config.exchange),
            distro=config.distro,
            trusted_paths=_protected(config),
        )
        await check(controller, runtime)
    except ToolError as exc:
        return exc.code
    return None
