"""Composition root: configuration and resource lifetimes live outside the agent loop."""

import argparse
import asyncio
import os
import sys
from functools import partial
from pathlib import Path
from typing import Any, Literal

import httpx  # noqa: F401  (tests replace httpx.AsyncClient through this module)
from pydantic import ValidationError

from zoro import approval_view, powers
from zoro.agent.runtime import RuntimeConfig
from zoro.agent.state import AgentState, Status
from zoro.contracts import Failure, exception_chain
from zoro.intelligence.generative.base import GenerativeModelProvider
from zoro.intelligence.generative.credentials import CredentialError
from zoro.intelligence.generative.preflight import startup_check
from zoro.intelligence.generative.registry import ModelChoice
from zoro.intelligence.generative.vision import picture_goes_to, sees_images
from zoro.platform import local_data
from zoro.policy.approvals import ApprovalDecision, PendingApproval
from zoro.product import DATA_FOLDER
from zoro.session import Approval, Session, open_session, run_goal, write_state
from zoro.task.permission import WORDS, Mode
from zoro.task.relay import Handover
from zoro.task.run import Habits, TaskRun, load_habits, rewind_task, save_habits
from zoro.task.shadow import ShadowError
from zoro.telemetry import configure_logging
from zoro.tools.base import ToolError
from zoro.tools.browser.playwright_backend import PlaywrightBackend
from zoro.tools.browser.trust import DestinationTrust
from zoro.tools.workspace.capability import WorkspaceConfigurationError


async def _prompt_approval(pending: PendingApproval) -> ApprovalDecision:
    view = await approval_view.resolve(pending)  # Refuses exactly what the shell refuses.
    call, notice, prompt = pending.call, view.notice, view.prompt
    print(notice, file=sys.stderr)
    if view.picture is not None:  # Nobody can approve what they cannot see (D195).
        print("Refused: this needs Zoro's window, where you see the exact spot.", file=sys.stderr)
        return ApprovalDecision(call_id=call.id, approved=False, refused_by="system")
    for line in view.details:
        print(line, file=sys.stderr)
    while True:
        try:
            # A terminal read is intentionally on the main thread: Ctrl+C/EOF closes this
            # live session promptly, while the runtime has suspended its active deadline.
            answer = input(prompt)  # noqa: ASYNC250
        except (EOFError, KeyboardInterrupt) as exc:
            raise asyncio.CancelledError("Approval input closed") from exc
        if answer.strip().casefold() in {"yes", "y"}:
            return ApprovalDecision(call_id=call.id, approved=True)
        if answer.strip().casefold() in {"no", "n"}:
            return ApprovalDecision(call_id=call.id, approved=False)
        print("Enter yes or no; no action has run.", file=sys.stderr)


async def _run_task(
    session: Session, state: AgentState, folder: Path, mode: Mode, rehearse: bool
) -> None:
    def tell(step: Handover) -> None:
        print(f"Limit reached: {step.before} -> {step.after} ({step.why})", file=sys.stderr)

    hub = session.model
    while hasattr(hub, "provider"):  # The admission check around it.
        hub = hub.provider
    habits = await asyncio.to_thread(load_habits, folder)
    task = TaskRun(session, state, folder, mode=mode, habits=habits, hub=hub, tell=tell)
    low, high, source = task.estimate()
    print(
        f"Estimate: about {low:,} to {high:,} tokens (from {source}); limit {habits.token_limit:,}",
        file=sys.stderr,
    )

    async def ask(pending: PendingApproval) -> ApprovalDecision:
        view = await approval_view.resolve(pending)
        if await task.covers(pending):
            print(f"Allowed by your choice: {view.notice}", file=sys.stderr)
            return ApprovalDecision(call_id=pending.call.id, approved=True)
        return await _prompt_approval(pending)

    try:
        inner = task.wrap(session)
        if rehearse:
            print(await task.rehearsal(inner, ask, partial(_goal, state)), file=sys.stderr)
        else:
            await run_goal(inner, state, ask)
    finally:
        receipt = await task.end()
        print("\n".join(receipt.lines()), file=sys.stderr)
        if receipt.can_rewind:
            print(f"  Take it all back: zoro rewind {state.task_id}", file=sys.stderr)


async def _goal(state: AgentState, session: Session, ask: Approval) -> None:
    await run_goal(session, state, ask)


def _rewind(argv: list[str]) -> None:
    parser = argparse.ArgumentParser(prog="zoro rewind", description="Take back a task's changes")
    parser.add_argument("task_id")
    args = parser.parse_args(argv)
    try:
        back = asyncio.run(rewind_task(powers.data_folder(), args.task_id))
    except (ShadowError, ToolError, powers.PowersError) as exc:
        print(f"zoro rewind: {exc}", file=sys.stderr)
        raise SystemExit(1) from None
    for title, rows in (
        ("Taken back", back.done),
        ("Left as it is", back.left),
        ("Cannot be undone", back.never),
    ):
        for row in rows:
            print(f"{title}: {row}")
    raise SystemExit(1 if back.left else 0)


def _habits(argv: list[str]) -> None:
    parser = argparse.ArgumentParser(
        prog="zoro limits", description="The token limit of a task, and what happens at a limit"
    )
    parser.add_argument("--tokens", type=int, help="Hard limit for one task")
    parser.add_argument(
        "--relay",
        nargs="*",
        metavar="PROVIDER:MODEL",
        help="Go on with these models, in this order, when one reaches its limit; empty = off",
    )
    args = parser.parse_args(argv)
    try:
        folder = powers.data_folder()
        habits = load_habits(folder)
        if args.tokens is not None:
            habits = Habits(relay=habits.relay, token_limit=args.tokens)
        if args.relay is not None:
            relay = tuple(ModelChoice.parse(name).id for name in args.relay)
            habits = Habits(relay=relay, token_limit=habits.token_limit)
        if args.tokens is not None or args.relay is not None:
            save_habits(folder, habits)
    except ValidationError:
        parser.error("The limit is 1,000 tokens or more, and at most 5 models fit on the list")
    except ValueError as exc:
        parser.error(str(exc))
    print(f"Limit for one task: {habits.token_limit:,} tokens")
    print(f"When a model reaches its limit: {' -> '.join(habits.relay) or 'stop (relay is off)'}")


async def _execute(
    state: AgentState,
    config: RuntimeConfig,
    *,
    model: str,
    base_url: str,
    artifact_root: Path,
    headed: bool,
    trusted_destinations: tuple[str, ...] = (),
    workspace_root: Path | None = None,
    workspace_write_root: Path | None = None,
    action_format: Literal["json_object", "tools"] = "tools",
    undo_history: int = 64,
    phase8_config: Path | None = None,
    options: dict[str, Any] | None = None,
    folder: Path | None = None,
    mode: str = "ask",
    rehearse: bool = False,
) -> int:
    async def provider_factory(client: httpx.AsyncClient) -> GenerativeModelProvider:
        from zoro.intelligence.generative.hub import ModelHub

        hub = ModelHub(client, action_format=action_format, rate_limit_wait_s=30)
        await hub.initialize(ModelChoice.parse(model, base_url=base_url))
        return hub

    try:
        async with open_session(
            config,
            model=model,
            base_url=base_url,
            api_key="",
            provider_factory=provider_factory,
            artifact_root=artifact_root,
            artifact_dir=artifact_root / state.task_id,
            headless=not headed,
            trusted_destinations=trusted_destinations,
            workspace_root=workspace_root,
            workspace_write_root=workspace_write_root,
            undo_history=undo_history,
            action_format=action_format,
            rate_limit_wait_s=30,
            browser_factory=PlaywrightBackend,
            phase8_config=phase8_config,
            **(options or {}),
        ) as session:
            if folder is None:
                await run_goal(session, state, _prompt_approval)
            else:
                await _run_task(session, state, folder, Mode(mode), rehearse)
            if state.failures and state.failures[-1].code == "workspace_configuration_error":
                print(state.failures[-1].message, file=sys.stderr)
                return 2
    except WorkspaceConfigurationError as exc:
        if state.status == Status.CREATED:
            state.transition(Status.RUNNING)
            state.transition(Status.FAILED)
        state.failures.append(Failure(code="workspace_configuration_error", message=str(exc)))
        print(f"Workspace configuration error: {exc}", file=sys.stderr)
        return 2
    except asyncio.CancelledError:
        if state.status == Status.CREATED:
            state.transition(Status.RUNNING)
            state.transition(Status.CANCELLED)
        raise
    except CredentialError as exc:  # Its text never holds a key.
        if state.status == Status.CREATED:
            state.transition(Status.RUNNING)
            state.transition(Status.FAILED)
        state.failures.append(Failure(code="credential_error", message=str(exc)))
        print(f"The model's key cannot be read: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        if state.status == Status.CREATED:
            state.transition(Status.RUNNING)
            state.transition(Status.FAILED)
        state.failures.append(
            Failure(
                code="resource_error",
                message=f"Resource setup/cleanup failed ({exception_chain(exc)})",
            )
        )
        print(
            "Browser/provider setup failed; check installation and configuration.", file=sys.stderr
        )
        return 1
    finally:
        # Also covers setup and cleanup failures, which happen outside run_goal.
        state_path = write_state(state, artifact_root)
        print(f"State: {state_path.resolve()}", file=sys.stderr)

    if state.status == Status.COMPLETED:
        print(state.final_result)
        return 0
    if state.failures:
        print(f"{state.status}: {state.failures[-1].message}", file=sys.stderr)
    return 1


def default_artifacts() -> Path:
    """Beside Zoro's other data: a window started from the menu has no useful working folder."""
    base = local_data()
    return Path(base) / DATA_FOLDER / "runs" if base else Path("artifacts")


def chosen_model() -> str:
    """The model the person chose in the window; empty when there is none."""
    from zoro.persona.settings import load, settings_path

    try:
        return load(settings_path()).model
    except ValueError:
        return ""


def add_run_options(
    parser: argparse.ArgumentParser, *, headed: bool = True, timeout: float = 120
) -> None:
    """Options shared by `zoro` and `zoro-shell` (the shell has no goal and no --headed)."""
    parser.add_argument(
        "--model",
        default=os.getenv("ZORO_MODEL", ""),
        help="provider:model, e.g. groq:openai/gpt-oss-120b or ollama:qwen3:4b",
    )
    parser.add_argument(
        "--base-url", default=os.getenv("ZORO_BASE_URL", "http://localhost:11434/v1")
    )
    parser.add_argument("--max-iterations", type=int, default=12)
    parser.add_argument(
        "--timeout",
        type=float,
        default=timeout,
        help=f"Run deadline in seconds; also the model HTTP read allowance (default: {timeout:g})",
    )
    parser.add_argument(
        "--artifacts",
        type=Path,
        default=default_artifacts(),
        help="Folder for the record of each task (default: %(default)s)",
    )
    parser.add_argument(
        "--phase8-config",
        type=Path,
        default=None,
        help="Explicit owner isolation/tool config; OFF unless supplied",
    )
    if headed:
        parser.add_argument("--headed", action="store_true")
    parser.add_argument("--action-format", choices=["json_object", "tools"], default="tools")
    parser.add_argument(
        "--workspace-root",
        type=Path,
        help="A folder that Zoro may read",
    )
    parser.add_argument(
        "--workspace-write-root",
        type=Path,
        help="A folder that Zoro may read, and create, edit, organise and undo files in; it asks "
        "before each change",
    )
    parser.add_argument(
        "--undo-history",
        type=_undo_history,
        default=64,
        metavar="N",
        help="Undo history: last N operations (default 64); N is 1-1000, older finished "
        "operations are pruned oldest-first",
    )
    parser.add_argument(
        "--trust-destination",
        action="append",
        default=[],
        metavar="HTTP_ORIGIN_WITH_PORT",
        help="Explicitly trust one exact browser origin (for local development)",
    )


def _undo_history(value: str) -> int:
    try:
        number = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("must be a whole number 1-1000") from None
    if not 1 <= number <= 1000:
        raise argparse.ArgumentTypeError("must be 1-1000")
    return number


def main() -> None:
    if sys.argv[1:2] in (["update"], ["uninstall"]):
        from zoro.installed import main as installed

        installed(sys.argv[1], sys.argv[2:])
        return
    if sys.argv[1:2] == ["plugin"]:
        from zoro.plugins.cli import main as plugin

        plugin(sys.argv[2:])
        return
    if sys.argv[1:2] == ["background"]:
        from zoro.background.cli import main as background

        background(sys.argv[2:])
        return
    if sys.argv[1:2] == ["demo"]:
        from zoro.demo import main as demo

        demo(sys.argv[2:])
        return
    if sys.argv[1:2] == ["doctor"]:
        from zoro.doctor import main as doctor

        doctor(sys.argv[2:])
        return
    if sys.argv[1:2] == ["serve"]:
        from zoro.serve import main as serve

        serve(sys.argv[2:])
        return
    if sys.argv[1:2] == ["drill"]:
        from zoro.drill import main as drill

        drill(sys.argv[2:])
        return
    if sys.argv[1:2] == ["rewind"]:
        return _rewind(sys.argv[2:])
    if sys.argv[1:2] == ["limits"]:
        return _habits(sys.argv[2:])
    if sys.argv[1:2] == ["powers"]:
        from zoro.powers import main as powers_main

        powers_main(sys.argv[2:])
        return
    if sys.argv[1:2] == ["browser"]:
        from zoro.powers import browser_main

        browser_main(sys.argv[2:])
        return
    if sys.argv[1:2] == ["telegram"]:
        from zoro.connectors.telegram import main as telegram

        telegram(sys.argv[2:])
        return
    if sys.argv[1:2] == ["mcp"]:
        from zoro.mcp.cli import main as mcp

        mcp(sys.argv[2:])
        return
    parser = argparse.ArgumentParser(description="Zoro: a small, observable browser agent")
    parser.add_argument("goal")
    parser.add_argument(
        "--permission",
        choices=[str(mode) for mode in Mode],
        default="ask",
        help="For this task only: "
        + "; ".join(f"{mode} = {words.lower()}" for mode, words in WORDS.items()),
    )
    parser.add_argument(
        "--rehearse",
        action="store_true",
        help="Try the file changes on a copy, see the exact difference, then approve once",
    )
    add_run_options(parser)
    args = parser.parse_args()
    if not args.model.strip():
        args.model = chosen_model()
        if not args.model:
            parser.error("Choose a model in the window, set ZORO_MODEL or pass --model")
        print(f"Model: {args.model} (chosen in the window)", file=sys.stderr)
    args.workspace_root = args.workspace_root or args.workspace_write_root
    try:
        state = AgentState(goal=args.goal)
        config = RuntimeConfig(max_iterations=args.max_iterations, timeout_seconds=args.timeout)
        DestinationTrust(tuple(args.trust_destination))
        ModelChoice.parse(args.model, base_url=args.base_url)
    except ValidationError:
        parser.error(
            "Goal must be nonempty and at most 8,000 UTF-8 bytes; iterations must be 1..100 "
            "and timeout finite and positive"
        )
    except ValueError:
        parser.error(
            "Invalid model endpoint or trusted destination; no credentials/query/fragment allowed"
        )
    startup_check(args.model, args.base_url)
    try:
        folder = powers.data_folder()
        options = powers.session_options(
            powers.load(folder),
            folder,
            lambda: sees_images(args.model),
            lambda: picture_goes_to(args.model),
        )
    except powers.PowersError as exc:
        parser.error(str(exc))
    configure_logging()
    try:
        code = asyncio.run(
            _execute(
                state,
                config,
                model=args.model,
                base_url=args.base_url,
                artifact_root=args.artifacts,
                headed=args.headed,
                trusted_destinations=tuple(args.trust_destination),
                workspace_root=args.workspace_root,
                workspace_write_root=args.workspace_write_root,
                action_format=args.action_format,
                undo_history=args.undo_history,
                phase8_config=args.phase8_config,
                options=options,
                folder=folder,
                mode=args.permission,
                rehearse=args.rehearse,
            )
        )
    except (KeyboardInterrupt, asyncio.CancelledError):
        code = 130
    raise SystemExit(code)


if __name__ == "__main__":
    main()
