"""Claude Code as an engine: the person's own installed and signed-in program (D173).

Only documented options are used: print mode with JSON lines, no built-in tools, one MCP server. The
program is never changed, Zoro never opens its sign-in file, and signing in happens only in the
program itself. Terms and date: docs/ENGINES.md."""

import asyncio
import contextlib
import json
import os
import re
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any

from zoro.contracts import Usage
from zoro.engines import confine, orders
from zoro.engines.base import (
    Answered,
    Began,
    EngineError,
    EngineStatus,
    Event,
    Job,
    Refused,
    Running,
    Spent,
    Uses,
    Writes,
)
from zoro.engines.program import BoxedProgram, around, ask, find
from zoro.engines.toolserver import SERVER

_PREFIX = f"mcp__{SERVER}__"
_HOSTS = ("api.anthropic.com", "platform.claude.com", "claude.ai")
_ENV = {
    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
    "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
    "DISABLE_UPDATES": "1",
    "DISABLE_INSTALLATION_CHECKS": "1",
    "ENABLE_TOOL_SEARCH": "false",  # Zoro offers few tools and changes the offer itself.
    # A person may take a long time to answer an approval card.
    "MCP_TOOL_TIMEOUT": "86400000",
    "CLAUDE_CODE_MCP_TOOL_IDLE_TIMEOUT": "86400000",
}
# What it makes in its settings folder by itself, also when it only answers.
FOLDERS = (
    "backups",
    "cache",
    "debug",
    "file-history",
    "paste-cache",
    "plans",
    "plugins",
    "projects",
    "session-env",
    "sessions",
    "shell-snapshots",
    "telemetry",
)
# While it renews its own sign-in. Nothing reads orders from a file with such a name (D189, D217).
LOCKS = re.compile(r"\.oauth_refresh\.lock(\.owner(\.tmp\.[0-9a-f]{1,16})?)?|\.storage-write\.lock")
_LIMIT = re.compile(r"\b(usage|session|weekly|rate|5-hour|opus|sonnet) limit\b", re.IGNORECASE)
_SIGN_IN = re.compile(r"/login|not logged in|authenticat|OAuth", re.IGNORECASE)


class ClaudeCode:
    id = "claude-code"
    name = "Claude Code"
    models = ("claude-sonnet-5-6", "claude-haiku-5-5", "claude-opus-5-6")

    def __init__(
        self,
        program: Path | None = None,
        *,
        settings: Path | None = None,
        hosts: Sequence[str] = _HOSTS,
    ):
        """`program`, `settings` and `hosts` are for tests with a stand-in."""
        self._program, self._hosts = program, tuple(hosts)
        chosen = os.environ.get("CLAUDE_CONFIG_DIR")
        self._own_folder = settings is None and not chosen
        self._settings = settings or (Path(chosen) if chosen else Path.home() / ".claude")
        self._status: EngineStatus | None = None

    def called(self, tool: str) -> str:
        return _PREFIX + tool.replace(".", "_")

    def find(self) -> Path | None:
        return self._program if self._program is not None else find("claude")

    def sign_in(self) -> list[str]:
        found = self.find()
        return [str(found), "auth", "login"] if found is not None else []

    async def status(self) -> EngineStatus:
        """Asks the program itself. Its answer names the account; only yes or no is kept."""
        problem = confine.available()
        if problem is not None:
            return EngineStatus(installed=False, next=problem)
        found = self.find()
        if found is None:
            return EngineStatus(installed=False, next="Install Claude Code from its own website")
        version = re.match(r"[0-9][0-9.]{0,20}", await self._ask(found, "--version"))
        signed_in = False
        with contextlib.suppress(ValueError, AttributeError):
            told = json.loads(await self._ask(found, "auth", "status"))
            signed_in = told.get("loggedIn") is True
        left = await asyncio.to_thread(orders.left, self._settings, LOCKS)
        return EngineStatus(
            installed=True,
            signed_in=signed_in,
            version=version[0] if version else None,
            next=_left(left)
            if left
            else ("" if signed_in else "Sign in to Claude Code in its own window"),
            left=left,
        )

    def allow(self) -> None:
        orders.allow(self._settings)

    async def _ask(self, program: Path, *arguments: str) -> str:
        env = {k: v for k, v in os.environ.items() if not k.startswith("CLAUDECODE")}
        if not self._own_folder:  # The same folder that a job uses.
            env["CLAUDE_CONFIG_DIR"] = str(self._settings)
        return await ask([str(program), *arguments], env)

    def _box(self, program: Path) -> confine.Box:
        env = dict(_ENV)
        home: tuple[str, ...] = (".claude.json",) if self._own_folder else ()
        if not self._own_folder:
            env["CLAUDE_CONFIG_DIR"] = str(self._settings)
        return confine.Box(
            program=program,
            settings=self._settings,
            keep=(".credentials.json",),
            locks=LOCKS,
            hosts=self._hosts,
            env=env,
            home_files=home,
            folders=FOLDERS,
            files=() if self._own_folder else (".claude.json",),
        )

    async def start(self, job: Job) -> Running:
        program = self.find()
        if program is None:
            raise EngineError("engine_unavailable", "Claude Code is not installed")
        left = await asyncio.to_thread(orders.left, self._settings, LOCKS)
        if left:
            raise EngineError("engine_left_orders", _left(left))
        run = _Run(job, self._box(program), self._command(program, job))
        try:
            await run.open()
        except BaseException:
            await run.stop()
            raise
        return run

    @staticmethod
    def _command(program: Path, job: Job) -> list[str]:
        command = [str(program), "-p", "--model", job.model]
        command += ["--input-format", "stream-json", "--output-format", "stream-json"]
        command += ["--verbose", "--include-partial-messages", "--no-session-persistence"]
        command += ["--tools", "", "--allowedTools", f"mcp__{SERVER}", "--disable-slash-commands"]
        command += ["--strict-mcp-config", "--mcp-config", "/zoro/tools.json"]
        command += ["--setting-sources", "", "--permission-prompts", "none"]
        command += ["--system-prompt", job.instructions]
        return command + (["--effort", job.effort] if job.effort else [])


def _left(names: Sequence[str]) -> str:
    return (
        f"Switched off: {', '.join(names)[:200]} appeared in Claude Code's settings folder during "
        "a task. Look at it. Remove it, or say in Settings that you know it"
    )


_BRIDGE = json.dumps(
    {"mcpServers": {SERVER: {"command": confine.PYTHON, "args": ["-I", "/zoro/guest.py", "tools"]}}}
)


class _Run(BoxedProgram):
    """One warm program for one job."""

    def __init__(self, job: Job, box: confine.Box, command: list[str]):
        super().__init__(job, box, command, _BRIDGE)
        self._message = ""

    async def send(self, text: str) -> None:
        await self._write({"type": "user", "message": {"role": "user", "content": text}})

    @property
    def problem(self) -> str | None:
        """After `stop`: what appeared in its settings folder, in words for the person."""
        left = self._inside.watch.left if self._inside is not None else []
        return _left(left) if left else None

    async def events(self) -> AsyncIterator[Event]:
        """The events of one turn."""
        assert self._process is not None and self._process.stdout is not None
        while True:
            try:
                line = await self._process.stdout.readline()
            except ValueError:
                yield Refused("engine_bad_answer", "The program sent something far too long")
                return
            if not line:
                yield self._why_ended()
                return
            try:
                told = json.loads(line)
            except (ValueError, RecursionError):
                continue  # The program may print other lines; they mean nothing here.
            if not isinstance(told, dict):
                continue
            try:
                events = self._read(told)
            except (KeyError, TypeError, AttributeError, ValueError):
                continue
            for event in events:
                yield event
                if isinstance(event, Answered | Refused):
                    return

    def _why_ended(self) -> Refused:
        watch = self._inside.watch if self._inside is not None else None
        if watch is not None and watch.left:
            return Refused("engine_left_orders", _left(watch.left))
        if watch is not None and watch.moved:
            return Refused(
                "engine_disturbed",
                "Another session changed Claude Code's settings folder, so I stopped the program",
            )
        return Refused("engine_ended", "The program ended before the task was finished")

    def _read(self, told: dict[str, Any]) -> list[Event]:
        kind = told.get("type")
        if kind == "system" and told.get("subtype") == "init":
            return self._check(told)
        if kind == "stream_event":
            return self._stream(told["event"])
        if kind == "assistant":
            uses = [c for c in told["message"]["content"] if c.get("type") == "tool_use"]
            for use in uses:
                if not str(use.get("name")).startswith(_PREFIX):
                    return [around(use.get("name"))]
        if kind == "result":
            return [self._result(told)]
        return []

    @staticmethod
    def _check(told: dict[str, Any]) -> list[Event]:
        """The program says which tools it has. One that is not Zoro's ends the job."""
        servers = [(s.get("name"), s.get("status")) for s in told.get("mcp_servers", [])]
        for name in [*told.get("tools", []), *(_PREFIX if n == SERVER else n for n, _ in servers)]:
            if not str(name).startswith(_PREFIX):
                return [around(name)]
        if any(status == "failed" for _, status in servers) or not servers:
            return [Refused("engine_no_tools", "The program could not reach Zoro's tools")]
        return []

    def _stream(self, event: dict[str, Any]) -> list[Event]:
        kind = event.get("type")
        if kind == "message_start":
            self._message = str(event["message"]["id"])
            return [Began(self._message)]
        if kind == "content_block_start":
            block = event["content_block"]
            if block.get("type") == "tool_use":
                if not str(block.get("name")).startswith(_PREFIX):
                    return [around(block.get("name"))]
                return [Uses(self._message, str(block["id"]))]
        if kind == "content_block_delta" and event["delta"].get("type") == "text_delta":
            return [Writes(str(event["delta"]["text"]))]
        if kind == "message_delta" and isinstance(event.get("usage"), dict):
            return [Spent(self._message, self._usage(event["usage"]))]
        return []

    def _usage(self, told: dict[str, Any]) -> Usage:
        def count(name: str) -> int | None:
            value = told.get(name)
            return value if type(value) is int and value >= 0 else None

        cached = count("cache_read_input_tokens") or 0
        fresh = count("input_tokens")
        return Usage(
            provider=ClaudeCode.id,
            model=self._job.model,
            input_tokens=None
            if fresh is None
            else fresh + cached + (count("cache_creation_input_tokens") or 0),
            output_tokens=count("output_tokens"),
            cached_input_tokens=cached,
        )

    @staticmethod
    def _result(told: dict[str, Any]) -> Event:
        text = str(told.get("result") or "")
        if not told.get("is_error") and told.get("subtype") == "success":
            return Answered(text)
        if told.get("api_error_status") == 429 or _LIMIT.search(text):
            return Refused("provider_rate_limited", "Your Claude plan reached its limit", True)
        if told.get("api_error_status") == 401 or _SIGN_IN.search(text):
            return Refused("engine_signed_out", "Sign in to Claude Code in its own window first")
        return Refused("engine_failed", "Claude Code stopped with an error")
