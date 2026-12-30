"""`zoro serve FOLDER` (D200): Zoro's file tools for another agent on this computer.

Off unless the person starts it in their own terminal. The other agent gets a socket that only this
user can open, and one folder. It can ask for a change; the question appears in Zoro's terminal and
nowhere else, and nothing in the protocol can answer it. Every call takes the same way as in any
task: checked, asked, recorded. When the program leaves, its receipt and the way back are shown."""

import argparse
import asyncio
import contextlib
import json
import os
import re
import socket
import struct
import sys
import threading
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from pathlib import Path
from typing import Any

from zoro.agent.repeats import MAX_DECLINES
from zoro.agent.runtime import _REFUSAL_CODES, _REFUSALS, AgentRuntime, RuntimeConfig
from zoro.agent.state import AgentState, Status
from zoro.contracts import JsonObject
from zoro.engines.base import ToolAnswer, ToolOffer
from zoro.engines.toolserver import ToolServer, outer_name
from zoro.policy.approvals import ApprovalDecision, PendingApproval
from zoro.policy.risk import ActionRisk
from zoro.tools.base import ToolCall, lean

MAX_CALLS = 500
MAX_RESULT = 24_000
CALL_S = 60.0
ARMING_S = 1.0  # A line that was on its way when a card appeared is no answer to it.
_os: Any = os  # What only Linux has is looked up when it is used.
_socket: Any = socket
Ask = Callable[[Sequence[str]], Awaitable[bool]]


class ServeError(Exception):
    """Fixed words, safe to show."""


def socket_path() -> Path:
    from zoro.powers import data_folder

    base = os.environ.get("XDG_RUNTIME_DIR", "")
    folder = Path(base) / "zoro-agent" if os.path.isabs(base) else data_folder() / "serve"
    return folder / "serve.sock"


def chosen(text: str) -> Path:
    """One folder with a limit: never everything, and never the whole home folder."""
    try:
        folder = Path(text).expanduser().resolve(strict=True)
    except (OSError, RuntimeError):
        raise ServeError("That folder does not exist") from None
    if not folder.is_dir():
        raise ServeError("That is not a folder")
    if Path.home().resolve().is_relative_to(folder):
        raise ServeError("That is too much. Choose one folder inside your home folder")
    return folder


def same_person(user: int) -> bool:
    return bool(user == _os.getuid())


def _peer(writer: asyncio.StreamWriter) -> tuple[int, int]:
    """(process, user) of the program at the other end, from the kernel and not from its words."""
    given = writer.get_extra_info("socket").getsockopt(
        _socket.SOL_SOCKET, _socket.SO_PEERCRED, struct.calcsize("3i")
    )
    process, user, _ = struct.unpack("3i", given)
    return process, user


def _started_by(process: int) -> str:
    """The first program above Zoro's own connector."""
    for _ in range(4):
        try:
            line = Path(f"/proc/{process}/cmdline").read_bytes()
            stat = Path(f"/proc/{process}/stat").read_text(encoding="utf-8", errors="replace")
        except OSError:
            break
        name, _, rest = stat.partition("(")[2].rpartition(")")
        if b"--connect" not in line:
            return name
        process = int(rest.split()[1])
    return "unknown"


def _plain(text: object, most: int = 60) -> str:
    """A program's own words, as one short line that can hide nothing."""
    return json.dumps(text[:most] if isinstance(text, str) else "no name", ensure_ascii=True)


class _Visit(AgentRuntime):
    """One connected program: a task whose steps come from outside instead of from a model."""

    def __init__(self, *arguments: Any, **options: Any):
        super().__init__(*arguments, **options)
        self.queue: asyncio.Queue[tuple[ToolCall, asyncio.Future[ToolAnswer]] | None] = (
            asyncio.Queue()
        )
        self.acting = False

    async def _loop(self, state: AgentState, deadline: asyncio.Timeout) -> None:
        loop, traits = asyncio.get_running_loop(), self._traits()
        deadline.reschedule(None)  # Waiting for the program is no work.
        while state.status == Status.RUNNING:
            item = await self.queue.get()
            if item is None:
                state.final_result = "The other program has left"
                state.transition(Status.COMPLETED)
                return
            call, answer = item
            if answer.done():
                continue  # Its program has left.
            told, self.acting = ToolAnswer("Zoro has stopped this", error=True), True
            deadline.reschedule(loop.time() + CALL_S)
            try:
                read, idempotent = traits.get(call.name, (False, False))
                told = await self._step(state, call, deadline, read, idempotent)
            finally:
                self.acting = False
                if not answer.done():
                    answer.set_result(told)
            deadline.reschedule(None)

    async def _step(
        self,
        state: AgentState,
        call: ToolCall,
        deadline: asyncio.Timeout,
        read: bool,
        idempotent: bool,
    ) -> ToolAnswer:
        refused = None
        if not read:
            if self.guard.declines >= MAX_DECLINES:
                return ToolAnswer("The person said no. You can only read from now on", error=True)
            refused = self.guard.refusal(call, read=False, idempotent=idempotent)
        ran = await self._act(state, call, deadline, refused)
        if state.status != Status.RUNNING:
            return ToolAnswer("Zoro has stopped this", error=True)
        seen = state.observations[-1]
        if ran:
            self.guard.succeeded(call, seen.data or {}, read=read, idempotent=idempotent)
            text = json.dumps(seen.data, ensure_ascii=False, separators=(",", ":"))
            if len(text) > MAX_RESULT:
                text = text[:MAX_RESULT] + "… [shortened; ask for a smaller part]"
            return ToolAnswer(text)
        assert seen.error is not None
        if seen.error.code in _REFUSAL_CODES:
            if refused is None:
                by_person = seen.error.code == _REFUSALS["person"][0]
                self.guard.declined(call, by_person=by_person)
        elif refused is None:
            self.guard.failed(call, seen.error.message)
        return ToolAnswer(
            json.dumps({"error": seen.error.code, "message": seen.error.message}), error=True
        )


_RECEIPT = 10.0  # How long the next program waits for the receipt of the last one.


class _Door(ToolServer):
    """Lets one program at a time in, and shows nothing of the folder before the person agrees."""

    def __init__(self, path: Path, session: Any, data: Path, ask: Ask, say: Callable[[str], None]):
        super().__init__(self, path)  # type: ignore[arg-type]  # It is its own job: see below.
        self._session, self._data, self._ask, self._say = session, data, ask, say
        self._registry = _files_only(session.registry)
        self._offers = _offers(self._registry)
        self._visits: set[asyncio.Task[None]] = set()
        self._inside = False
        self._leaving: asyncio.Future[None] | None = None
        self._turned_away = 0
        self.over = asyncio.Event()
        self._start()

    def _start(self) -> None:
        self._name: object = None
        self._let_in: asyncio.Task[bool] | None = None
        self._calls = 0
        self._visit: _Visit | None = None
        self._run: asyncio.Task[AgentState] | None = None
        self._peer = 0

    async def __aexit__(self, *problem: object) -> None:
        for writer in list(self._writers):
            writer.transport.abort()  # A program that does not read must not hold Zoro.
        await super().__aexit__(*problem)
        await asyncio.gather(*self._visits, return_exceptions=True)

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        process, user = _peer(writer)
        if self._leaving is not None and same_person(user):
            # The last program has gone and its receipt is being written: that takes a moment.
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(asyncio.shield(self._leaving), _RECEIPT)
        if self._inside or self.over.is_set() or not same_person(user):
            await self._error(writer, None, -32000, "Another program is using Zoro now")
            writer.close()
            return
        task = asyncio.current_task()
        assert task is not None
        self._inside = True
        self._visits.add(task)
        self._peer = process
        state = AgentState(goal="Another program works in this folder")
        visit = self._visit = _Visit(
            None,
            self._registry,
            config=RuntimeConfig(fewer_tools=False),
            approval=self._approve,
        )
        run = self._run = asyncio.create_task(visit.run(state))
        try:
            await super()._serve(reader, writer)
        finally:
            self._leaving = left = asyncio.get_running_loop().create_future()
            for call in list(self._busy):
                call.cancel()
            if self._let_in is not None and not self._let_in.done():
                self._let_in.cancel()
                self._refused()  # Coming and going again and again is no way to a yes.
            while not visit.queue.empty():
                visit.queue.get_nowait()
            if visit.acting:
                run.cancel()  # A question that is still open goes away with the program.
            else:
                visit.queue.put_nowait(None)
            try:
                await asyncio.gather(run, return_exceptions=True)
                await self._goodbye(state)
            finally:
                self._start()
                self._inside, self._leaving = False, None
                left.set_result(None)
                self._visits.discard(task)

    async def _answer(self, writer: asyncio.StreamWriter, message: dict[str, Any]) -> None:
        if message.get("method") == "initialize" and self._let_in is None:
            given = message.get("params")
            about = given.get("clientInfo") if isinstance(given, dict) else None
            self._name = about.get("name") if isinstance(about, dict) else None
        await super()._answer(writer, message)

    # What ToolServer asks its job for.

    def tools(self) -> list[ToolOffer]:
        return self._offers

    async def call(self, name: str, arguments: JsonObject, use: str | None) -> ToolAnswer:
        visit, run = self._visit, self._run
        self._calls += 1
        if visit is None or run is None or self._calls > MAX_CALLS:
            return ToolAnswer(f"Only {MAX_CALLS} calls fit into one visit", error=True)
        if self._let_in is None:
            self._let_in = asyncio.create_task(self._may_enter())
        if not await asyncio.shield(self._let_in):
            return ToolAnswer("The person did not let this program in", error=True)
        try:
            call = ToolCall(name=name, arguments=arguments)
        except ValueError:
            return ToolAnswer("Unknown tool or arguments", error=True)
        answer: asyncio.Future[ToolAnswer] = asyncio.get_running_loop().create_future()
        visit.queue.put_nowait((call, answer))
        either: set[asyncio.Future[Any]] = {answer, run}
        try:
            await asyncio.wait(either, return_when=asyncio.FIRST_COMPLETED)
        except asyncio.CancelledError:
            answer.cancel()
            raise
        if not answer.done():
            answer.cancel()
            return ToolAnswer("This visit has ended; connect again", error=True)
        return answer.result()

    # What the person sees.

    async def _may_enter(self) -> bool:
        change = any(not offer.reads for offer in self._offers)
        allowed = await self._ask(
            [
                "",
                "Another program wants to use Zoro's file tools.",
                f"  It calls itself {_plain(self._name)}; it was started by "
                f"{_plain(_started_by(self._peer))}",
                f"  Folder: {_plain(str(self._session.reader.folder), 4096)}",
                "  If you agree, it can read every file in this folder until it leaves.",
                "  Every change will ask you again." if change else "  It cannot change anything.",
            ]
        )
        if allowed:
            self._turned_away = 0
        else:
            self._refused()
        return allowed

    def _refused(self) -> None:
        self._turned_away += 1
        if self._turned_away == 3:
            self._say("Three times without a yes: Zoro stops offering this folder.")
            self.over.set()

    async def _approve(self, pending: PendingApproval) -> ApprovalDecision:
        from zoro import approval_view

        view = await approval_view.resolve(pending)
        rows = [f"  {label}: {value}" for label, value in view.fields]
        rows += [f"    {line}" for line in view.details]
        title = f"{_plain(self._name)} wants {view.tool} (risk: {view.risk})"
        yes = await self._ask(["", title, *rows, f"  {view.consequence}"])
        return ApprovalDecision(call_id=pending.call.id, approved=yes)

    async def _goodbye(self, state: AgentState) -> None:
        from zoro.session import write_state
        from zoro.task.run import Habits, TaskRun

        if not state.tool_calls:
            return
        with contextlib.suppress(OSError, ValueError):  # The receipt matters more.
            await asyncio.to_thread(write_state, state, self._session.artifact_root)
        receipt = await TaskRun(self._session, state, self._data, habits=Habits()).end()
        self._say(f"\n{_plain(self._name)} has left.")
        for line in receipt.lines()[1:-1]:
            self._say(line)
        self._say(f"  {receipt.looked}")
        if receipt.can_rewind:
            self._say(f"  Take it all back with: zoro rewind {state.task_id}")


def _files_only(registry: Any) -> Any:
    from zoro.tools.registry import ToolRegistry

    files = ToolRegistry()
    for tool in registry.tools():
        if tool.name.startswith("workspace."):
            files.register(tool)
    return files


def _offers(registry: Any) -> list[ToolOffer]:
    specs = registry.specs()
    out = []
    for spec in specs:
        told, arguments = spec.description, lean(spec.arguments)
        assert isinstance(arguments, dict)
        for other in specs:
            told = re.sub(rf"(?<![\w.]){re.escape(other.name)}(?!\w)", outer_name(other.name), told)
        out.append(ToolOffer(spec.name, told, arguments, spec.risk == ActionRisk.READ))
    return out


def _free(path: Path) -> None:
    """Room for the socket: a private folder, and no second Zoro that already offers one."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.parent.chmod(0o700)
    if not path.exists():
        return
    with socket.socket(_socket.AF_UNIX) as probe:
        try:
            probe.connect(str(path))
        except OSError:
            path.unlink()  # Left behind by a Zoro that was killed.
            return
    raise ServeError("Zoro already offers a folder in another terminal")


@contextlib.asynccontextmanager
async def serving(
    folder: Path,
    data: Path,
    path: Path,
    ask: Ask,
    say: Callable[[str], None],
    *,
    change: bool = True,
) -> AsyncIterator[asyncio.Event]:
    """Offers the folder until the block ends. The event is set when it should end by itself."""
    from zoro.session import open_session
    from zoro.tools.browser.on_demand import OnDemandBrowser

    async def nobody(_: Any) -> Any:
        return None  # No model: the other program thinks.

    await asyncio.to_thread(_free, path)
    async with open_session(
        RuntimeConfig(),
        model="",
        base_url="",
        api_key="",
        provider_factory=nobody,
        browser_factory=OnDemandBrowser,
        artifact_root=data / "runs",
        headless=True,
        workspace_root=folder,
        workspace_write_root=folder if change else None,
    ) as session:
        try:
            door = _Door(path, session, data, ask, say)
            async with door:
                yield door.over
        finally:
            await asyncio.to_thread(path.unlink, missing_ok=True)


class Terminal:
    """Zoro's own terminal. Only a line typed after the question was there is an answer to it."""

    def __init__(self, say: Callable[[str], None], clock: Callable[[], float] = time.monotonic):
        self._say, self._clock = say, clock
        self.lines: asyncio.Queue[tuple[float, str | None]] = asyncio.Queue()
        self._closed = False
        self._one = asyncio.Lock()

    def listen(self) -> None:
        loop = asyncio.get_running_loop()

        def read() -> None:
            while True:
                line = sys.stdin.readline()
                with contextlib.suppress(RuntimeError):  # The loop has ended.
                    loop.call_soon_threadsafe(
                        self.lines.put_nowait, (self._clock(), line.strip() if line else None)
                    )
                if not line:
                    return

        threading.Thread(target=read, name="zoro-serve-terminal", daemon=True).start()

    async def ask(self, lines: Sequence[str]) -> bool:
        async with self._one:
            if self._closed:
                return False
            for line in lines:
                self._say(line)
            self._say("Type yes or no:")
            shown = self._clock()
            try:
                while True:
                    at, text = await self.lines.get()
                    if text is None:
                        self._closed = True
                        return False
                    if at < shown + ARMING_S:
                        if at >= shown:
                            self._say("That came too quickly. Please read it, then type yes or no:")
                        continue
                    if text.casefold() in ("yes", "no"):
                        return text.casefold() == "yes"
                    self._say("Type yes or no; nothing has run:")
            except asyncio.CancelledError:
                self._say("Withdrawn: the program has left. Nothing ran.")
                raise


async def _offer(folder: Path, change: bool) -> None:
    from zoro.powers import data_folder

    terminal = Terminal(print)
    terminal.listen()
    data = data_folder()
    await asyncio.to_thread(lambda: data.mkdir(mode=0o700, parents=True, exist_ok=True))
    async with serving(folder, data, socket_path(), terminal.ask, print, change=change) as over:
        print(f"Zoro offers {folder} to one program at a time" + "." * change, end="")
        print("" if change else ", for reading only.")
        print("Tell the other agent to start this as an MCP server: zoro serve --connect")
        print("For Claude Code: claude mcp add zoro -- zoro serve --connect")
        print("Every question appears here and only here. Ctrl+C ends it.")
        await over.wait()


def connect(path: Path) -> int:
    """What the other agent starts: it only carries bytes, and knows nothing."""
    wire = socket.socket(_socket.AF_UNIX)
    try:
        wire.connect(str(path))
    except OSError:
        print(
            "Zoro offers no folder now. The person starts it with: zoro serve FOLDER",
            file=sys.stderr,
        )
        return 1

    def there() -> None:
        with contextlib.suppress(OSError):
            while data := os.read(0, 65536):
                wire.sendall(data)
            wire.shutdown(socket.SHUT_WR)

    threading.Thread(target=there, daemon=True).start()
    with contextlib.suppress(OSError):
        while data := wire.recv(65536):
            while data:
                data = data[os.write(1, data) :]
    return 0


def main(argv: list[str]) -> None:
    parser = argparse.ArgumentParser(
        prog="zoro serve",
        description="Offer Zoro's file tools for one folder to another agent on this computer",
    )
    parser.add_argument("folder", nargs="?", help="the one folder it may use")
    parser.add_argument("--read-only", action="store_true", help="offer no changes at all")
    parser.add_argument("--connect", action="store_true", help="for the other agent, not for you")
    args = parser.parse_args(argv)
    if not sys.platform.startswith("linux"):
        parser.exit(1, "zoro serve works only on Linux for now\n")
    if args.connect:
        raise SystemExit(connect(socket_path()))
    if args.folder is None:
        parser.error("name one folder")
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        parser.exit(1, "Start zoro serve yourself, in a terminal: its questions appear there\n")
    try:
        asyncio.run(_offer(chosen(args.folder), not args.read_only))
    except ServeError as exc:
        parser.exit(1, f"{exc}\n")
    except KeyboardInterrupt:
        print("\nZoro offers nothing any more.")
