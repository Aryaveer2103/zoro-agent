"""What every agent program in Zoro's box has in common, whatever it speaks (D173, D225)."""

import asyncio
import contextlib
import json
import os
import re
from pathlib import Path
from typing import Any

from zoro.engines import confine
from zoro.engines.base import Job, Refused
from zoro.engines.toolserver import ToolServer
from zoro.isolation.ending import end_box

MAX_LINE = 16 * 1024 * 1024


def is_program(path: Path) -> bool:
    try:
        with path.open("rb") as file:
            return file.read(4) == b"\x7fELF"
    except OSError:
        return False


def find(name: str) -> Path | None:
    """The program itself. Start scripts of the system are followed to it; a script in the
    person's home is passed over, because it would run outside the sandbox's view."""
    for folder in os.environ.get("PATH", "").split(os.pathsep):
        found = Path(folder or ".", name)
        if not found.is_file() or not os.access(found, os.X_OK):
            continue
        real = found.resolve()
        if is_program(real) or real.is_relative_to("/usr"):
            return real
    return None


async def ask(command: list[str], env: dict[str, str]) -> str:
    """What the program itself answers to a short question, such as its version."""
    try:
        process = await asyncio.create_subprocess_exec(
            *command,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env=env,
        )
    except OSError:
        return ""
    try:
        async with asyncio.timeout(15):
            out, _ = await process.communicate()
    except TimeoutError:
        process.kill()
        await process.wait()
        return ""
    return out.decode("utf-8", "replace")


class BoxedProgram:
    """One warm program for one job: started, spoken to and ended."""

    def __init__(self, job: Job, box: confine.Box, command: list[str], bridge: str):
        self._job, self._box, self._argv, self._bridge = job, box, command, bridge
        self._stack = contextlib.AsyncExitStack()
        self._process: asyncio.subprocess.Process | None = None
        self._tools: ToolServer | None = None
        self._inside: confine.Inside | None = None
        self._stopped = False

    async def open(self) -> None:
        self._inside = await self._stack.enter_async_context(confine.boxed(self._box, self._bridge))
        socket = self._inside.root / "tools.sock"
        self._tools = await self._stack.enter_async_context(ToolServer(self._job, socket))
        line = confine.command(self._box, self._inside.root, self._inside.work, self._argv)
        self._process = await asyncio.create_subprocess_exec(
            *line,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            limit=MAX_LINE,
            env={},
            start_new_session=True,
        )
        self._inside.watch.alarm = self._kill
        if self._inside.watch.left or self._inside.watch.moved:
            self._kill()  # Before there was anything to stop.

    def _kill(self) -> None:
        if self._process is not None:
            end_box(self._process)

    async def _write(self, message: dict[str, Any]) -> None:
        assert self._process is not None and self._process.stdin is not None
        try:
            self._process.stdin.write(json.dumps(message).encode() + b"\n")
            await self._process.stdin.drain()
        except OSError:
            pass  # It ended; `events` says so.

    async def tools_changed(self) -> None:
        if self._tools is not None:
            await self._tools.changed()

    async def stop(self) -> None:
        """Nothing goes on after this: the sandbox's first process ends, and with it all others."""
        if self._stopped:
            return
        self._stopped = True
        self._kill()
        if self._process is not None:
            await self._process.wait()
        if self._process is not None and self._process.stdin is not None:
            self._process.stdin.close()
        if self._process is not None and self._process.stdout is not None:
            # What it still had to say is dropped, so that the pipe really ends.
            with contextlib.suppress(TimeoutError, RuntimeError, OSError):
                await asyncio.wait_for(self._process.stdout.read(), 2)
        await self._stack.aclose()


def around(name: Any) -> Refused:
    shown = re.sub(r"[^A-Za-z0-9_.-]", "", str(name))[:40] or "without a name"
    return Refused(
        "engine_around_zoro",
        f"The program wanted a tool that is not Zoro's ({shown}), so Zoro stopped it",
    )
